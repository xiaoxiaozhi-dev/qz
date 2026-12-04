"""Capture and transactionally update existing Blender mesh vertices."""
from array import array
from collections import OrderedDict, defaultdict
from functools import lru_cache
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
from runpy import run_path
import threading
from time import monotonic
from uuid import uuid4


_SNAPSHOTS = OrderedDict()


def _object_uv(data):
    layer = data.uv_layers.active
    if layer is None:
        return None, ()
    coordinates = [tuple(item.vector) for item in layer.uv]
    return layer.name, [tuple(coordinates[i] for i in face.loop_indices) for face in data.polygons]


def _edit_uv(bm, faces):
    layer = bm.loops.layers.uv.active
    if layer is None:
        return None, ()
    return layer.name, [tuple(tuple(loop[layer].uv) for loop in face.loops) for face in faces]


def _uv_rows(faces, coordinates, seams):
    """Weld face corners only along edges with continuous UVs at both ends."""
    parents, corners, edges = [], [], {}

    def root(index):
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    for face, uv in zip(faces, coordinates):
        if len(face) != len(set(face)) or not all(isfinite(axis) for point in uv for axis in point):
            raise ValueError("选区存在退化面或无效 UV 面角")
        start = len(parents)
        row = tuple(range(start, start + len(face)))
        parents.extend(row)
        corners.append(row)
        for i, vertex in enumerate(face):
            endpoints = [(vertex, uv[i], row[i]), (face[i - 1], uv[i - 1], row[i - 1])]
            endpoints.sort()
            a, b = endpoints
            if (a[0], b[0]) in seams:
                continue
            other = edges.setdefault((a[:2], b[:2]), (a[2], b[2]))
            for index, previous in zip((a[2], b[2]), other):
                parents[root(index)] = root(previous)
    return [[(root(index), *point) for index, point in zip(row, uv)]
            for row, uv in zip(corners, coordinates)]


def _complete_faces(rings, explicit, candidate_faces, connections):
    if not candidate_faces:
        return sorted(explicit)
    shells = defaultdict(set)
    face_keys = [tuple((0, v) for v in rings[i]) for i in sorted(explicit)]
    edge_keys = [((0, a), (0, b)) for a, b in sorted(connections)]
    for index, (_, vertices) in enumerate(_planner()["selection_shells"](face_keys, edge_keys)):
        for _, vertex in vertices:
            shells[vertex].add(index)
    return sorted(explicit | {
        i for i in candidate_faces
        if shells[rings[i][0]].intersection(*(shells[vertex] for vertex in rings[i][1:]))
    })


def _edit_selection(bm, faces, rings, edges, vertex_ids, settings, uv_editor):
    synced = settings.use_uv_select_sync
    uv_selection = uv_editor and (not synced or bm.uv_select_sync_valid)
    if uv_selection:
        if bm.loops.layers.uv.active is None:
            raise ValueError("当前 UV 编辑器没有活动 UV 图层")
        if synced:
            modes = bm.select_mode
        else:
            modes = {"VERTEX": {"VERT"}, "EDGE": {"EDGE"}, "FACE": {"FACE"}, "ISLAND": {"VERT"}}[
                settings.uv_select_mode]
        points, explicit, candidates, links, flags = set(), set(), set(), set(), []
        selected_faces_only = not synced or settings.show_uv_local_view
        for index, face in enumerate(faces):
            if face.hide or (selected_faces_only and not face.select):
                continue
            verts = tuple(loop.uv_select_vert for loop in face.loops)
            uv_edges = tuple(loop.uv_select_edge for loop in face.loops)
            flags.append((index, face.uv_select, verts, uv_edges))
            ring = rings[index]
            vertex_picks = {v for v, selected in zip(ring, verts) if selected and "VERT" in modes}
            picked = set(vertex_picks)
            if "EDGE" in modes:
                for i, selected in enumerate(uv_edges):
                    if selected:
                        pair = (ring[i], ring[(i + 1) % len(ring)])
                        picked.update(pair)
                        links.add(tuple(sorted(pair)))
            for i, v in enumerate(ring):
                if v in vertex_picks and ring[i - 1] in vertex_picks:
                    links.add(tuple(sorted((ring[i - 1], v))))
            if "FACE" in modes and face.uv_select:
                explicit.add(index)
                picked.update(ring)
            points.update(picked)
            if len(picked) == len(ring) and index not in explicit:
                candidates.add(index)
        return points, _complete_faces(rings, explicit, candidates, links), sorted(links), flags

    modes = bm.select_mode
    vertices = {i for vertex, i in vertex_ids.items() if "VERT" in modes and vertex.select and not vertex.hide}
    visible = [(edge, pair) for edge, pair in zip(bm.edges, edges) if not edge.hide]
    links = {tuple(sorted(pair)) for edge, pair in visible if "EDGE" in modes and edge.select}
    points = vertices | {v for pair in links for v in pair}
    explicit = {i for i, face in enumerate(faces) if "FACE" in modes and face.select and not face.hide}
    points.update(v for i in explicit for v in rings[i])
    links.update(tuple(sorted((a, b))) for _, (a, b) in visible
                 if a in points and b in points and (a in vertices or b in vertices))
    candidates = {i for i, face in enumerate(faces)
                  if modes != {"FACE"} and i not in explicit and not face.hide and points.issuperset(rings[i])}
    return points, _complete_faces(rings, explicit, candidates, links), sorted(links), ()


