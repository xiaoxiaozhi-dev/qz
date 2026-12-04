"""Copy selected Maya skin weights and paste via isolated native skin clusters."""
from array import array
from math import fsum, isfinite
from time import perf_counter

from maya_actions.skin_weight_geometry import input_mesh
from maya_actions.skin_weights import _Mesh
from maya_bridge import register_action


_clipboard = None
# Maya's closest-point interpolation can round slightly below zero.
_NATIVE_NEGATIVE_TOLERANCE = 1e-7


def _selected(om):
    selection = om.MGlobal.getActiveSelectionList()
    vertex, edge, face = (om.MFn.kMeshVertComponent, om.MFn.kMeshEdgeComponent,
                          om.MFn.kMeshPolygonComponent)
    path = None
    ids = set()
    for index in range(selection.length()):
        try:
            mesh, components = selection.getComponent(index)
        except (TypeError, RuntimeError):
            raise ValueError("请选择一个蒙皮网格的顶点、边或面") from None
        if (not mesh.hasFn(om.MFn.kMesh) or components.isNull()
                or components.apiType() not in (vertex, edge, face)):
            raise ValueError("请选择一个蒙皮网格的顶点、边或面")
        if path is not None and path != mesh:
            raise ValueError("请一次只选择一个蒙皮网格的组件")
        path = mesh
        fn = om.MFnSingleIndexedComponent(components)
        kind = components.apiType()
        elements = range(fn.getCompleteData()) if fn.isComplete else fn.getElements()
        if kind == vertex:
            ids.update(elements)
        else:
            geometry = om.MFnMesh(path)
            if kind == face and fn.isComplete:
                ids.update(geometry.getVertices()[1])
            else:
                vertices_for = geometry.getEdgeVertices if kind == edge else geometry.getPolygonVertices
                for element in elements:
                    ids.update(vertices_for(element))
    if not ids:
        raise ValueError("请选择要复制或粘贴的顶点、边或面")
    return _Mesh(path.fullPathName()), sorted(ids)


def _geometry(mesh, mode):
    output = mesh.om.MFnMesh(mesh.path)
    if mode == "current":
        return output
    geometry = input_mesh(mesh.shape)
    if (geometry.numVertices != output.numVertices or
            tuple(map(list, geometry.getVertices())) != tuple(map(list, output.getVertices()))):
        raise ValueError("蒙皮输入与当前网格的顶点编号或面连接不一致")
    return geometry


def _points(mesh, ids, geometry=None, mode="current"):
    if geometry is None:
        geometry = _geometry(mesh, mode)
    if mode == "current":
        points = geometry.getPoints(mesh.om.MSpace.kWorld)
        result = [(points[i].x, points[i].y, points[i].z) for i in ids]
    else:
        points = geometry.getPoints(mesh.om.MSpace.kObject)
        matrix = mesh.path.inclusiveMatrix()
        transformed = (points[i] * matrix for i in ids)
        result = [(p.x, p.y, p.z) for p in transformed]
    if not all(isfinite(value) for p in result for value in p):
        raise ValueError("选区包含无效的世界坐标")
    return result


def _rows(mesh, ids):
    values = array("d")
    for start in range(0, len(ids), mesh.batch_size):
        values.extend(mesh.read(ids[start:start + mesh.batch_size]))
    return values


def _write(mesh, ids, values):
    for start in range(0, len(ids), mesh.batch_size):
        batch = ids[start:start + mesh.batch_size]
        mesh.write(batch, values[start * mesh.width:(start + len(batch)) * mesh.width])


def _validate(values, width):
    if not all(isfinite(value) and value >= 0 for value in values):
        raise ValueError("选区包含负值或非有限权重")
    if any(not any(values[i:i + width]) for i in range(0, len(values), width)):
        raise ValueError("选区包含全零权重")


