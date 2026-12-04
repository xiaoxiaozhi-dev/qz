"""Reflect existing Maya mesh vertices across a world-origin plane."""
from collections import Counter, defaultdict
from math import isfinite

from maya_actions._local_mirror_match import Region, connected_match, nearest
from maya_actions._maya_mirror_snap import reflect, selection_shells
from maya_bridge import register_action


_PRIMITIVES = {"polyPlane", "polyCube", "polySphere", "polyCylinder", "polyCone",
               "polyTorus", "polyDisc", "polyPrism", "polyPyramid", "polyPipe"}


def _dag(om, name):
    selection = om.MSelectionList()
    selection.add(name)
    return selection.getDagPath(0)


def _selected(cmds, om):
    kinds = {om.MFn.kMeshPolygonComponent: "faces", om.MFn.kMeshVertComponent: "vertices",
             om.MFn.kMeshEdgeComponent: "edges", om.MFn.kMeshMapComponent: "uvs"}
    options = "请选择多边形网格，或选择要镜像的点、边、面、UV"
    records = {}
    # Maya can group several component types into one active selection item.
    # Resolve the compact component ranges individually to retain each type.
    for item in cmds.ls(selection=True, long=True) or []:
        try:
            path, component = om.MSelectionList().add(item).getComponent(0)
        except (TypeError, RuntimeError):
            raise ValueError(options) from None
        if path.hasFn(om.MFn.kTransform) and component.isNull():
            shapes = cmds.listRelatives(path.fullPathName(), shapes=True, noIntermediate=True,
                                        fullPath=True, type="mesh") or []
            if len(shapes) != 1:
                raise ValueError("每个选中的物体必须有一张可见多边形网格")
            path = _dag(om, shapes[0])
        if not path.hasFn(om.MFn.kMesh) or cmds.getAttr(path.fullPathName() + ".intermediateObject"):
            raise ValueError(options)
        name = path.fullPathName()
        if component.isNull():
            records[name] = path, None
        else:
            kind = kinds.get(component.apiType())
            if kind is None:
                raise ValueError(options)
            picked = records.setdefault(name, (path, {}))[1]
            if picked is not None:
                indexed = om.MFnSingleIndexedComponent(component)
                ids = range(indexed.getCompleteData()) if indexed.isComplete else indexed.getElements()
                picked.setdefault(kind, set()).update(ids)
    if not 1 <= len(records) <= 2:
        raise ValueError("请一次选择一张或两张多边形网格")
    return [records[name] for name in sorted(records)]


def _uv_corners(geometry, selected_uvs):
    counts, ids = geometry.getAssignedUVs()
    selected_corners, found = {}, set()
    offset = 0
    for face, count in enumerate(counts):
        matches = [(corner, ids[i]) for corner, i in enumerate(range(offset, offset + count))
                   if ids[i] in selected_uvs]
        offset += count
        if matches:
            vertices = geometry.getPolygonVertices(face)
            selected_corners[face] = {vertices[corner] for corner, _ in matches}
            found.update(index for _, index in matches)
    if found != selected_uvs:
        raise ValueError("当前 UV 集的选区含未关联到网格顶点的 UV")
    return selected_corners


