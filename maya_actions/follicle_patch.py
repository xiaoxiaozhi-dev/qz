"""Create independent square patches with center follicles for the Maya selection."""
from collections import defaultdict, deque, namedtuple
import math
import re
import uuid

from maya_bridge import register_action

_WORLD_AXES = {"X": (1, 0, 0), "Y": (0, 1, 0), "Z": (0, 0, 1)}
_Sample = namedtuple("_Sample", "point normal edges")
_PARALLEL = math.cos(math.radians(30))


def _components(om, path, component, vectors, rig=None):
    world = om.MSpace.kWorld
    kind = component.apiType()
    mesh = rig.mesh if rig else om.MFnMesh(path)

    def point(i):
        return mesh.getPoint(i) * rig.space if rig else mesh.getPoint(i, world)

    def normal(getter, *args):
        return getter(*args).transformAsNormal(rig.space).normal() if rig else getter(*args, world)

    def edge(a, b):
        # Shared edges contribute once to an overall patch, regardless of face winding.
        key = (a, b) if a < b else (b, a)
        if key not in vectors:
            vectors[key] = point(b) - point(a)
        return key

    if kind == om.MFn.kMeshVertComponent:
        vertices = om.MItMeshVertex(path, component)
        while not vertices.isDone():
            i = vertices.index()
            keys = () if vectors is None else tuple(edge(i, j) for j in vertices.getConnectedVertices())
            yield point(i), normal(mesh.getVertexNormal, i, True), keys, (i,)
            vertices.next()
    elif kind == om.MFn.kMeshEdgeComponent:
        edges = om.MItMeshEdge(path, component)
        while not edges.isDone():
            direction = om.MVector()
            for face in edges.getConnectedFaces():
                direction += normal(mesh.getPolygonNormal, face)
            ids = mesh.getEdgeVertices(edges.index())
            keys = () if vectors is None else (edge(*ids),)
            center = (om.MVector(point(ids[0])) + om.MVector(point(ids[1]))) * .5
            yield center, direction, keys, ids
            edges.next()
    elif kind == om.MFn.kMeshPolygonComponent:
        # Query by face id. Maya 2024 can crash advancing a component polygon iterator.
        faces = om.MFnSingleIndexedComponent(component)
        ids = range(mesh.numPolygons) if faces.isComplete else faces.getElements()
        for face in ids:
            vertices = mesh.getPolygonVertices(face)
            center = om.MVector()
            for vertex in vertices:
                center += om.MVector(point(vertex))
            keys = () if vectors is None else tuple(edge(vertices[i - 1], v) for i, v in enumerate(vertices))
            yield center / len(vertices), normal(mesh.getPolygonNormal, face), keys, tuple(vertices)


def _world_up(om, normal, up):
    projected = up - normal * (normal * up)
    alternate = None
    if projected.length() < 1e-6:
        # Use a stable secondary world axis at a pole, including fixed-axis patches.
        alternate = "Y" if abs(normal.y) < 0.9 else "Z"
        other = om.MVector(*_WORLD_AXES[alternate])
        projected = other - normal * (normal * other)
    return projected.normal(), alternate


def _topology_up(normal, reference, vectors):
    """Find the closest edge line, then smooth only its near-parallel family."""
    lines = []
    right = reference ^ normal
    for vector in vectors:
        tangent = vector - normal * (normal * vector)
        if tangent.length() <= 1e-8 * vector.length():
            continue
        tangent = tangent.normal()
        dot = tangent * reference
        if dot < -1e-8 or (abs(dot) <= 1e-8 and tangent * right < 0):
            tangent = -tangent
        lines.append(tangent)
    if not lines:
        return None
    # Break equal-angle ties in the local frame, independent of edge IDs or winding.
    best = max(lines, key=lambda v: (round(v * reference, 7), v * right))
    total = best * 0.0
    for line in lines:
        alignment = line * best
        if abs(alignment) >= _PARALLEL:
            total += line if alignment > 0 else -line
    return total.normal()


