"""Maya-side rules for the Qz rig checklist. Imported on demand by the bridge."""
import math
import re
import time
from collections import defaultdict
from dataclasses import dataclass, field
from functools import wraps

from maya import cmds

from ._rig_checklist_settings import Settings

TRANSFORM_TOLERANCE = 1e-5
ROOT_PATTERN = re.compile(r"(^|[_-])root(?:jnt|joint|bone)?\d*($|[_-])", re.IGNORECASE)
DEFAULT_MATERIALS = {"standardSurface1", "particleCloud1", "lambert1"}
TR = ("tx", "ty", "tz", "rx", "ry", "rz")
SCALE = ("sx", "sy", "sz")
ANIM_TYPES = ("animCurveTA", "animCurveTL", "animCurveTT", "animCurveTU")
IDENTITY = tuple(1.0 if i % 5 == 0 else 0.0 for i in range(16))


@dataclass
class Issue:
    node: str
    detail: str = ""
    targets: tuple = None       # None 定位节点本身，空元组表示没有可选对象
    attrs: tuple = ()           # 仅供修复使用，不解析显示文本

    def selection(self):
        return (self.node,) if self.targets is None else self.targets

    def __str__(self):
        return self.node + ("  ·  " + self.detail if self.detail else "")


@dataclass
class Result:
    issues: list = field(default_factory=list)
    errors: list = field(default_factory=list)
    skipped: str = ""
    seconds: float = 0.0

    @property
    def status(self):
        if self.errors:
            return "失败"
        if self.issues:
            return "异常"
        return "跳过" if self.skipped else "通过"


def _once(method):
    """只在本轮检测中共享查询。下一轮、修复和复检各自新建 Scene。"""
    @wraps(method)
    def cached(self, *args):
        key = (method, args)
        if key not in self.cache:
            self.cache[key] = method(self, *args)
        return self.cache[key]
    return cached


def _leaf(path):
    return path.rsplit("|", 1)[-1].rsplit(":", 1)[-1]


def _close(values, defaults):
    return len(values) == len(defaults) and all(
        math.isclose(x, y, rel_tol=0.0, abs_tol=TRANSFORM_TOLERANCE)
        for x, y in zip(values, defaults))


def _error(node, exc):
    return "{} · {}: {}".format(node, type(exc).__name__, exc)


class Scene:
    def __init__(self, keys, settings):
        self.keys = set(keys)
        self.settings = settings
        self.cache = {}

    @_once
    def shapes(self):
        return sorted(set(cmds.ls(dag=True, type="mesh", long=True,
                                  noIntermediate=True, allPaths=True) or []))

    @_once
    def models(self):
        return sorted({path.rsplit("|", 1)[0] for path in self.shapes()})

    @_once
    def registered_types(self):
        return set(cmds.allNodeTypes() or [])

    @_once
    def controls(self):
        controls = set()
        for kind in ("nurbsCurve", "lsController"):
            if kind not in self.registered_types():
                continue
            for shape in cmds.ls(type=kind, long=True, noIntermediate=True) or []:
                parent = shape.rpartition("|")[0]
                if _leaf(parent).casefold().endswith(self.settings.control_suffixes):
                    controls.add(parent)
        return sorted(controls)

    @_once
    def skins(self):
        return sorted(cmds.ls(type="skinCluster") or [])

    @_once
    def influences(self, skin):
        return cmds.skinCluster(skin, query=True, influence=True) or []

    @_once
    def roots(self):
        roots, missing, kinds = set(), set(), {}
        names = self.settings.root_names
        for skin in self.skins():
            influences = self.influences(skin)
            joints = cmds.ls(influences, type="joint", long=True) if influences else []
            if not joints:
                missing.add(skin + " 未连接 joint")
                continue
            for joint in joints:
                # 跳过骨架上方的 transform 组，只认最上层 joint。
                path = ""
                for part in joint.strip("|").split("|"):
                    path += "|" + part
                    if path not in kinds:
                        kinds[path] = cmds.nodeType(path)
                    if kinds[path] == "joint":
                        name = _leaf(path).casefold()
                        # Preserve historical Root_jnt / Root01 matching for the built-in name.
                        if name in names or ("root" in names and ROOT_PATTERN.search(name)):
                            roots.add(path)
                        else:
                            missing.add(path + " 的名称不符合根骨骼设置（" + "、".join(names) + "）")
                        break
        return sorted(roots), sorted(missing)

    @_once
    def weight_results(self):
        return _scan_weights(self.shapes(), "material" in self.keys, self.settings)


