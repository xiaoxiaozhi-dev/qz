"""Maya-only, independent skinned patches driving a shared post-skin layer."""
import math

from maya import cmds
from maya.api import OpenMaya as om, OpenMayaAnim as oma


def _skin_fn(node):
    return oma.MFnSkinCluster(om.MSelectionList().add(node).getDependNode(0))


def _dag(node):
    return om.MSelectionList().add(node).getDagPath(0)


def _history(shape):
    return [n for n in cmds.listHistory(shape, pruneDagObjects=True) or []
            if cmds.nodeType(n) == "skinCluster"]


def _link(root, key, node):
    cmds.addAttr(root, longName=key, attributeType="message", hidden=True)
    cmds.connectAttr(node + ".message", root + "." + key)


def _linked(root, key):
    plug = root + "." + key
    src = cmds.connectionInfo(plug, sourceFromDestination=True) if cmds.objExists(plug) else ""
    if not src:
        raise ValueError(f"次级组 {root} 缺少 {key} 连接，已停止追加。")
    return src.rsplit(".", 1)[0]


def _samples(skin, path, groups):
    """Read once per distinct source vertex, excluding all secondary influences."""
    fn = _skin_fn(skin)
    paths = fn.influenceObjects()
    influences = [p.fullPathName() for p in paths]
    if not influences or fn.getPathAtIndex(0).fullPathName() != path.fullPathName():
        raise ValueError("无法对应主蒙皮和所选模型的顶点。")
    method = cmds.getAttr(skin + ".skinningMethod")
    post_normalize = cmds.getAttr(skin + ".normalizeWeights") == 2
    ids = sorted({i for group in groups for i in group})
    rows = {}
    for start in range(0, len(ids), 1024):
        block = ids[start:start + 1024]
        components = om.MFnSingleIndexedComponent()
        obj = components.create(om.MFn.kMeshVertComponent)
        components.addElements(block)
        weights, width = fn.getWeights(path, obj)
        blends = fn.getBlendWeights(path, obj) if method == 2 else None
        if width != len(paths) or len(weights) != len(block) * width:
            raise ValueError("主蒙皮权重数量与所选顶点不匹配。")
        for j, index in enumerate(block):
            row = {influences[k]: weights[j*width+k] for k in range(width) if weights[j*width+k]}
            total = sum(row.values())
            if (not math.isfinite(total) or total <= 0 or min(row.values()) < 0
                    or (not post_normalize and abs(total - 1) > 1e-5)):
                raise ValueError(f"主蒙皮顶点 {index} 权重无效或未归一化，未修改模型。")
            dq = blends[j] if method == 2 else 0.
            if not 0 <= dq <= 1:
                raise ValueError(f"主蒙皮顶点 {index} 的 DQ 混合权重无效。")
            rows[index] = ({key: w/total for key, w in row.items()}, dq)
    result = []
    for group in groups:
        average, dq = {}, 0.
        for i in group:
            row, blend = rows[i]
            for joint, weight in row.items():
                average[joint] = average.get(joint, 0.) + weight / len(group)
            dq += blend / len(group)
        result.append((average, dq))
    used = {joint for row, _ in result for joint in row}
    inverse = {p.fullPathName(): cmds.getAttr(f"{skin}.bindPreMatrix[{fn.indexForInfluenceObject(p)}]")
               for p in paths if p.fullPathName() in used}
    return method, result, inverse