def _connected_ups(om, samples, vectors, edge_selection, up):
    """Transport Y along selected neighbors, with a new world reference per island."""
    links = defaultdict(list)

    def shared(sample):
        # Selected edges meet at vertices. Faces and vertices both share edge keys.
        return sample.edges[0] if edge_selection else sample.edges

    for i, sample in enumerate(samples):
        for key in shared(sample):
            links[key].append(i)

    result = [None] * len(samples)
    aligned = 0
    # Prefer a seed away from the up-axis pole. Keep the original creation order.
    for seed in sorted(range(len(samples)), key=lambda i: abs(samples[i].normal * up)):
        if result[seed] is not None:
            continue
        queue = deque([(seed, None)])
        while queue:
            i, parent = queue.popleft()
            if result[i] is not None:
                continue
            sample = samples[i]
            normal = sample.normal
            world, _ = _world_up(om, normal, up)
            reference = world
            if parent is not None:
                previous = samples[parent].normal
                if previous * normal > -1 + 1e-8:
                    reference = result[parent].rotateBy(om.MQuaternion(previous, normal))
            vertical = _topology_up(normal, reference, (vectors[k] for k in sample.edges))
            if vertical is not None:
                aligned += 1
            result[i] = world if vertical is None else vertical
            for key in shared(sample):
                queue.extend((j, i) for j in links.pop(key, ()) if result[j] is None)
    return result, aligned


def _placement(point, normal, up, reverse):
    # Maya uses row vectors. Flip around local X to preserve all four corners.
    x = (up ^ normal).normal()
    z = -normal if reverse else normal
    y = z ^ x
    # xform(matrix=...) takes translation in internal cm.
    return [*x, 0, *y, 0, *z, 0, *point, 1]


def _selection(om, mode, axis, reverse, up_axis, topology, secondary):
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

    rig = None
    groups = []
    if secondary:
        from ._follicle_secondary import Secondary
        if nodes or not components or len({p.fullPathName() for p, _ in components}) != 1:
            raise ValueError("请只选择同一个蒙皮模型的点、边或面。")
        rig = Secondary(components[0][0])

    z = om.MVector(0, 0, 1)
    up = om.MVector(*_WORLD_AXES[up_axis])
    fixed = om.MVector(*_WORLD_AXES[axis]) if axis != "normal" else None
    aligned = 0
    # Explicit nodes take precedence over components in a mixed selection.
    batches = [(path, None) for path in nodes] if nodes else components
    mesh_vectors = {}
    matrices = []
    center, direction = om.MVector(), om.MVector()
    count = 0
    for path, component in batches:
        vectors = None
        if component is None:
            matrix = path.inclusiveMatrix()
            batch = [(om.MPoint() * matrix, z * matrix, (), ())]
        else:
            if topology:
                vectors = mesh_vectors.setdefault(path.fullPathName(), {}) if mode == "all" else {}
            batch = _components(om, path, component, vectors, rig)
        samples = []
        for point, normal, keys, ids in batch:
            if rig:
                groups.append(ids)
            point = om.MVector(point)
            normal = normal.normal() if normal.length() > 1e-8 else z
            if fixed is not None:
                normal = fixed
            if mode == "all":
                center += point
                direction += normal
            elif vectors is None:
                world, _ = _world_up(om, normal, up)
                matrices.append(_placement(point, normal, world, reverse))
            else:
                samples.append(_Sample(point, normal, keys))
            count += 1
        if samples:
            edge_selection = component.apiType() == om.MFn.kMeshEdgeComponent
            ups, used = _connected_ups(om, samples, vectors, edge_selection, up)
            aligned += used
            matrices.extend(_placement(s.point, s.normal, y, reverse) for s, y in zip(samples, ups))
    if not count:
        return None

    if mode == "all":
        normal = direction.normal() if direction.length() > 1e-8 else z
        vertical, _ = _world_up(om, normal, up)
        if mesh_vectors:
            lines = (v for edges in mesh_vectors.values() for v in edges.values())
            along = _topology_up(normal, vertical, lines)
            if along is not None:
                vertical = along
                aligned = 1
        matrices.append(_placement(center / count, normal, vertical, reverse))

    orientation = dict(up_axis=up_axis, topology=topology, aligned=aligned)
    if len(matrices) == 1:
        # Compare the final patch Y with the unchecked frame, including the same flip.
        matrix = matrices[0]
        world, alternate = _world_up(om, om.MVector(matrix[8:11]), up)
        orientation["alternate"] = alternate
        if aligned:
            y = om.MVector(matrix[4:7])
            orientation["angle"] = math.degrees(y.angle(-world if reverse else world))
    if rig:
        rig.prepare(groups, mode)
    return matrices, count, bool(nodes), bool(nodes and components), orientation, rig


