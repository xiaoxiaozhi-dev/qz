"""Create independent square patches with center follicles for the Maya selection."""
import math

from maya_bridge import register_action

_WORLD_AXES = {"X": (1, 0, 0), "Y": (0, 1, 0), "Z": (0, 0, 1)}


def _components(om, path, component):
    world = om.MSpace.kWorld
    kind = component.apiType()
    mesh = om.MFnMesh(path)
    if kind == om.MFn.kMeshVertComponent:
        vertices = om.MItMeshVertex(path, component)
        while not vertices.isDone():
            yield vertices.position(world), mesh.getVertexNormal(vertices.index(), True, world)
            vertices.next()
    elif kind == om.MFn.kMeshEdgeComponent:
        edges = om.MItMeshEdge(path, component)
        while not edges.isDone():
            normal = om.MVector()
            for face in edges.getConnectedFaces():
                normal += mesh.getPolygonNormal(face, world)
            yield edges.center(world), normal
            edges.next()
    elif kind == om.MFn.kMeshPolygonComponent:
        # Query by face id. Maya 2024 can crash advancing a component polygon iterator.
        faces = om.MFnSingleIndexedComponent(component)
        ids = range(mesh.numPolygons) if faces.isComplete else faces.getElements()
        for face in ids:
            vertices = mesh.getPolygonVertices(face)
            center = om.MVector()
            for vertex in vertices:
                center += om.MVector(mesh.getPoint(vertex, world))
            yield center / len(vertices), mesh.getPolygonNormal(face, world)


def _selection(om, mode, axis, reverse):
    # A single list entry can hold vertices, edges and faces on the same shape.
    # The iterator visits all the component types, getComponent(index) only the first.
    selection = om.MItSelectionList(om.MGlobal.getActiveSelectionList())
    nodes, components = [], []
    while not selection.isDone():
        if selection.itemType() != om.MItSelectionList.kDagSelectionItem:
            selection.next()
            continue
        path, component = selection.getComponent()
        if component.isNull():
            if path.node().apiType() in (om.MFn.kTransform, om.MFn.kJoint):
                nodes.append(path)
        elif path.node().hasFn(om.MFn.kMesh) and component.apiType() in (
            om.MFn.kMeshVertComponent, om.MFn.kMeshEdgeComponent, om.MFn.kMeshPolygonComponent
        ):
            components.append((path, component))
        selection.next()

    z = om.MVector(0, 0, 1)

    def samples():
        # Explicit nodes take precedence over components in a mixed selection.
        if nodes:
            for path in nodes:
                matrix = path.inclusiveMatrix()
                yield om.MPoint() * matrix, z * matrix
        else:
            for path, component in components:
                yield from _components(om, path, component)

    fixed = om.MVector(*_WORLD_AXES[axis]) if axis != "normal" else None
    flip = om.MQuaternion(math.pi, om.MVector(1, 0, 0)).asMatrix() if reverse else None

    def placement(point, normal):
        direction = fixed if fixed is not None else normal
        rotation = om.MQuaternion(z, direction).asMatrix()
        # Flip about the patch's own X axis so its four corners stay in place.
        if reverse:
            rotation = flip * rotation
        matrix = list(rotation)
        # xform(matrix=...) takes translation in internal cm.
        matrix[12:15] = list(point)
        return matrix

    matrices = []
    center, direction = om.MVector(), om.MVector()
    count = 0
    for point, normal in samples():
        point = om.MVector(point)
        normal = normal.normal() if normal.length() > 1e-8 else z
        if mode == "each":
            matrices.append(placement(point, normal))
        else:
            center += point
            direction += normal
        count += 1
    if not count:
        return None

    if mode == "all":
        normal = direction.normal() if direction.length() > 1e-8 else z
        matrices.append(placement(center / count, normal))
    return matrices, count, bool(nodes), bool(nodes and components)


def _create(cmds, group, matrix, size):
    plane = cmds.polyPlane(name="selected_folliclePatch#", width=size, height=size,
                           subdivisionsX=1, subdivisionsY=1, axis=(0, 0, 1),
                           createUVs=2, constructionHistory=False)[0]
    plane = cmds.parent(plane, group, relative=True)[0]
    plane = cmds.ls(plane, long=True)[0]
    cmds.xform(plane, worldSpace=True, matrix=matrix)
    mesh = cmds.listRelatives(plane, shapes=True, noIntermediate=True, fullPath=True)[0]

    follicle = cmds.createNode("transform", name="follicle#", parent=group, skipSelect=True)
    follicle = cmds.ls(follicle, long=True)[0]
    shape = cmds.createNode("follicle", name="follicleShape#", parent=follicle, skipSelect=True)
    # The outputs are already in world space, including any motion of the group.
    cmds.setAttr(follicle + ".inheritsTransform", False)
    cmds.setAttr(shape + ".parameterU", 0.5)
    cmds.setAttr(shape + ".parameterV", 0.5)
    cmds.connectAttr(mesh + ".outMesh", shape + ".inputMesh")
    cmds.connectAttr(mesh + ".worldMatrix[0]", shape + ".inputWorldMatrix")
    cmds.connectAttr(shape + ".outTranslate", follicle + ".translate")
    cmds.connectAttr(shape + ".outRotate", follicle + ".rotate")
    return plane, follicle


@register_action("follicle_patch")
def create_follicle_patch(mode="all", axis="normal", reverse=False, size=1.0):
    from maya import cmds
    from maya.api import OpenMaya as om

    if mode not in ("all", "each") or axis not in ("normal", *_WORLD_AXES) or type(reverse) is not bool:
        return {"count": 0, "warning": "请检查创建方式、朝向和反向选项。"}
    if type(size) not in (int, float) or not math.isfinite(size) or size <= 0:
        return {"count": 0, "warning": "面片大小必须是大于 0 的有效数值。"}

    # Finish reading the entire selection before polyPlane changes it.
    selection = _selection(om, mode, axis, reverse)
    if not selection:
        return {"count": 0, "warning": "请先选择网格的点、边、面，或关节、变换节点。"}
    if not cmds.undoInfo(query=True, state=True):
        return {"count": 0, "warning": "请先开启 Maya 撤销，再创建毛囊面片。"}

    matrices, count, nodes, mixed = selection
    group = None
    cmds.undoInfo(openChunk=True, chunkName="QzFolliclePatch")
    try:
        try:
            group = cmds.createNode("transform", name="folliclePatch_GRP#", skipSelect=True)
            pairs = [_create(cmds, group, matrix, size) for matrix in matrices]
            cmds.select([follicle for _, follicle in pairs], replace=True)
        finally:
            cmds.undoInfo(closeChunk=True)
    except Exception:
        if group:
            cmds.undo()
        raise
    result = dict(group=group, count=len(pairs), source_count=count,
                  source_type="node" if nodes else "component", mixed=mixed)
    if len(pairs) == 1:
        result["patch"], result["follicle"] = pairs[0]
    return result