class _Mesh:
    def __init__(self, obj, settings, uv_editor, mode, cm_per_unit):
        import bmesh

        self.data = obj.data
        self.bm = bmesh.from_edit_mesh(obj.data) if obj.mode == "EDIT" else None
        self.matrix = obj.matrix_world.copy()
        self.cm_per_unit = cm_per_unit
        source = self.bm if self.bm is not None else obj.data
        self.vertices = tuple(source.verts if self.bm is not None else source.vertices)
        self.before = [tuple(vertex.co) for vertex in self.vertices]
        faces = list(self.bm.faces if self.bm is not None else obj.data.polygons)
        if self.bm is None:
            rings = [tuple(face.vertices) for face in faces]
            edges = [tuple(edge.vertices) for edge in obj.data.edges]
            # Face rings already describe connectivity. Only component selections
            # supply supplemental edges that can join otherwise separate faces.
            connections = ()
            seams = {tuple(sorted(edge.vertices)) for edge in obj.data.edges if edge.use_seam} if mode == "uv" else set()
            selected = set(range(len(self.vertices)))
            included = range(len(faces))
            selection = ()
            uv_name, coordinates = _object_uv(obj.data) if mode == "uv" else (None, ())
        else:
            vertex_ids = {vertex: i for i, vertex in enumerate(self.vertices)}
            rings = [tuple(vertex_ids[vertex] for vertex in face.verts) for face in faces]
            edges = [tuple(vertex_ids[vertex] for vertex in edge.verts) for edge in self.bm.edges]
            seams = {tuple(sorted(row)) for edge, row in zip(self.bm.edges, edges) if edge.seam} if mode == "uv" else set()
            selected, included, connections, flags = _edit_selection(
                self.bm, faces, rings, edges, vertex_ids, settings, uv_editor)
            if mode != "nearest" and selected - {v for i in included for v in rings[i]}:
                raise ValueError("按拓扑或按 UV 匹配需要完整的面，请补齐选区或改用最近点")
            selection = ([sorted(self.bm.select_mode), self.bm.uv_select_sync_valid],
                         [(item.select, item.hide) for elements in (self.vertices, self.bm.edges, faces)
                          for item in elements], flags)
            uv_name, coordinates = _edit_uv(self.bm, faces) if mode == "uv" else (None, ())
            if flags and mode != "uv":
                uv_name = self.bm.loops.layers.uv.active.name

        self.identity = (obj.session_uid, obj.as_pointer(), obj.data.session_uid, obj.data.as_pointer())
        self.selected = selected
        self.record = {"points": [(i, *self.world(self.before[i])) for i in sorted(selected)],
                       "faces": [rings[i] for i in included], "edges": connections, "uv": []}
        if selected and mode == "uv":
            if uv_name is None:
                raise ValueError(f"{obj.name} 没有活动 UV 图层")
            self.record["uv"] = _uv_rows(self.record["faces"], [coordinates[i] for i in included], seams)
        if not all(isfinite(value) for row in self.record["points"] for value in row[1:]):
            raise ValueError("选区包含非有限世界坐标")
        if selected and (obj.library or obj.override_library or obj.data.library or not obj.data.is_editable
                         or obj.data.users != 1 or obj.data.shape_keys):
            raise ValueError(f"{obj.name} 需要独立可编辑的本地基础网格（共享网格、库链接和形态键不支持）")

        digest = sha256()
        for row in self.before:
            digest.update(array("d", row))
        for rows in (edges, rings):
            digest.update(array("Q", [len(rows)]))
            for row in rows:
                digest.update(array("Q", (len(row), *row)))
        details = (tuple(map(tuple, self.matrix)), sorted(selected), tuple(included), connections, selection,
                   uv_name, coordinates, sorted(seams))
        digest.update(json.dumps(details, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        self.stamp = digest.hexdigest()

    def world(self, point):
        from mathutils import Vector

        return tuple(float(axis) * self.cm_per_unit for axis in self.matrix @ Vector(point))

    def flush(self):
        import bmesh

        if self.bm is None:
            self.data.update()
        else:
            self.bm.normal_update()
            bmesh.update_edit_mesh(self.data, loop_triangles=True, destructive=False)


def _capture(context, mode):
    if context.mode not in ("OBJECT", "EDIT_MESH"):
        raise ValueError("请选择网格物体，或在网格编辑模式选择点、边、面或 UV")
    settings = context.scene.tool_settings
    units = context.scene.unit_settings
    cm_per_unit = 100. * (units.scale_length if units.system != "NONE" else 1.)
    if not isfinite(cm_per_unit) or cm_per_unit <= 0:
        raise ValueError("Blender 场景单位无效")
    selected_objects = tuple(context.selected_objects)
    objects = selected_objects if context.mode == "OBJECT" else tuple(context.objects_in_mode)
    if not objects or any(obj.type != "MESH" for obj in objects):
        raise ValueError("请一次选择一张或两张多边形网格")
    uv_editor = context.mode == "EDIT_MESH" and any(
        area.type == "IMAGE_EDITOR" and area.ui_type == "UV" for area in context.window.screen.areas)
    meshes = [_Mesh(obj, settings, uv_editor, mode, cm_per_unit) for obj in sorted(objects, key=lambda item: item.name)]
    included = [mesh for mesh in meshes if mesh.selected]
    if not 1 <= len(included) <= 2:
        raise ValueError("请在一张或两张多边形网格上选择要镜像的顶点；独立 UV 模式需选择可见 UV")
    active = context.view_layer.objects.active
    stamp = (context.window.as_pointer(), context.scene.session_uid, context.view_layer.as_pointer(),
             context.mode, active.session_uid if active else None, tuple(sorted(o.session_uid for o in selected_objects)),
             units.system, units.scale_length, cm_per_unit, uv_editor,
             (settings.use_uv_select_sync, settings.uv_select_mode, settings.show_uv_local_view)
             if context.mode == "EDIT_MESH" else None,
             tuple((mesh.identity, mesh.stamp) for mesh in meshes))
    return included, stamp


@lru_cache(maxsize=1)
def _planner():
    path = Path(__file__).resolve().parents[1] / "maya_actions" / "_local_mirror_plan.py"
    if not path.is_file():
        raise RuntimeError(f"缺少共用的镜像分区模块：{path}")
    namespace = run_path(str(path))
    if namespace.get("SNAPSHOT_VERSION") != 4:
        raise RuntimeError("Blender 镜像分区版本不一致，请更新 Qz 并重载动作")
    return namespace


def _snapshot_payload(meshes, axis, direction, center):
    records = [mesh.record for mesh in meshes]
    points = {(i, vertex): (x, y, z) for i, mesh in enumerate(records) for vertex, x, y, z in mesh["points"]}
    rings = [tuple((i, vertex) for vertex in face) for i, mesh in enumerate(records) for face in mesh["faces"]]
    edges = [((i, a), (i, b)) for i, mesh in enumerate(records) for a, b in mesh["edges"]]
    planner = _planner()
    plan = planner["plan_selection"](points, rings, edges, axis, direction, center)
    return {"partition_version": planner["SNAPSHOT_VERSION"], "meshes": records}, plan


def _read_patch(path, plan):
    with path.open(encoding="utf-8") as stream:
        document = json.load(stream)
    points = document.get("points") if isinstance(document, dict) else None
    if not isinstance(points, list) or len(points) != len(plan.write_ids):
        raise ValueError("镜像补丁必须完整覆盖预检写入顶点")
    patch = {}
    for row in points:
        if (not isinstance(row, list) or len(row) != 5 or any(type(i) is not int for i in row[:2])
                or any(type(value) not in (float, int) or not isfinite(value) for value in row[2:])):
            raise ValueError("镜像补丁包含无效编号或坐标")
        key = tuple(row[:2])
        if key not in plan.write_ids or key in patch:
            raise ValueError("镜像补丁包含选区外、不可写中线、源侧或重复的顶点编号")
        point = tuple(row[2:])
        if key in plan.center_updates and point != plan.center_updates[key]:
            raise ValueError("镜像补丁的中线坐标必须等于预检的世界坐标投影")
        patch[key] = point
    return patch


def _changes(meshes, patch):
    from mathutils import Vector

    batches = {}
    inverses = {}
    for (index, vertex), point in patch.items():
        mesh = meshes[index]
        try:
            if index not in inverses:
                inverses[index] = mesh.matrix.inverted()
            inverse = inverses[index]
            result = tuple(inverse @ Vector(tuple(axis / mesh.cm_per_unit for axis in point)))
            actual = mesh.world(result)
        except (OverflowError, ValueError) as exc:
            raise ValueError("目标网格世界变换不可逆或目标坐标超出 Blender 可表示范围") from exc
        tolerance = max(1e-5, max(map(abs, point)) * 5e-7)
        if not all(isfinite(b) and abs(a - b) <= tolerance for a, b in zip(point, actual)):
            raise ValueError("目标网格变换或坐标精度不足，无法准确镜像")
        if result != mesh.before[vertex]:
            batches.setdefault(mesh, []).append((vertex, result))
    return batches


def _commit(batches):
    try:
        for mesh, rows in batches.items():
            for index, point in rows:
                mesh.vertices[index].co = point
            mesh.flush()
        for mesh, rows in batches.items():
            if any(tuple(mesh.vertices[index].co) != point for index, point in rows):
                raise RuntimeError("目标顶点写入后读回不一致")
    except Exception as exc:
        try:
            for mesh, rows in batches.items():
                for index, _ in rows:
                    mesh.vertices[index].co = mesh.before[index]
                mesh.flush()
                if any(tuple(mesh.vertices[index].co) != mesh.before[index] for index, _ in rows):
                    raise RuntimeError("恢复后的顶点读回不一致")
        except Exception as rollback:
            raise RuntimeError(f"镜像写入失败且未能确认恢复：{exc}；{rollback}") from exc
        raise RuntimeError(f"镜像写入失败，已恢复原顶点：{exc}") from exc


def _undoable(bpy, batches):
    if not bpy.context.preferences.edit.use_global_undo:
        raise ValueError("请在 Blender 偏好设置中启用全局撤销后再镜像")
    failure = None

    class MESH_OT_qz_local_mirror_apply(bpy.types.Operator):
        bl_idname = "mesh.qz_local_mirror_apply"
        bl_label = "Qz 模型顶点镜像"
        bl_options = {"UNDO", "INTERNAL"}

        def execute(self, context):
            nonlocal failure
            try:
                _commit(batches)
            except Exception as exc:
                failure = exc
                return {"CANCELLED"}
            return {"FINISHED"}

    bpy.utils.register_class(MESH_OT_qz_local_mirror_apply)
    try:
        result = bpy.ops.mesh.qz_local_mirror_apply("EXEC_DEFAULT", True)
    finally:
        bpy.utils.unregister_class(MESH_OT_qz_local_mirror_apply)
    if failure is not None:
        raise failure
    if result != {"FINISHED"}:
        raise RuntimeError("Blender 未完成可撤销的坐标写入")


def local_mirror(op, directory, axis="X", direction="positive_to_negative", mode="nearest", token=None, center=True):
    import bpy

    if threading.current_thread() is not threading.main_thread():
        raise RuntimeError("模型顶点镜像必须在 Blender 主线程执行")
    path = Path(directory).resolve()
    if not path.is_dir() or not path.name.startswith("qz-local-mirror-"):
        raise ValueError("无效的镜像交换目录")
    context = bpy.context
    window = context.window or next(iter(context.window_manager.windows), None)
    if window is None:
        raise ValueError("Blender 当前没有可用窗口")
    with context.temp_override(window=window):
        if op == "snapshot":
            if axis not in ("X", "Y", "Z") or direction not in ("positive_to_negative", "negative_to_positive"):
                raise ValueError("镜像轴或方向无效")
            if mode not in ("nearest", "topology", "uv"):
                raise ValueError("未知镜像匹配方式")
            if type(center) is not bool:
                raise ValueError("中线归零选项必须是布尔值")
            meshes, stamp = _capture(context, mode)
            payload, plan = _snapshot_payload(meshes, axis, direction, center)
            token = uuid4().hex
            with (path / "snapshot.json").open("w", encoding="utf-8") as stream:
                json.dump(payload, stream, separators=(",", ":"), allow_nan=False)
            _SNAPSHOTS[token] = (path, monotonic(), mode, stamp, axis, direction, center,
                                 plan.write_ids, plan.center_updates)
            if len(_SNAPSHOTS) > 8:
                _SNAPSHOTS.popitem(last=False)
            return {"token": token}
        if op != "apply" or not isinstance(token, str):
            raise ValueError("缺少镜像操作或预检标识")
        state = _SNAPSHOTS.pop(token, None)
        if state is None or state[0] != path or monotonic() - state[1] > 1800:
            raise ValueError("Blender 镜像预检已失效，请重新执行")
        _, _, mode, stamp, axis, direction, center, write_ids, center_updates = state
        meshes, current = _capture(context, mode)
        if current != stamp:
            raise ValueError("Blender 场景、网格、选区、坐标变换或 UV 已变化，请重新执行")
        _, plan = _snapshot_payload(meshes, axis, direction, center)
        if plan.write_ids != write_ids or plan.center_updates != center_updates:
            raise ValueError("Blender 镜像预检写入计划已变化，请重新执行")
        patch = _read_patch(path / "patch.json", plan)
        batches = _changes(meshes, patch)
        if batches:
            _undoable(bpy, batches)
        return {"changed_vertices": sum(map(len, batches.values()))}


ACTIONS = {"local_mirror_blender": local_mirror}
