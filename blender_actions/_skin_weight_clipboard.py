"""Capture and apply component weights in Blender edit mode."""
from collections import Counter, defaultdict
from math import dist, fsum, isclose, isfinite
from pathlib import Path

from blender_actions import _skin_weight_geometry as geo
from blender_actions import _skin_weight_ops as skin
from blender_actions.skin_transfer_maya import _fbx_name


_CLIPBOARD = "_qz_skin_weight_clipboard"
# These Blender modifiers only deform vertex coordinates and preserve indexing.
_INDEX_PRESERVING = {"ARMATURE", "DISPLACE", "SIMPLE_DEFORM"}


def _selection(context):
    import bmesh

    if context.mode != "EDIT_MESH":
        raise ValueError("请在网格编辑模式选择点、边或面")
    modes = context.tool_settings.mesh_select_mode
    selections = []
    for obj in context.objects_in_mode:
        mesh = bmesh.from_edit_mesh(obj.data)
        indices = set()
        if modes[0]:
            indices.update(vertex for vertex in mesh.verts if vertex.select and not vertex.hide)
        for enabled, elements in zip(modes[1:], (mesh.edges, mesh.faces)):
            if enabled:
                indices.update(vertex for element in elements if element.select and not element.hide
                               for vertex in element.verts if not vertex.hide)
        if indices:
            selections.append((obj, mesh, indices))
    if len(selections) != 1:
        raise ValueError("一次只处理一个网格的非空选区")
    obj, mesh, vertices = selections[0]
    if obj.library or obj.override_library or obj.data.library or obj.data.users != 1:
        raise ValueError("需要可写的本地单用户网格")
    modifier, rig = skin._binding(context.scene, obj)
    if modifier.use_deform_preserve_volume:
        raise ValueError("选区复制和粘贴仅支持普通骨骼权重，请检查骨架的保留体积设置")
    mesh.verts.index_update()
    ordered = sorted(vertices, key=lambda vertex: vertex.index)
    return obj, rig, mesh, ordered


def _face_key(indices):
    loop = tuple(indices)
    start = loop.index(min(loop))
    return loop[start:] + loop[:start]


def _same_indexed_topology(edit_mesh, evaluated_mesh):
    if (len(edit_mesh.verts), len(edit_mesh.edges), len(edit_mesh.faces)) != (
        len(evaluated_mesh.vertices), len(evaluated_mesh.edges), len(evaluated_mesh.polygons)
    ):
        return False
    return (
        Counter(tuple(sorted(vertex.index for vertex in edge.verts)) for edge in edit_mesh.edges)
        == Counter(tuple(sorted(edge.vertices)) for edge in evaluated_mesh.edges)
        and Counter(_face_key(vertex.index for vertex in face.verts) for face in edit_mesh.faces)
        == Counter(_face_key(face.vertices) for face in evaluated_mesh.polygons)
    )


def _evaluated_points(context, obj, edit_mesh, vertices):
    depsgraph = context.evaluated_depsgraph_get()
    evaluated = obj.evaluated_get(depsgraph)
    if not evaluated.is_evaluated:
        raise ValueError("无法获取当前帧的评估网格")
    for modifier in evaluated.modifiers:
        if not modifier.show_viewport:
            continue
        if modifier.type not in _INDEX_PRESERVING:
            raise ValueError(f"当前姿势无法证明修改器「{modifier.name}」保留顶点编号")
        if not modifier.show_in_editmode:
            raise ValueError(f"当前姿势需要启用修改器「{modifier.name}」的编辑模式显示")
    try:
        result = evaluated.to_mesh()
        if result is None or not _same_indexed_topology(edit_mesh, result):
            raise ValueError("当前姿势的评估网格与原网格的顶点编号拓扑不一致")
        world = evaluated.matrix_world
        return [tuple(world @ result.vertices[vertex.index].co) for vertex in vertices]
    finally:
        evaluated.to_mesh_clear()