def _validate_native(values, width, ids):
    affected = set()
    for i, value in enumerate(values):
        if not isfinite(value) or value < -_NATIVE_NEGATIVE_TOLERANCE:
            raise ValueError(f"目标顶点 {ids[i // width]} 的插值权重无效（{value:.9g}）")
        if value < 0:
            values[i] = 0.
            affected.add(i // width)
    for row, vertex in enumerate(ids):
        start = row * width
        weights = values[start:start + width]
        if not any(weights):
            raise ValueError(f"目标顶点 {vertex} 的插值权重全零")
        if row in affected:
            total = fsum(weights)
            values[start:start + width] = array("d", (weight / total for weight in weights))


def _identity(cmds, path):
    return cmds.ls(path, uuid=True)[0]


def _snapshot(cmds, mesh, ids, mode):
    bones = []
    for influence in mesh.influences:
        path = influence.fullPathName()
        position = tuple(cmds.xform(path, q=True, worldSpace=True, translation=True))
        if not all(map(isfinite, position)):
            raise ValueError("影响骨骼包含无效的世界坐标")
        bones.append((_identity(cmds, path), position))
    weights = _rows(mesh, ids)
    _validate(weights, mesh.width)
    local_ids = {v: i for i, v in enumerate(ids)}
    geometry = _geometry(mesh, mode)
    _, corners = geometry.getTriangles()
    triangles = []
    for i in range(0, len(corners), 3):
        triangle = tuple(local_ids.get(corners[i + j]) for j in range(3))
        if None not in triangle:
            triangles.append(triangle)
    return dict(points=_points(mesh, ids, geometry, mode), weights=weights, bones=bones,
                triangles=triangles, mode=mode)


def _proxy(cmds, om, group, points, bones, name, triangles=()):
    node = cmds.createNode("transform", name=name, parent=group)
    selection = om.MSelectionList()
    selection.add(cmds.ls(node, long=True)[0])
    verts = [om.MPoint(*point) for point in points]
    indices = [v for face in triangles for v in face]
    covered = set(indices)
    helpers = []
    # Isolated samples need a face for Maya's nearest-surface query.
    for index, (x, y, z) in enumerate(points):
        if index in covered:
            continue
        delta = max(0.0001, abs(x) * 0.000001, abs(y) * 0.000001)
        j = len(verts)
        verts.extend((om.MPoint(x + delta, y, z), om.MPoint(x, y + delta, z)))
        indices.extend((index, j, j + 1))
        helpers.extend((index, index))
    shape = om.MFnMesh().create(verts, [3] * (len(indices) // 3), indices, parent=selection.getDependNode(0))
    path = om.MFnDagNode(shape).fullPathName()
    cmds.skinCluster(bones, path, toSelectedBones=True, normalizeWeights=0, obeyMaxInfluences=False)
    return _Mesh(path), helpers


def _native_rows(cmds, mesh, ids, clip):
    om = mesh.om
    target_points = _points(mesh, ids, mode=clip["mode"])
    target_names = {_identity(cmds, bone.fullPathName()): bone.fullPathName() for bone in mesh.influences}
    previous = om.MGlobal.getActiveSelectionList()
    poses = set(cmds.ls(type="dagPose") or [])
    group = cmds.createNode("transform", name="qzSkinClipboardTemp#")
    try:
        src_bones = []
        for index, (key, position) in enumerate(clip["bones"]):
            bone = target_names.get(key)
            if bone is None:
                bone = cmds.createNode("joint", name=f"qzSkinClipboardJoint{index}#", parent=group)
                cmds.xform(bone, worldSpace=True, translation=position)
                bone = cmds.ls(bone, long=True)[0]
            src_bones.append(bone)
        src, helpers = _proxy(cmds, om, group, clip["points"], src_bones, "source", clip["triangles"])
        dst, _ = _proxy(cmds, om, group, target_points, list(target_names.values()), "target")
        source_ids = list(range(len(clip["points"])))
        target_ids = list(range(len(ids)))
        source_cols = {bone: index for index, bone in enumerate(src_bones)}
        src_cols = [source_cols[bone.fullPathName()] for bone in src.influences]
        src_values = array("d", (clip["weights"][i * src.width + j]
                                 for i in source_ids + helpers for j in src_cols))
        _write(src, list(range(src.vertices)), src_values)
        _write(dst, target_ids, array("d", [0.]) * (len(ids) * dst.width))
        outside = list(range(len(target_ids), dst.vertices))
        # Distinct invalid-as-source rows let us detect writes outside the components.
        sentinel = array("d", [.125]) * (len(outside) * dst.width)
        _write(dst, outside, sentinel)
        cmds.select([f"{src.shape}.vtx[0:{len(source_ids)-1}]",
                     f"{dst.shape}.vtx[0:{len(target_ids)-1}]"], replace=True)
        cmds.copySkinWeights(noMirror=True, surfaceAssociation="closestPoint", smooth=True,
                             influenceAssociation=["name", "closestJoint"])
        if _rows(dst, outside) != sentinel:
            raise ValueError("Maya 原生命令未能限制目标选区，未粘贴")
        values = _rows(dst, target_ids)
        try:
            _validate_native(values, dst.width, ids)
        except ValueError as exc:
            raise ValueError(f"Maya 原生表面匹配未为全部目标顶点生成有效权重，未修改目标：{exc}") from None
        cols = {bone.fullPathName(): index for index, bone in enumerate(dst.influences)}
        order = [cols[bone.fullPathName()] for bone in mesh.influences]
        return array("d", (values[i * dst.width + j] for i in target_ids for j in order))
    finally:
        try:
            cmds.delete(group)
            created = sorted(set(cmds.ls(type="dagPose") or []) - poses)
            if created:
                cmds.delete(created)
        finally:
            om.MGlobal.setActiveSelectionList(previous)


@register_action("skin_weight_clipboard")
def skin_weight_clipboard(op, mode="current"):
    from maya import cmds
    from maya.api import OpenMaya as om

    global _clipboard
    started = perf_counter()
    if op not in ("copy", "paste"):
        raise ValueError("未知的蒙皮剪贴板操作")
    if mode not in ("current", "bind"):
        raise ValueError("未知的权重匹配姿势")
    if op == "paste" and _clipboard is None:
        raise ValueError("请先复制选区权重")
    if op == "paste" and _clipboard.get("mode") != mode:
        raise ValueError("匹配姿势与复制时不同，请重新复制选区权重")
    mesh, ids = _selected(om)
    if op == "copy":
        _clipboard = _snapshot(cmds, mesh, ids, mode)
    else:
        if cmds.about(apiVersion=True) < 20240000:
            raise ValueError("此 Maya 版本未验证原生选区传递，请使用 Maya 2024 或更新版本")
        values = _native_rows(cmds, mesh, ids, _clipboard)
        original = _rows(mesh, ids)
        settings = mesh.settings()
        try:
            mesh.set_settings(settings)
            _write(mesh, ids, values)
        except Exception:
            _write(mesh, ids, original)
            raise
        finally:
            mesh.set_settings(settings, restore=True)
    return dict(mesh=mesh.shape, vertices=len(ids), elapsed_seconds=perf_counter() - started)