def _components(om, path, geometry, picked):
    faces = {face: tuple(geometry.getPolygonVertices(face)) for face in sorted(picked.get("faces", ()))}
    selected_vertices = set(picked.get("vertices", ()))
    selected_edges = {tuple(sorted(geometry.getEdgeVertices(edge))) for edge in picked.get("edges", ())}
    explicit = selected_vertices | {v for edge in selected_edges for v in edge}
    explicit.update(v for row in faces.values() for v in row)
    uv_corners = _uv_corners(geometry, picked["uvs"]) if picked.get("uvs") else {}
    vertices = explicit | {v for row in uv_corners.values() for v in row}
    if not (picked.keys() - {"faces"}):
        return vertices, faces, ()

    candidates = {face: tuple(geometry.getPolygonVertices(face)) for face in uv_corners}
    for face, row in candidates.items():
        allowed = explicit | uv_corners[face]
        selected_edges.update(tuple(sorted((row[i - 1], v))) for i, v in enumerate(row)
                              if v in allowed and row[i - 1] in allowed)

    iterator = om.MItMeshVertex(path)
    candidate_ids = set(candidates)
    for vertex in explicit:
        iterator.setIndex(vertex)
        candidate_ids.update(iterator.getConnectedFaces())
        if vertex in selected_vertices:
            selected_edges.update(tuple(sorted((vertex, w))) for w in iterator.getConnectedVertices()
                                  if w in vertices)

    # A complete face may supply seam evidence when all its corners were
    # selected in one connected region. Two unconnected selected edges must
    # not become one region simply because they cover a quad's four vertices.
    shells = defaultdict(set)
    rings = [tuple((0, v) for v in row) for row in faces.values()]
    links = [((0, u), (0, v)) for u, v in selected_edges]
    for i, (_, component) in enumerate(selection_shells(rings, links)):
        for _, v in component:
            shells[v].add(i)
    for face in sorted(candidate_ids - faces.keys()):
        row = candidates.get(face)
        if row is None:
            row = tuple(geometry.getPolygonVertices(face))
        corners = uv_corners.get(face, ())
        if (row and all(v in explicit or v in corners for v in row)
                and shells[row[0]].intersection(*(shells[v] for v in row[1:]))):
            faces[face] = row
    return vertices, faces, selected_edges


def _world_data(om, selected):
    points, faces, edges = {}, [], []
    for group, (path, picked) in enumerate(selected):
        geometry = om.MFnMesh(path)
        world = geometry.getPoints(om.MSpace.kWorld)
        if picked is None:
            vertices = range(len(world))
            counts, connections = geometry.getVertices()
            offset = 0
            for face, count in enumerate(counts):
                faces.append((group, face, tuple((group, connections[i])
                                                for i in range(offset, offset + count))))
                offset += count
        else:
            vertices, component_faces, component_edges = _components(om, path, geometry, picked)
            faces.extend((group, face, tuple((group, v) for v in row))
                         for face, row in component_faces.items())
            edges.extend(((group, u), (group, v)) for u, v in component_edges)
        for i in vertices:
            p = world[i]
            points[group, i] = (p.x, p.y, p.z)
    if not all(isfinite(value) for point in points.values() for value in point):
        raise ValueError("选区包含非有限世界坐标")
    return points, faces, edges


def _face_uvs(om, selected, faces):
    uv, meshes = [], {}
    for group, face, vertices in faces:
        if group not in meshes:
            geometry = om.MFnMesh(selected[group][0])
            uv_set = geometry.currentUVSetName()
            if not uv_set:
                raise ValueError("选区没有当前 UV 集")
            meshes[group] = geometry, uv_set, *geometry.getUVs(uv_set)
        geometry, uv_set, u, v = meshes[group]
        corners = []
        for i in range(len(vertices)):
            try:
                index = geometry.getPolygonUVid(face, i, uv_set)
            except (RuntimeError, ValueError):
                raise ValueError("选区有未分配 UV 的面角") from None
            if not 0 <= index < len(u) or not isfinite(u[index]) or not isfinite(v[index]):
                raise ValueError("选区有无效 UV 的面角")
            corners.append(((group, index), complex(u[index], v[index])))
        uv.append(corners)
    return uv


def _region(om, selected, points, plane, faces, mode):
    active = set(points)
    allowed = active | plane.keys()
    edges = Counter()
    kept = []
    for group, face, vertices in faces:
        if not active.intersection(vertices):
            continue
        for i, v in enumerate(vertices):
            w = vertices[i - 1]
            if v in allowed and w in allowed:
                edges[tuple(sorted((v, w)))] += 1
        if all(v in allowed for v in vertices):
            kept.append((group, face, vertices))
    anchors = {v: plane[v] for edge in edges for v in edge if v in plane}
    uv = _face_uvs(om, selected, kept) if mode == "uv" else None
    return Region({**points, **anchors}, active, [row[2] for row in kept], edges, uv)