def _vertex_ranges(shape, indices):
    """把按序的顶点编号压缩为 Maya 可选的区间，避免大量字符串。"""
    start = last = None
    for index in indices:
        if last is not None and index != last + 1:
            yield _component(shape, start, last)
            start = None
        if start is None:
            start = index
        last = index
    if start is not None:
        yield _component(shape, start, last)


def _component(shape, first, last):
    key = str(first) if first == last else "{}:{}".format(first, last)
    return "{}.vtx[{}]".format(shape, key)


def _vertex_materials(mesh, path):
    """通过着色组的面分配建立顶点到材质的映射。边界顶点可以属于多个材质。"""
    from maya.api import OpenMaya as om
    groups, assignments = mesh.getConnectedShaders(path.instanceNumber())
    materials = []
    for group in groups:
        engine = om.MFnDependencyNode(group).name()
        shaders = cmds.listConnections(engine + ".surfaceShader",
                                       source=True, destination=False) or []
        materials.append(set(shaders) - DEFAULT_MATERIALS)
    by_vertex = [None] * mesh.numVertices
    counts, vertices = mesh.getVertices()
    offset = 0
    for face, size in enumerate(counts):
        index = assignments[face]
        if index >= 0 and materials[index]:
            for corner in range(offset, offset + size):
                vertex = vertices[corner]
                current = by_vertex[vertex]
                if current is None:
                    by_vertex[vertex] = materials[index]
                elif current is not materials[index]:
                    by_vertex[vertex] = current | materials[index]
        offset += size
    return by_vertex