def _find_patch_group(cmds, name):
    """Resolve a batch by its prefix, or disambiguate with the full group name."""
    ns = cmds.namespaceInfo(currentNamespace=True, absoluteName=True).rstrip(":") + ":"
    exact = name.endswith("_grp") and cmds.objExists(ns + name)
    pattern = name if exact else name + "*_grp"
    matches = []
    for group in cmds.ls(ns + pattern, long=True, type="transform") or []:
        leaf = group.rsplit("|", 1)[-1].split(":")[-1]
        if not exact and not re.fullmatch(re.escape(name) + r"\d*_grp", leaf):
            continue
        if cmds.objExists(group + ".qzPatchName"):
            prefix = cmds.getAttr(group + ".qzPatchName")
            if prefix and (exact or prefix == name):
                matches.append((group, prefix))
            continue
        # Older batches have no tag. Require a real patch/follicle connection.
        # In older numbered batches the group index was independent of
        # the first pair index, e.g. brow01_grp can start at brow04_patch.
        prefix = (re.sub(r"\d{2,}$", "", leaf[:-4]) or leaf[:-4]) if exact else name
        for child in cmds.listRelatives(group, children=True, fullPath=True, type="transform") or []:
            short = child.rsplit("|", 1)[-1].split(":")[-1]
            if not re.fullmatch(re.escape(prefix) + r"\d*_patch", short):
                continue
            follicle = child[:-6] + "_follicle"
            if not cmds.objExists(follicle):
                continue
            meshes = cmds.listRelatives(child, shapes=True, noIntermediate=True, fullPath=True, type="mesh") or []
            shapes = cmds.listRelatives(follicle, shapes=True, fullPath=True, type="follicle") or []
            if any(cmds.isConnected(m + ".outMesh", f + ".inputMesh") for m in meshes for f in shapes):
                matches.append((group, prefix))
                break
    if not matches:
        return None, name
    if len(matches) != 1:
        example = matches[0][0].split("|")[-1].split(":")[-1]
        raise ValueError(f"找到多个面片组，请在名称栏填完整组名（如 {example}），重名组请先改名。候选组为 " +
                         "、".join(group for group, _ in matches))
    group, prefix = matches[0]
    if cmds.lockNode(group, query=True)[0] or cmds.referenceQuery(group, isNodeReferenced=True):
        raise ValueError("目标面片组已锁定或属于引用，无法追加。")
    return group, prefix


def _plan_names(cmds, name, mode, count, *, existing=None, secondary=False):
    # Creation uses Maya's current namespace even when lookups are root-relative.
    namespace = cmds.namespaceInfo(currentNamespace=True, absoluteName=True).rstrip(":") + ":"

    def taken(leaf):
        return cmds.objExists(namespace + leaf)

    def stem(index):
        return f"{name}{index:02d}" if index else name

    group = existing
    if not group and (mode == "each" or secondary):
        # A batch has one group, independent of the running pair numbers.
        serial = 0
        suffixes = ["_grp"]
        if secondary:
            suffixes.extend(("_patch_grp", "_follicle_grp", "_base_jnt", "_skinCluster"))
        while any(taken(stem(serial) + s) for s in suffixes):
            serial += 1
        group = stem(serial) + "_grp"

    pairs = []
    index = 0 if mode == "all" and not existing and not secondary else 1
    while len(pairs) < count:
        base = stem(index)
        index += 1
        if mode == "all" and not existing and not secondary:
            group = base + "_grp"
            if taken(group):
                continue
        patch, follicle = base + "_patch", base + "_follicle"
        shape = follicle + "Shape"
        # polyPlane creates <patch>Shape. Skip a serial if any part is occupied.
        leaves = [patch, patch + "Shape", follicle, shape]
        if secondary:
            leaves.extend(base + s for s in ("_ctrl_grp", "_ctrl", "_ctrlShape", "_jnt", "_patch_skinCluster"))
        if not any(map(taken, leaves)):
            pairs.append((patch, follicle, shape))
    return group, pairs


def _create(cmds, plane, group, local_matrix, names, follicle_group=None):
    _, follicle_name, shape_name = names
    plane = cmds.parent(plane, group, relative=True)[0]
    plane = cmds.ls(plane, long=True)[0]
    cmds.xform(plane, objectSpace=True, matrix=local_matrix)
    mesh = cmds.listRelatives(plane, shapes=True, noIntermediate=True, fullPath=True)[0]

    follicle = cmds.createNode("transform", name=follicle_name, parent=follicle_group or group, skipSelect=True)
    follicle = cmds.ls(follicle, long=True)[0]
    shape = cmds.createNode("follicle", name=shape_name, parent=follicle, skipSelect=True)
    # Only hide the shape. The transform can also carry visible secondary controls.
    cmds.setAttr(shape + ".visibility", False)
    cmds.setAttr(shape + ".isHistoricallyInteresting", 0)
    # The outputs are already in world space, including any motion of the group.
    cmds.setAttr(follicle + ".inheritsTransform", False)
    cmds.setAttr(shape + ".parameterU", 0.5)
    cmds.setAttr(shape + ".parameterV", 0.5)
    cmds.connectAttr(mesh + ".outMesh", shape + ".inputMesh")
    cmds.connectAttr(mesh + ".worldMatrix[0]", shape + ".inputWorldMatrix")
    cmds.connectAttr(shape + ".outTranslate", follicle + ".translate")
    cmds.connectAttr(shape + ".outRotate", follicle + ".rotate")
    return plane, follicle