def _side_mapping(om, selected, reflected, target, plane, faces, mode):
    a = _region(om, selected, reflected, plane, faces, mode)
    b = _region(om, selected, target, plane, faces, mode)
    mapping = {w: v for v, w in connected_match(a, b, mode).items() if w in target}
    if mapping.keys() != target.keys() or set(mapping.values()) != reflected.keys():
        raise ValueError("无法一一覆盖两侧顶点，未镜像")
    return mapping


def _require_side_faces(faces, source, target):
    incidents = Counter()
    for _, _, ring in faces:
        left, right = not source.isdisjoint(ring), not target.isdisjoint(ring)
        if left and right:
            raise ValueError("选区仍有面横跨中线，无法匹配两侧完整面，请用最近点")
        incidents.update(tuple(sorted((ring[i - 1], v))) for i, v in enumerate(ring))
    if max(incidents.values(), default=0) > 2:
        raise ValueError("连续选区含非流形边，无法唯一验证两侧对应")


def _split_at_self_matches(points, axis, direction):
    reflected = {v: reflect(p, axis) for v, p in points.items()}
    matches, _ = nearest(points, reflected)
    middle = {v for v, match in matches.items() if v == match}
    sign = 1 if direction == "positive_to_negative" else -1
    source = {v for v, p in points.items() if v not in middle and p[axis] * sign > 0}
    target = {v for v, p in points.items() if v not in middle and p[axis] * sign < 0}
    return source, target, middle


def _matched_positions(om, selected, points, faces, source, target, plane, axis, mode):
    if target and not source:
        raise ValueError("选区识别中线后没有可用于匹配的同片源点")
    reflected = {v: reflect(points[v], axis) for v in source}
    targets = {v: points[v] for v in target}
    stats = dict(source_vertices=len(source), target_vertices=len(target))
    if mode == "nearest":
        mapping, spatial_stats = nearest(reflected, targets)
        stats.update(spatial_stats)
    else:
        mapping = _side_mapping(om, selected, reflected, targets,
                                {v: points[v] for v in plane}, faces, mode)
    return {v: reflected[w] for v, w in mapping.items()}, stats


def _plan_positions(om, selected, points, faces, edges, axis, direction, mode, center):
    index = "XYZ".index(axis)
    source, target, plane = _split_at_self_matches(points, index, direction)
    if (not any(p[index] > 0 for p in points.values())
            or not any(p[index] < 0 for p in points.values())):
        raise ValueError(f"选区必须包含世界 {axis}=0 平面两侧的顶点")
    rings = [row[2] for row in faces]
    if mode != "nearest":
        uncovered = points.keys() - {v for ring in rings for v in ring}
        if any(selected[group][1] is not None for group, _ in uncovered):
            raise ValueError("按拓扑或按 UV 匹配需要完整的面，请补齐选区或改用按最近顶点")
    shells = list(selection_shells(rings, edges))
    occurrences = Counter(v for _, vertices in shells for v in vertices)
    desired = {v: points[v][:index] + (0.,) + points[v][index + 1:]
               for v in plane if center and points[v][index] != 0}
    consumed, remaining = set(), set(points)
    stats = Counter(source_vertices=0, target_vertices=0, continuous_shells=0,
                    center_vertices=len(plane), centered_vertices=len(desired))
    if mode == "nearest":
        stats.update(reused=0, ties=0)
    max_distance = 0.

    def add_matches(region_points, region_faces, left, right, middle):
        nonlocal max_distance
        updates, counts = _matched_positions(
            om, selected, region_points, region_faces, left, right, middle, index, mode)
        max_distance = max(max_distance, counts.pop("max_distance_cm", 0.))
        desired.update(updates)
        stats.update(counts)

    for indices, vertices in shells:
        if source.isdisjoint(vertices) or target.isdisjoint(vertices):
            continue
        if any(occurrences[v] > 1 for v in vertices):
            raise ValueError("连续选区面片与其他选中面片仅共享顶点，请分别选择")
        region_points = {v: points[v] for v in vertices}
        region_faces = [faces[i] for i in indices]
        left, right, middle = source & vertices, target & vertices, plane & vertices
        if mode != "nearest":
            _require_side_faces(region_faces, left, right)
        add_matches(region_points, region_faces, left, right, middle)
        consumed.update(indices)
        remaining.difference_update(vertices)
        stats["continuous_shells"] += 1

    if source & remaining or target & remaining:
        side_faces = [row for i, row in enumerate(faces) if i not in consumed]
        raw = {v: points[v] for v in remaining}
        left, right, middle = source & remaining, target & remaining, plane & remaining
        if not left or not right:
            raise ValueError("分离选区需要同时选择镜像源侧和目标侧")
        add_matches(raw, side_faces, left, right, middle)
    if mode == "nearest":
        stats["max_distance_cm"] = max_distance
    return desired, stats