def _batches(path, skin, vertex_count):
    from maya.api import OpenMaya as om
    from maya.api import OpenMayaAnim as oma
    selection = om.MSelectionList()
    selection.add(skin)
    fn = oma.MFnSkinCluster(selection.getDependNode(0))
    names = tuple(p.fullPathName() for p in fn.influenceObjects())
    if not names:
        raise ValueError("蒙皮没有影响对象")
    # 将稠密权重缓冲区控制在约 4 MiB，避免整只角色一次性展开。
    step = min(8192, max(1, 524288 // len(names)))
    for start in range(0, vertex_count, step):
        end = min(vertex_count, start + step)
        component_fn = om.MFnSingleIndexedComponent()
        component = component_fn.create(om.MFn.kMeshVertComponent)
        component_fn.addElements(list(range(start, end)))
        weights, count = fn.getWeights(path, component)
        if count != len(names) or len(weights) != (end - start) * count:
            raise ValueError("蒙皮的顶点或影响对象数量不一致")
        yield start, names, weights


def _consume_weights(batches, materials, totals, settings):
    bad, maximum = [], 0
    for start, names, weights in batches:
        width = len(names)
        for offset in range(0, len(weights), width):
            vertex = start + offset // width
            shaders = materials[vertex] if materials is not None else None
            count = 0
            for column in range(width):
                if weights[offset + column] > 0:
                    count += 1
                    if shaders:
                        for shader in shaders:
                            totals[shader].add(names[column])
            if count > settings.max_weights:
                bad.append(vertex)
                maximum = max(maximum, count)
    return bad, maximum


def _scan_weights(shapes, include_material, settings):
    from maya.api import OpenMaya as om
    per_vertex, per_material = Result(), Result()
    totals = defaultdict(set)
    for shape in shapes:
        try:
            chain = cmds.deformableShape(shape, chain=True) or []
            skins = cmds.ls(chain, type="skinCluster") if chain else []
            if not skins:
                continue
            selection = om.MSelectionList()
            selection.add(shape)
            path = selection.getDagPath(0)
            mesh = om.MFnMesh(path)
            materials = None
            if include_material:
                try:
                    materials = _vertex_materials(mesh, path)
                except Exception as exc:
                    per_material.errors.append(_error(shape, exc))
            for skin in dict.fromkeys(skins):
                bad, maximum = _consume_weights(
                    _batches(path, skin, mesh.numVertices), materials, totals, settings)
                if bad:
                    detail = "{} · {} 个顶点，最多 {} 项影响".format(skin, len(bad), maximum)
                    per_vertex.issues.append(Issue(shape, detail, tuple(_vertex_ranges(shape, bad))))
        except Exception as exc:
            message = _error(shape, exc)
            per_vertex.errors.append(message)
            per_material.errors.append(message)
    for shader, influences in sorted(totals.items()):
        if len(influences) > settings.max_material_bones:
            per_material.issues.append(Issue(shader, "{} 个影响对象".format(len(influences))))
    return per_vertex, per_material


def _duplicates(scene):
    groups = defaultdict(list)
    for path in cmds.ls(dag=True, long=True) or []:
        groups[path.rsplit("|", 1)[-1]].append(path)
    issues = []
    for name, paths in sorted(groups.items()):
        if len(paths) > 1:
            paths = sorted(p for p in paths if cmds.nodeType(p) != "locator")
            if len(paths) > 1:
                issues.append(Issue(name, "{} 个同名节点".format(len(paths)), tuple(paths)))
    return issues


def _models(scene):
    issues = []
    for model in scene.models():
        bad = []
        for flag, target, label in (("translation", 0, "位移"), ("rotation", 0, "旋转"),
                                    ("scale", 1, "缩放")):
            values = cmds.xform(model, query=True, worldSpace=True, **{flag: True})
            if not _close(values, [target] * 3):
                bad.append(label)
        if bad:
            issues.append(Issue(model, "世界空间 " + "、".join(bad)))
    return issues


def _history(scene):
    issues = []
    for shape in scene.shapes():
        nodes = cmds.bakePartialHistory(shape, query=True, prePostDeformers=True) or []
        # A clean skin still reports its intermediate input mesh on Maya 2024.
        nodes = [n for n in nodes if cmds.nodeType(n) != "mesh"]
        if nodes:
            issues.append(Issue(shape, "可烘焙的历史 " + ", ".join(nodes)))
    return issues


def _controls(scene, attrs, target):
    issues = []
    for control in scene.controls():
        bad = []
        for attr in attrs:
            plug = control + "." + attr
            if not cmds.getAttr(plug, lock=True) and not _close([cmds.getAttr(plug)], [target]):
                bad.append(attr)
        if bad:
            issues.append(Issue(control, ", ".join(bad), attrs=tuple(bad)))
    return issues


def _skeleton(scene, scale):
    roots, missing = scene.roots()
    if not roots and not missing:
        return Result(skipped="场景没有 skinCluster")
    result = Result(errors=missing)
    visited = set()
    for root in roots:
        if scale:
            children = cmds.listRelatives(root, allDescendents=True, fullPath=True,
                                          type="joint") or []
            for joint in [root] + sorted(children):
                if joint not in visited and cmds.getAttr(joint + ".segmentScaleCompensate"):
                    result.issues.append(Issue(joint, attrs=("segmentScaleCompensate",)))
                visited.add(joint)
        else:
            matrix = cmds.xform(root, query=True, matrix=True, worldSpace=True)
            if not _close(matrix, IDENTITY):
                result.issues.append(Issue(root, "世界矩阵非单位矩阵"))
    return result


def _zero_weights(skin, candidates):
    """Maya's weightedInfluence omits small nonzero weights. Verify each candidate."""
    from maya.api import OpenMaya as om, OpenMayaAnim as oma

    fn = oma.MFnSkinCluster(om.MSelectionList().add(skin).getDependNode(0))
    path = fn.getPathAtIndex(fn.indexForOutputConnection(0))
    # getWeights takes a physical column, even if removing a joint left a hole
    # in the logical matrix indices. A null component reads the whole geometry.
    for index, joint in enumerate(fn.influenceObjects()):
        name = joint.partialPathName()
        if name in candidates:
            weights = fn.getWeights(path, om.MObject.kNullObj, index)
            if len(weights) and not any(weights):
                yield name


def _unused_influences(scene):
    result = []
    for skin in scene.skins():
        weighted = cmds.skinCluster(skin, query=True, weightedInfluence=True) or []
        candidates = set(scene.influences(skin)) - set(weighted)
        if not candidates:
            continue
        unused = sorted(_zero_weights(skin, candidates))
        if unused:
            result.append(Issue(skin, "{} 个零权重影响项 · {}".format(
                len(unused), ", ".join(unused)), tuple(unused), tuple(unused)))
    return result


def _ngskin(scene):
    kind = "ngst2SkinLayerData"
    if kind not in scene.registered_types():
        return Result(skipped="未注册 ngSkinTools 2 节点类型")
    return _nodes(kind)


def _nodes(kind, exclude=()):
    return [Issue(n) for n in sorted(cmds.ls(type=kind, long=True) or []) if n not in exclude]


def _anim_layers(scene):
    layers = cmds.ls(type="animLayer") or []
    root = cmds.animLayer(query=True, root=True) if layers else None
    layers = sorted(n for n in layers if n != root)
    # 先处理子层，避免删除父层后再次操作已经失效的子层。
    def depth(layer):
        parents = set()
        while layer and layer != root:
            if layer in parents:
                raise ValueError("动画层级出现循环")
            parents.add(layer)
            layer = cmds.animLayer(layer, query=True, parent=True)
        return len(parents)
    return [Issue(n) for n in sorted(layers, key=depth, reverse=True)]


def _references(scene):
    roots = {cmds.referenceQuery(r, referenceNode=True, topReference=True)
             for r in cmds.ls(references=True) or []}
    return [Issue(r, cmds.referenceQuery(r, filename=True)) for r in sorted(roots)]


def _namespaces(scene):
    names = cmds.namespaceInfo(":", listOnlyNamespaces=True, recurse=True,
                               absoluteName=True) or []
    custom = (name for name in names if name.strip(":").split(":")[0] not in {"UI", "shared", ""})
    return [Issue(n, targets=()) for n in sorted(custom, key=lambda n: (-n.count(":"), n))]


def _normals(scene):
    # polyOptions may return None even when the shape displays normals.
    return [Issue(shape, attrs=("displayNormal",)) for shape in scene.shapes()
            if cmds.getAttr(shape + ".displayNormal")]


def _orphan_nodes(destinations):
    """只剥离没有使用者的节点，保留连接到网络外部和循环依赖的节点。"""
    outgoing = {node: set(links) for node, links in destinations.items()}
    upstream = defaultdict(set)
    for node, links in outgoing.items():
        for link in links:
            upstream[link].add(node)
    todo = [node for node in outgoing if not outgoing[node]]
    unused = set()
    while todo:
        target = todo.pop()
        if target in unused:
            continue
        unused.add(target)
        for source in upstream[target]:
            outgoing[source].discard(target)
            if not outgoing[source]:
                todo.append(source)
    return sorted(unused)


def _protected(node):
    return (cmds.referenceQuery(node, isNodeReferenced=True)
            or any(cmds.lockNode(node, query=True, lock=True) or []))


def _unused_render(scene):
    # 只考虑渲染列表内的节点。不把通用 Rig 工具节点视为可删对象。
    defaults = set(cmds.ls(defaultNodes=True) or [])
    groups = set(cmds.ls(type="shadingEngine") or [])
    candidates = groups | set(cmds.ls(materials=True) or []) | set(cmds.ls(textures=True) or [])
    utility_list = "defaultRenderUtilityList1"
    if cmds.objExists(utility_list):
        candidates.update(cmds.listConnections(utility_list + ".utilities",
                                               source=True, destination=False) or [])
    registry = {"defaultShaderList1", "defaultTextureList1", utility_list,
                "defaultRenderingList1", "renderPartition", "lightLinker1"}
    destinations = {}
    for node in sorted(candidates - defaults - DEFAULT_MATERIALS):
        if _protected(node) or cmds.objectType(node, isAType="dagNode"):
            continue
        if node in groups and (cmds.sets(node, query=True)
                               or cmds.listConnections(node, type="renderLayer")
                               or cmds.listConnections(node, type="materialTemplate")):
            continue
        links = cmds.listConnections(node, source=False, destination=True,
                                     plugs=True, connections=True) or []
        outputs = set()
        for src, dst in zip(links[::2], links[1::2]):
            target = dst.split(".", 1)[0]
            if target in registry and (src.endswith(".message") or node in groups):
                continue
            if src.endswith(".message") and cmds.nodeType(target) == "materialInfo":
                continue
            outputs.add(target)
        destinations[node] = outputs
    return [Issue(n, cmds.nodeType(n)) for n in _orphan_nodes(destinations)]


# 修复与检测分离。修复始终以新获取的异常项为输入。
def _reset(issue, target):
    blocked = []
    for attr in issue.attrs:
        plug = issue.node + "." + attr
        if (cmds.connectionInfo(plug, isDestination=True)
                or not cmds.getAttr(plug, settable=True)):
            blocked.append(attr)
        else:
            cmds.setAttr(plug, target)
    if blocked:
        raise RuntimeError("已跳过锁定或被驱动的通道 " + ", ".join(blocked))


def _merge_namespace(issue):
    if cmds.namespaceInfo(issue.node, listOnlyNamespaces=True):
        raise RuntimeError("仍有子命名空间，保留父级以免影响未选对象")
    members = cmds.namespaceInfo(issue.node, listOnlyDependencyNodes=True,
                                 fullName=True, dagPath=True, recurse=True) or []
    if any(_protected(n) for n in members):
        raise RuntimeError("存在引用或锁定节点，不合并该命名空间")
    cmds.namespace(removeNamespace=issue.node, mergeNamespaceWithRoot=True)


def _delete(issue):
    cmds.delete(issue.node)


def _delete_anim_layer(issue):
    if cmds.animLayer(issue.node, query=True, children=True):
        raise RuntimeError("仍有子动画层，保留父层以免影响未选对象")
    cmds.delete(issue.node)


def _remove_influences(issue):
    if issue.attrs:
        influences = cmds.skinCluster(issue.node, query=True, influence=True) or []
        if not set(influences).difference(issue.attrs):
            raise RuntimeError("整个蒙皮没有有效影响，已保留全部影响对象，请检查权重")
        cmds.skinCluster(issue.node, edit=True, removeInfluence=list(issue.attrs))


@dataclass(frozen=True)
class Rule:
    key: str
    check: object
    fix: object = None
    warning: str = ""


RULES = (
    Rule("duplicate", _duplicates),
    Rule("model", _models),
    Rule("history", _history,
         lambda i: cmds.bakePartialHistory(i.node, prePostDeformers=True),
         "烘焙前后历史可能改变蒙皮效果或使缓存失效。"),
    Rule("weights", lambda s: s.weight_results()[0]),
    Rule("material", lambda s: s.weight_results()[1]),
    Rule("unused", _unused_render, _delete,
         "只删除本次列出的候选节点。没有输出连接的备用材质也可能在内。"),
    Rule("ngskin", _ngskin, _delete,
         "会丢失 ngSkinTools 2 的图层编辑数据。"),
    Rule("unused_influence", _unused_influences, _remove_influences,
         "从蒙皮移除列出的零权重影响项，保留骨骼节点。"),
    Rule("compensate", lambda s: _skeleton(s, True),
         lambda i: _reset(i, 0), "关闭缩放补偿可能改变子骨骼的变换。"),
    Rule("root", lambda s: _skeleton(s, False)),
    Rule("reference", _references,
         lambda i: cmds.file(removeReference=True, referenceNode=i.node),
         "将移除所列引用及其子引用，场景中的引用内容会消失。此操作可能无法撤销，请先备份。"),
    Rule("display", lambda s: _nodes("displayLayer", {"defaultLayer"}),
         _delete, "会删除显示层及其显示设置。"),
    Rule("animation", _anim_layers, _delete_anim_layer,
         "会删除所列动画层及其动画数据，保留基础层。"),
    Rule("keyframes", lambda s: _nodes(list(ANIM_TYPES)), _delete,
         "会删除列出的整条动画曲线，包括其中的有效关键帧。请先确认这些动画不需要保留。"),
    Rule("namespace", _namespaces, _merge_namespace,
         "将命名空间合并到根，重名节点可能被 Maya 重命名。"),
    Rule("control_tr", lambda s: _controls(s, TR, 0),
         lambda i: _reset(i, 0), "将可写且没有输入连接的异常通道归零。"),
    Rule("control_scale", lambda s: _controls(s, SCALE, 1),
         lambda i: _reset(i, 1), "将可写且没有输入连接的异常缩放设为 1。"),
    Rule("normals", _normals,
         lambda i: _reset(i, False), "关闭所列模型的法线显示。"),
)
BY_KEY = {rule.key: rule for rule in RULES}


def _evaluate(rule, scene):
    start = time.perf_counter()
    try:
        output = rule.check(scene)
        result = output if isinstance(output, Result) else Result(issues=list(output))
    except Exception as exc:
        result = Result(errors=[_error(scene.settings.titles()[rule.key], exc)])
    result.seconds = time.perf_counter() - start
    return result


def run_checks(keys, settings=Settings()):
    """只检测显式指定的项目。一次请求中的各项共用场景查询和权重数据。"""
    keys = list(dict.fromkeys(keys))
    scene = Scene(keys, settings)
    return {key: _evaluate(BY_KEY[key], scene) for key in keys}


def apply_fixes(rule, issues):
    """由窗口在重新检测并确认后调用。仅处理确认范围，单个失败不掩盖其余结果。"""
    errors = []
    if not issues or not rule.fix:
        return errors
    if not cmds.undoInfo(query=True, state=True):
        return ["Maya 撤销功能已关闭，未执行修复。请开启后重试。"]
    cmds.undoInfo(openChunk=True, chunkName="Qz Checklist - " + rule.key)
    try:
        for issue in issues:
            try:
                if rule.key not in ("namespace", "reference"):
                    if not cmds.objExists(issue.node):
                        raise RuntimeError("对象已不存在，请重新检测")
                    if _protected(issue.node):
                        raise RuntimeError("已跳过引用或锁定节点")
                rule.fix(issue)
            except Exception as exc:
                errors.append(_error(issue.node, exc))
    finally:
        cmds.undoInfo(closeChunk=True)
    return errors