def _bind_patch(plane, name, method, sample, inverse):
    weights, dq = sample
    # Maya's bind command can unlock liw on existing influences shared with the source.
    locked = [j + ".liw" for j in weights if cmds.objExists(j + ".liw") and cmds.getAttr(j + ".liw")]
    try:
        skin = cmds.skinCluster(list(weights), plane, name=name + "_patch_skinCluster",
                                toSelectedBones=True, skinMethod=method, normalizeWeights=1,
                                maximumInfluences=len(weights), obeyMaxInfluences=False)[0]
    finally:
        for plug in locked:
            if not cmds.getAttr(plug):
                cmds.setAttr(plug, True)
    # Maya may reorder influences. Use their actual DAG paths and logical indices.
    fn = _skin_fn(skin)
    paths = fn.influenceObjects()
    values = {}
    for path in paths:
        i = fn.indexForInfluenceObject(path)
        values[i] = weights[path.fullPathName()]
        cmds.setAttr(f"{skin}.bindPreMatrix[{i}]", *inverse[path.fullPathName()], type="matrix")
    if len(values) != len(weights):
        raise RuntimeError("面片绑定的影响骨骼数量不匹配。")
    ordered = [values.get(i, 0.) for i in range(max(values) + 1)]
    for i in range(4):
        cmds.setAttr(f"{skin}.weightList[{i}].weights[0:{len(ordered)-1}]", *ordered)
    if method == 2:
        cmds.setAttr(skin + ".blendWeights[0:3]", *([dq] * 4))


def _driver(follicle, name, matrix, size):
    ref = cmds.createNode("transform", name=name + "_ctrl_grp", parent=follicle, skipSelect=True)
    # A world-space xform under a live follicle replays against a different
    # parent during Maya redo. Store only the local tangent correction.
    local = om.MMatrix(matrix) * _dag(follicle).inclusiveMatrixInverse()
    rotation = om.MTransformationMatrix(local).rotation()
    cmds.setAttr(ref + ".rotate", *(om.MAngle(r).asUnits(om.MAngle.uiUnit()) for r in rotation))
    ctrl = cmds.circle(name=name + "_ctrl", normal=(0, 0, 1), radius=size * .5,
                       constructionHistory=False)[0]
    ctrl = cmds.parent(ctrl, ref, relative=True)[0]
    shape = cmds.listRelatives(ctrl, shapes=True, fullPath=True)[0]
    cmds.setAttr(shape + ".isHistoricallyInteresting", 0)
    joint = cmds.createNode("joint", name=name + "_jnt", parent=ctrl, skipSelect=True)
    cmds.setAttr(joint + ".radius", 1.0)
    return ctrl, joint, ref


def _cancel_follow(fn, joint, ref):
    # The joint and its reference coincide at zero. Only the animator's local
    # changes remain after multiplying by the moving reference's inverse.
    index = fn.indexForInfluenceObject(_dag(joint))
    plug = f"{fn.name()}.bindPreMatrix[{index}]"
    cmds.connectAttr(ref + ".worldInverseMatrix[0]", plug)