def _connected_tweaks(om, path):
    node = om.MFnDependencyNode(path.node())
    tweaks = node.findPlug("pnts", False)
    connected = set()
    for plug in node.getConnections():
        if plug.isChild:
            plug = plug.parent()
        if plug == tweaks:
            raise ValueError(f"{path.fullPathName()} 的顶点偏移数组已连接")
        if plug.isElement and plug.array() == tweaks:
            connected.add(plug.logicalIndex())
    return connected


def _safe_tweak_history(om, path):
    source = om.MFnDependencyNode(path.node()).findPlug("inMesh", False).sourceWithConversion()
    if source.isNull:
        return True
    node = om.MFnDependencyNode(source.node())
    if node.typeName in _PRIMITIVES or node.typeName == "skinCluster":
        return True

    # groupParts carries component membership through the geometry stream.
    visited = set()
    while node.typeName == "groupParts":
        node_id = node.uuid().asString()
        if node_id in visited or source != node.findPlug("outputGeometry", False):
            return False
        visited.add(node_id)
        source = node.findPlug("inputGeometry", False).sourceWithConversion()
        if source.isNull:
            return False
        node = om.MFnDependencyNode(source.node())
    if not visited or node.typeName != "mesh":
        return False
    mesh_output = (source == node.findPlug("outMesh", False)
                   or (source.isElement and source.array() == node.findPlug("worldMesh", False)))
    return (mesh_output
            and node.findPlug("intermediateObject", False).asBool()
            and node.findPlug("inMesh", False).sourceWithConversion().isNull)


def _tweak_plan(cmds, om, selected, desired):
    plan, snapshots = [], {}
    # Geometry is in internal centimeters, but cmds reads and writes floatLinear
    # point tweaks in the scene's current distance unit.
    cm_per_unit = om.MDistance(1., om.MDistance.uiUnit()).asCentimeters()
    for group, (path, _) in enumerate(selected):
        geometry = om.MFnMesh(path)
        before = geometry.getPoints(om.MSpace.kObject)
        targets = {v: point for (index, v), point in desired.items() if index == group}
        if not targets:
            snapshots[group] = before, {}
            continue
        name = path.fullPathName()
        if path.isInstanced() or cmds.referenceQuery(name, isNodeReferenced=True):
            raise ValueError(f"{name} 是实例或引用网格，无法安全写入顶点")
        if not _safe_tweak_history(om, path):
            raise ValueError(f"{name} 的历史栈未验证可安全写入，"
                             "请使用基础网格、仅带材质分组的基础网格或直接连接的蒙皮")
        if any(cmds.listConnections(name + "." + attr, s=False, d=True)
               for attr in ("outMesh", "worldMesh")):
            raise ValueError(f"{name} 的输出被其他几何使用，无法保证只改变目标顶点")
        matrix = path.inclusiveMatrix()
        if matrix.isSingular():
            raise ValueError(f"{name} 的世界变换不可逆")
        inverse = matrix.inverse()
        existing = set(cmds.getAttr(name + ".pnts", multiIndices=True) or [])
        connected = _connected_tweaks(om, path)
        local = {}
        for i, point in sorted(targets.items()):
            result = om.MPoint(*point) * inverse
            original = before[i]
            if all(a == b for a, b in zip(result, original)):
                continue
            plug = f"{name}.pnts[{i}]"
            if i in connected or not cmds.getAttr(plug, settable=True):
                raise ValueError(f"{name}.vtx[{i}] 的顶点偏移被锁定或连接")
            previous = cmds.getAttr(plug)[0] if i in existing else None
            offset = previous if previous is not None else (0., 0., 0.)
            value = tuple(offset[j] * cm_per_unit + result[j] - original[j] for j in range(3))
            if not all(isfinite(v) and abs(v) <= 3.4028234e38 for v in value):
                raise ValueError(f"{name}.vtx[{i}] 的目标超出 Maya 网格坐标范围")
            plan.append((plug, tuple(v / cm_per_unit for v in value), previous))
            local[i] = result
        snapshots[group] = before, local
    return plan, snapshots