def _points(context, obj, mesh, vertices, clipboard_mode):
    if clipboard_mode == "current":
        points = _evaluated_points(context, obj, mesh, vertices)
    else:
        basis = obj.data.shape_keys.reference_key if obj.data.shape_keys else None
        active = obj.active_shape_key
        world = obj.matrix_world
        if basis is not None and active is not None and active != basis:
            layer = mesh.verts.layers.shape.get(basis.name)
            if layer is None:
                raise ValueError("无法读取编辑网格的基础形态键坐标")
            points = [tuple(world @ vertex[layer]) for vertex in vertices]
        else:
            points = [tuple(world @ vertex.co) for vertex in vertices]
    if any(not isfinite(value) for point in points for value in point):
        raise ValueError("选区坐标包含非有限值")
    return points


def _bind_head(world, bone):
    head = tuple(world @ bone.head_local)
    if not all(isfinite(value) for value in head):
        raise ValueError(f"骨骼 {bone.name} 的绑定位置包含非有限值")
    return head


def _copy(context, obj, rig, mesh, vertices, clipboard_mode):
    layer = mesh.verts.layers.deform.active
    if layer is None:
        raise ValueError("源选区没有普通骨骼权重")
    bone_names = {bone.name for bone in skin._deform_bones(rig)}
    groups = {group.index: group.name for group in obj.vertex_groups if group.name in bone_names}
    rows = []
    for vertex in vertices:
        row = {groups[index]: weight for index, weight in vertex[layer].items()
               if index in groups and weight != 0.}
        if not row or any(not 0. < value <= 1. for value in row.values()):
            raise ValueError(f"源顶点 {vertex.index} 没有有效的普通骨骼权重")
        rows.append(row)
    indices = {vertex: index for index, vertex in enumerate(vertices)}
    triangles = [tuple(indices[loop.vert] for loop in face)
                 for face in mesh.calc_loop_triangles()
                 if not face[0].face.hide and all(loop.vert in indices for loop in face)]
    points = _points(context, obj, mesh, vertices, clipboard_mode)
    used_bones = {name for row in rows for name in row}
    world = rig.matrix_world
    bind_heads = {name: _bind_head(world, rig.data.bones[name]) for name in used_bones}
    return dict(name=obj.name, points=points, triangles=triangles, rows=rows, bind_heads=bind_heads,
                vertex_ids=[vertex.index for vertex in vertices], clipboard_mode=clipboard_mode)


def _distance_tolerance(distance):
    return max(1e-6, distance * 1e-6)


def _match_bones(rig, source_bones):
    target_bones = skin._deform_bones(rig)
    if not target_bones:
        raise ValueError("目标骨架没有变形骨骼")
    candidates = defaultdict(set)
    for bone in target_bones:
        candidates[bone.name].add(bone.name)
        candidates[_fbx_name(bone.name)].add(bone.name)
    names, position_matches = [], 0
    target_heads = None
    for source in source_bones:
        name = source["name"]
        matches = candidates[name]
        if len(matches) > 1:
            raise ValueError(f"无法唯一匹配源选区骨骼 {name}：" + "、".join(sorted(matches)))
        if matches:
            names.append(next(iter(matches)))
            continue

        head = source.get("bind_head")
        if head is None:
            raise ValueError(f"剪贴板缺少源骨骼 {name} 的绑定位置，请重新复制选区")
        if len(head) != 3 or not all(isfinite(value) for value in head):
            raise ValueError(f"源选区骨骼 {name} 的绑定位置无效")
        if target_heads is None:
            world = rig.matrix_world
            target_heads = [(bone.name, _bind_head(world, bone)) for bone in target_bones]
        distances = [(dist(head, position), target_name) for target_name, position in target_heads]
        nearest, _ = min(distances)
        limit = nearest + _distance_tolerance(nearest)
        nearest_names = [target for distance, target in distances if distance <= limit]
        if len(nearest_names) != 1:
            raise ValueError(f"源选区骨骼 {name} 的最近目标骨骼无法唯一确定：" + "、".join(sorted(nearest_names)))
        names.append(nearest_names[0])
        position_matches += 1
    if len(set(names)) != len(names):
        raise ValueError("多个源选区骨骼匹配同一目标骨骼，无法逐一对应")
    return names, position_matches