class Secondary:
    def __init__(self, path):
        if int(cmds.about(apiVersion=True)) < 20240000:
            raise ValueError("后置双蒙皮需要 Maya 2024 或更高版本。")
        self.path = path
        self.shape = path.fullPathName()
        if path.isInstanced() or cmds.referenceQuery(self.shape, isNodeReferenced=True):
            raise ValueError("请在非实例、非引用的本地蒙皮模型上制作次级。")
        history = _history(self.shape)
        roots = [plug.rsplit(".", 1)[0] for plug in
                 cmds.listConnections(self.shape + ".message", source=False, destination=True,
                                      plugs=True) or [] if plug.endswith(".qzSecMesh")]
        self.root = None
        if roots:
            if len(roots) != 1:
                raise ValueError("模型关联了多个次级组，无法确定追加位置。")
            self.root = roots[0]
            self.patches = _linked(self.root, "qzSecPatches")
            self.follicles = _linked(self.root, "qzSecFollicles")
            base = _linked(self.root, "qzSecBase")
            self.layer = _linked(self.root, "qzSecLayer")
            self.primary = _linked(self.root, "qzSecPrimary")
            if history != [self.layer, self.primary]:
                raise ValueError("模型的主蒙皮或次级蒙皮顺序已改变，未追加。")
            fn = _skin_fn(self.layer)
            influences = {p.fullPathName(): fn.indexForInfluenceObject(p) for p in fn.influenceObjects()}
            index = influences.get(_dag(base).fullPathName())
            if index is None or not cmds.isConnected(base + ".worldInverseMatrix[0]",
                                                      f"{self.layer}.bindPreMatrix[{index}]"):
                raise ValueError("次级基础骨骼或绑定矩阵连接已改变，未追加。")
        elif len(history) != 1:
            raise ValueError("首次制作次级请选择只有一层主蒙皮的模型。")
        else:
            self.primary = history[0]
        # Sampling the posed shape here would bake existing controls and the
        # current joint pose into the next batch. Read the primary skin's input.
        skin = _skin_fn(self.primary)
        data = skin.findPlug("input", False).elementByLogicalIndex(0).child(0).asMObject()
        self.mesh = om.MFnMesh(data)
        self.space = om.MMatrix(cmds.getAttr(self.primary + ".geomMatrix"))
        visible = om.MFnMesh(path)
        if (self.mesh.numVertices, self.mesh.numEdges, self.mesh.numPolygons) != (
                visible.numVertices, visible.numEdges, visible.numPolygons):
            raise ValueError("蒙皮前后的拓扑不一致，无法对应所选组件。")

    def prepare(self, groups, mode):
        if mode == "all":
            groups = [sorted({i for group in groups for i in group})]
        self.method, self.samples, self.inverse = _samples(self.primary, self.path, groups)

    def initialize(self, root):
        self.root = root
        name = root.rsplit(":", 1)[-1][:-4]
        # The main skeleton already moves and scales the skinned patches.
        # Keep them independent of both the rig hierarchy and the root's scale.
        cmds.setAttr(root + ".inheritsTransform", False)
        self.patches = cmds.createNode("transform", parent=root, name=name + "_patch_grp", skipSelect=True)
        cmds.setAttr(self.patches + ".inheritsTransform", False)
        self.follicles = cmds.createNode("transform", parent=root, name=name + "_follicle_grp", skipSelect=True)
        base = cmds.createNode("joint", parent=root, name=name + "_base_jnt", skipSelect=True)
        cmds.setAttr(self.patches + ".visibility", False)
        cmds.setAttr(base + ".drawStyle", 2)
        # Bind only the neutral influence initially. Adding controls at weight 0
        # then has identical semantics for the first and all subsequent batches.
        self.layer = cmds.skinCluster(base, self.shape, multi=True, name=name + "_skinCluster",
                                      toSelectedBones=True, skinMethod=0, normalizeWeights=1)[0]
        if _history(self.shape) != [self.layer, self.primary]:
            raise RuntimeError("未能将次级蒙皮置于主蒙皮之后。")
        _cancel_follow(_skin_fn(self.layer), base, base)
        for key, node in (("qzSecMesh", self.shape), ("qzSecPatches", self.patches),
                          ("qzSecFollicles", self.follicles), ("qzSecBase", base),
                          ("qzSecLayer", self.layer), ("qzSecPrimary", self.primary)):
            _link(root, key, node)

    def attach(self, pairs, matrices, size):
        drivers = []
        for (plane, follicle), matrix, sample in zip(pairs, matrices, self.samples):
            name = plane.rsplit("|", 1)[-1].split(":")[-1][:-6]
            drivers.append(_driver(follicle, name, matrix, size))
            _bind_patch(plane, name, self.method, sample, self.inverse)
        cmds.skinCluster(self.layer, edit=True, addInfluence=[j for _, j, _ in drivers], weight=0.)
        fn = _skin_fn(self.layer)
        for _, joint, ref in drivers:
            # Scale the zero group so the control's own channels stay editable.
            cmds.connectAttr(self.root + ".scale", ref + ".scale")
            _cancel_follow(fn, joint, ref)
        return [ctrl for ctrl, _, _ in drivers]