def _verify(om, selected, snapshots, rollback=False):
    moved = 0
    for group, (path, _) in enumerate(selected):
        original, targets = snapshots[group]
        current = om.MFnMesh(path).getPoints(om.MSpace.kObject)
        if len(current) != len(original):
            raise RuntimeError("写入后网格顶点数变化")
        for i, point in enumerate(current):
            if rollback or i not in targets:
                valid = point == original[i]
            else:
                expected = targets[i]
                valid = all(abs(point[j] - expected[j]) <= max(1e-5, abs(expected[j]) * 3e-7)
                            for j in range(3))
                moved += point != original[i]
            if not valid:
                raise RuntimeError(f"{path.fullPathName()}.vtx[{i}] 写入后读回不一致")
    return moved


def _apply(cmds, om, selected, desired):
    plan, snapshots = _tweak_plan(cmds, om, selected, desired)
    if not plan:
        return 0
    if not cmds.undoInfo(query=True, state=True):
        raise ValueError("请启用 Maya 撤销后再镜像")
    written = []
    recovery_error = None
    try:
        cmds.undoInfo(openChunk=True, chunkName="QzLocalMirror")
        try:
            try:
                for plug, value, previous in plan:
                    cmds.setAttr(plug, *value, type="float3")
                    written.append((plug, previous))
                # Maya can cache the old mesh after creating a sparse pnts entry.
                names = [path.fullPathName() for group, (path, _) in enumerate(selected)
                         if snapshots[group][1]]
                cmds.dgdirty(names)
                return _verify(om, selected, snapshots)
            except Exception:
                # Keep a failed chunk neutral even if the user later redoes it.
                try:
                    for plug, previous in reversed(written):
                        if previous is None:
                            cmds.removeMultiInstance(plug)
                        else:
                            cmds.setAttr(plug, *previous, type="float3")
                except Exception as recovery:
                    recovery_error = recovery
                raise
        finally:
            cmds.undoInfo(closeChunk=True)
    except Exception as error:
        if not written:
            raise
        try:
            cmds.undo()
            _verify(om, selected, snapshots, rollback=True)
        except Exception as recovery:
            raise RuntimeError(f"镜像失败且未能确认回滚：{error}；{recovery}") from error
        if recovery_error is not None:
            raise RuntimeError(f"镜像失败，已恢复原顶点。请勿重做该失败操作：{recovery_error}") from error
        raise RuntimeError(f"镜像失败，已恢复原顶点：{error}") from error


@register_action("local_mirror")
def local_mirror(axis="X", direction="positive_to_negative", mode="nearest", center=True):
    from maya import cmds
    from maya.api import OpenMaya as om

    if axis not in ("X", "Y", "Z") or direction not in ("positive_to_negative", "negative_to_positive"):
        raise ValueError("镜像轴或方向无效")
    if mode not in ("nearest", "topology", "uv"):
        raise ValueError("未知镜像匹配方式")
    if not isinstance(center, bool):
        raise ValueError("中线归零开关无效")
    selected = _selected(cmds, om)
    points, faces, edges = _world_data(om, selected)
    desired, stats = _plan_positions(om, selected, points, faces, edges, axis, direction, mode, center)
    return dict(axis=axis, changed_vertices=_apply(cmds, om, selected, desired), **stats)