def _sample_weights(sample, rows):
    corners, factors = sample
    if factors == (1., 0., 0.):
        return rows[corners[0]]
    terms = defaultdict(list)
    for corner, factor in zip(corners, factors):
        if factor:
            for bone, weight in rows[corner].items():
                terms[bone].append(factor * weight)
    return {bone: fsum(values) for bone, values in terms.items()}


def _squared_difference(left, right):
    return fsum((left.get(bone, 0.) - right.get(bone, 0.)) ** 2 for bone in left.keys() | right.keys())


def _surface_samples(tree, target, nearest, points, triangles, vertex_ids):
    location, _, face, distance = nearest
    limit = distance + _distance_tolerance(distance)
    hits = {face: location}
    for other, _, index, other_distance in tree.find_nearest_range(target, limit):
        if other_distance <= limit:
            hits.setdefault(index, other)
    for index, location in hits.items():
        corners = tuple(sorted(triangles[index], key=vertex_ids.__getitem__))
        yield corners, geo._barycentric(location, [points[corner] for corner in corners])


def _match_positions(prefix, clip, targets, neighbors, bone_mapping):
    from mathutils.bvhtree import BVHTree
    from mathutils.kdtree import KDTree

    points, triangles = clip["points"], clip["triangles"]
    vertex_ids = clip.get("vertex_ids", range(len(points)))
    rows = [{bone_mapping[bone]: weight for bone, weight in row.items()} for row in clip["rows"]]
    surface = BVHTree.FromPolygons(points, triangles, all_triangles=True) if triangles else None
    covered = {index for triangle in triangles for index in triangle}
    loose = [index for index in range(len(points)) if index not in covered]
    nearest = None
    if loose:
        nearest = KDTree(len(loose))
        for index in loose:
            nearest.insert(points[index], index)
        nearest.balance()

    def source_key(sample):
        return tuple(vertex_ids[corner] for corner in sample[0])

    chosen, anchors, ambiguous = {}, {}, {}
    counts = dict(surface_vertices=0, point_vertices=0, neighbor_resolved=0, fixed_resolved=0)
    for vertex, target in targets.items():
        _, index, distance = nearest.find(target) if nearest is not None else (None, None, None)
        face_hit = surface.find_nearest(target) if surface is not None else (None, None, None, None)
        face_distance = face_hit[3]
        if distance is not None and (face_distance is None or
                                     face_distance - distance > _distance_tolerance(distance)):
            limit = distance + _distance_tolerance(distance)
            points_at_distance = {index}
            points_at_distance.update(other for _, other, separation in nearest.find_range(target, limit)
                                      if separation <= limit)
            samples = [((other, other, other), (1., 0., 0.)) for other in points_at_distance]
            counts["point_vertices"] += 1
        elif face_distance is not None:
            samples = _surface_samples(surface, target, face_hit, points, triangles, vertex_ids)
            counts["surface_vertices"] += 1
        else:
            raise ValueError("无法从已复制的选区找到对应点")

        candidates = []
        for sample in sorted(samples, key=source_key):
            weights = _sample_weights(sample, rows)
            # A shared triangle edge can yield the same candidate weight via
            # both faces. Keep its lowest source key as the representative.
            if not any(_squared_difference(weights, other) <= 1e-24 for _, other in candidates):
                candidates.append((sample, weights))
        if len(candidates) > 1:
            ambiguous[vertex] = candidates
        else:
            chosen[vertex], anchors[vertex] = candidates[0]

    # Anchors contain only the first pass results. Ambiguous vertices cannot
    # affect a second-pass decision, even if they have already been resolved.
    for vertex, candidates in ambiguous.items():
        adjacent = [anchors[other] for other in neighbors[vertex] if other in anchors]
        if adjacent:
            scores = [fsum(_squared_difference(weights, anchor) for anchor in adjacent) / len(adjacent)
                      for _, weights in candidates]
            minimum = min(scores)
            best = [candidate for candidate, score in zip(candidates, scores)
                    if isclose(score, minimum, rel_tol=1e-12, abs_tol=1e-24)]
        else:
            best = candidates
        counts["neighbor_resolved" if adjacent and len(best) == 1 else "fixed_resolved"] += 1
        chosen[vertex] = best[0][0]

    ids, factors = [], []
    for vertex in targets:
        corners, weights = chosen[vertex]
        ids.extend(corners)
        factors.extend(weights)
    geo.write_array(prefix.with_suffix(".match_ids"), ids, "I")
    geo.write_array(prefix.with_suffix(".match_factors"), factors)
    return counts