@register_action("follicle_patch_up_axis")
def follicle_patch_up_axis():
    from maya import cmds

    return {"up_axis": cmds.upAxis(query=True, axis=True).upper()}


@register_action("follicle_patch")
def create_follicle_patch(mode="all", axis="normal", reverse=False, size=1.0,
                          up_axis="Y", topology=True, name="", operation="create"):
    from maya import cmds
    from maya.api import OpenMaya as om

    if (operation not in ("create", "secondary")
            or mode not in ("all", "each") or axis not in ("normal", *_WORLD_AXES)
            or up_axis not in tuple(_WORLD_AXES) or type(reverse) is not bool or type(topology) is not bool):
        return {"count": 0, "warning": "请检查创建方式、朝向、向上轴、反向和拓扑参考选项。"}
    if type(size) not in (int, float) or not math.isfinite(size) or size <= 0:
        return {"count": 0, "warning": "面片大小必须是大于 0 的有效数值。"}
    if not isinstance(name, str):
        return {"count": 0, "warning": "名称必须是文本，也可以留空。"}
    name = name.strip() or "sec"
    if om.MNamespace.validateName(name) != name:
        return {"count": 0, "warning": "名称请使用英文字母、数字或下划线，不能以数字开头。"}

    # Finish reading the entire selection before polyPlane changes it.
    try:
        selection = _selection(om, mode, axis, reverse, up_axis, topology, operation == "secondary")
    except ValueError as exc:
        return {"count": 0, "warning": str(exc)}
    if not selection:
        return {"count": 0, "warning": "请先选择网格的点、边、面，或关节、变换节点。"}
    if not cmds.undoInfo(query=True, state=True):
        return {"count": 0, "warning": "请先开启 Maya 撤销，再创建毛囊面片。"}

    matrices, count, nodes, mixed, orientation, rig = selection
    existing = rig.root if rig else None
    if not rig:
        try:
            existing, name = _find_patch_group(cmds, name)
        except ValueError as exc:
            return {"count": 0, "warning": str(exc)}
        if not isinstance(name, str) or om.MNamespace.validateName(name) != name:
            return {"count": 0, "warning": "目标面片组记录的名称无效，请检查组属性。"}

    group_name, pair_names = _plan_names(cmds, name, mode, len(matrices),
                                        existing=existing, secondary=bool(rig))
    tag = "QzFolliclePatch_" + uuid.uuid4().hex
    written = False
    cmds.undoInfo(openChunk=True, chunkName=tag)
    try:
        try:
            group = existing
            if not group:
                group = cmds.createNode("transform", name=group_name, skipSelect=True)
                written = True
                if rig:
                    rig.initialize(group)
                else:
                    cmds.addAttr(group, longName="qzPatchName", dataType="string", hidden=True)
                    cmds.setAttr(group + ".qzPatchName", name, type="string")
            # Maya can replay a world-space xform incorrectly on redo under an
            # already transformed group. Record the actual local matrix instead.
            parent = rig.patches if rig else group
            inverse = om.MMatrix(cmds.getAttr(parent + ".worldInverseMatrix[0]"))
            pairs = []
            for matrix, names in zip(matrices, pair_names):
                plane = cmds.polyPlane(name=names[0], width=size, height=size, subdivisionsX=1,
                                       subdivisionsY=1, axis=(0, 0, 1), createUVs=2,
                                       constructionHistory=False)[0]
                written = True
                local_matrix = list(om.MMatrix(matrix) * inverse)
                pairs.append(_create(cmds, plane, parent, local_matrix, names,
                                     rig.follicles if rig else None))
            targets = rig.attach(pairs, matrices, size) if rig else [f for _, f in pairs]
            cmds.select(targets, replace=True)
        finally:
            cmds.undoInfo(closeChunk=True)
    except Exception:
        undo_name = cmds.undoInfo(query=True, undoName=True)
        if undo_name == tag or (not undo_name and written):
            cmds.undo()
        raise
    result = dict(group=group, count=len(pairs), source_count=count, orientation=orientation,
                  source_type="node" if nodes else "component", mixed=mixed)
    result["appended"] = bool(existing)
    if rig:
        result.update(secondary_skin=rig.layer, controllers=targets)
    if len(pairs) == 1:
        result["patch"], result["follicle"] = pairs[0]
    return result