def _target_stamp(context, obj, rig, mesh, vertices, clipboard_mode):
    points = dict(zip((vertex.index for vertex in vertices), _points(context, obj, mesh, vertices, clipboard_mode)))
    neighbors = {vertex.index: sorted({other.index for edge in vertex.link_edges
                                       if (other := edge.other_vert(vertex)).index in points})
                 for vertex in vertices}
    edges = [(vertex, other) for vertex, adjacent in neighbors.items() for other in adjacent if vertex < other]
    stamp = geo.signature((list(points.values()), (list(points), *edges)))
    target = dict(object=obj.session_uid, data=obj.data.session_uid, rig=rig.session_uid, selection=stamp)
    if clipboard_mode == "current":
        target.update(frame=context.scene.frame_current, subframe=context.scene.frame_subframe)
    return points, neighbors, target


def _map(context, prefix, clip, obj, rig, mesh, vertices):
    clipboard_mode = clip["clipboard_mode"]
    points, neighbors, target = _target_stamp(context, obj, rig, mesh, vertices, clipboard_mode)
    source_names = sorted({name for row in clip["rows"] for name in row})
    heads = clip.get("bind_heads", {})
    bones = [dict(index=index, name=name, bind_head=heads.get(name)) for index, name in enumerate(source_names)]
    names, _ = _match_bones(rig, bones)
    columns = {name: index for index, name in enumerate(source_names)}
    row_offsets, row_columns, row_weights = [0], [], []
    for row in clip["rows"]:
        for col, value in sorted((columns[name], weight) for name, weight in row.items()):
            row_columns.append(col)
            row_weights.append(value)
        row_offsets.append(len(row_columns))
    geo.write_array(prefix.with_suffix(".offsets"), row_offsets, "I")
    geo.write_array(prefix.with_suffix(".cols"), row_columns, "I")
    geo.write_array(prefix.with_suffix(".values"), row_weights)
    geo.write_array(prefix.with_suffix(".dq"), [0.] * len(clip["rows"]))
    counts = _match_positions(prefix, clip, points, neighbors, dict(zip(source_names, names)))
    return dict(counts, index=0, vertices=len(clip["rows"]), target_vertices=len(vertices),
                influences=len(names), nonzero=len(row_weights), skinning_method=0,
                bones=bones, clipboard_mode=clipboard_mode,
                target_names=names, target=target, name=obj.name)


def _write_rows(obj, mesh, vertices, desired, bone_names):
    import bmesh

    groups = obj.vertex_groups
    owned = {group.index: group.name for group in groups if group.name in bone_names}
    locked = {group.index: group.name for group in groups if group.name in bone_names and group.lock_weight}
    layer = mesh.verts.layers.deform.active
    previous = [{index: weight for index, weight in vertex[layer].items() if index in owned}
                if layer is not None else {} for vertex in vertices]
    for before, after in zip(previous, desired):
        for index, name in locked.items():
            if before.get(index, 0.) != after.get(name, 0.):
                raise ValueError(f"骨骼顶点组已锁定：{name}")
    active = groups.active_index
    created = []
    changed = []
    try:
        for name in sorted({name for row in desired for name in row} - set(owned.values())):
            group = groups.new(name=name)
            created.append(group)
            if group.name != name:
                raise RuntimeError(f"无法创建精确骨骼顶点组：{name}")
        indices = {group.name: group.index for group in groups if group.name in bone_names}
        layer = mesh.verts.layers.deform.verify()
        for index, (vertex, before, after) in enumerate(zip(vertices, previous, desired)):
            values = {indices[name]: weight for name, weight in after.items()}
            # Preserve explicitly stored zero memberships of locked groups.
            values.update((key, value) for key, value in before.items() if key in locked)
            if before != values:
                changed.append(index)
                item = vertex[layer]
                for key in before.keys() - values.keys():
                    del item[key]
                for key, weight in values.items():
                    if before.get(key) != weight:
                        item[key] = weight
        bmesh.update_edit_mesh(obj.data, loop_triangles=False, destructive=False)
    except Exception as exc:
        try:
            deform_indices = set(owned) | {group.index for group in created}
            for index in changed:
                item = vertices[index][layer]
                for key in list(item.keys()):
                    if key in deform_indices:
                        del item[key]
                for key, weight in previous[index].items():
                    item[key] = weight
            for group in reversed(created):
                groups.remove(group)
            bmesh.update_edit_mesh(obj.data, loop_triangles=False, destructive=False)
        except Exception as rollback:
            raise RuntimeError(f"权重粘贴失败，恢复也失败：{exc}；{rollback}") from exc
        raise RuntimeError(f"权重粘贴失败，已恢复原权重：{exc}") from exc
    finally:
        if groups:
            groups.active_index = active


def _apply(context, prefix, entry, obj, rig, mesh, vertices, clipboard_mode):
    _, _, target = _target_stamp(context, obj, rig, mesh, vertices, clipboard_mode)
    if target != entry["target"] or len(vertices) != entry["vertices"]:
        raise ValueError("目标网格、骨架或选区已变化，请检查帧和姿势后重新粘贴")
    copied = entry["copied_bones"]
    names, position_matches = _match_bones(rig, copied)
    if names != entry["target_names"]:
        raise ValueError("目标骨骼匹配已变化，请重新粘贴")
    by_column = {bone["index"]: name for bone, name in zip(copied, names)}
    imported = skin._read_skin(prefix, entry, {bone["index"]: by_column[bone["index"]] for bone in entry["bones"]})
    rows = [{} for _ in vertices]
    for name, values in imported.items():
        for weight, indices in values.items():
            for index in indices:
                rows[index][name] = weight
    _write_rows(obj, mesh, vertices, rows, {bone.name for bone in skin._deform_bones(rig)})
    return dict(name=obj.name, vertices=len(vertices), surface_vertices=entry["surface_vertices"],
                point_vertices=entry["point_vertices"], position_matched_bones=position_matches,
                neighbor_resolved=entry["neighbor_resolved"], fixed_resolved=entry["fixed_resolved"],
                clipboard_mode=clipboard_mode)


def _run(context, operation, directory, meshes, clipboard_mode):
    import bpy

    namespace = bpy.app.driver_namespace
    clip = namespace.get(_CLIPBOARD)
    if operation == "clipboard_map":
        if clip is None:
            raise ValueError("请先复制蒙皮选区")
        if clip.get("clipboard_mode") != clipboard_mode:
            raise ValueError("匹配位置和复制时不一致，请按所选姿势重新复制选区")
    obj, rig, mesh, vertices = _selection(context)
    if operation == "clipboard_copy":
        clip = _copy(context, obj, rig, mesh, vertices, clipboard_mode)
        namespace[_CLIPBOARD] = clip
        return dict(name=clip["name"], vertices=len(vertices), triangles=len(clip["triangles"]),
                    clipboard_mode=clipboard_mode)
    prefix = directory / "mesh-0"
    if operation == "clipboard_map":
        return _map(context, prefix, clip, obj, rig, mesh, vertices)
    entry, = meshes
    if entry.get("clipboard_mode") != clipboard_mode:
        raise ValueError("粘贴的匹配位置已变化，请重新复制选区")
    return _apply(context, prefix, entry, obj, rig, mesh, vertices, clipboard_mode)


def run(operation, directory, meshes=(), scene=None, clipboard_mode="bind"):
    import bpy

    if clipboard_mode not in ("bind", "current"):
        raise ValueError("不支持的蒙皮选区匹配位置")
    path = Path(directory).resolve()
    if not path.is_dir() or not path.name.startswith("qz-skin-transfer-"):
        raise ValueError("无效的蒙皮权重交换目录")
    context = bpy.context
    window = context.window or next(iter(context.window_manager.windows), None)
    if window is None or (scene is not None and scene != window.scene.session_uid):
        raise ValueError("Blender 场景或窗口已变化")
    with context.temp_override(window=window):
        return _run(context, operation, path, meshes, clipboard_mode)
