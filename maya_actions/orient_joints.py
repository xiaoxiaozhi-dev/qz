"""Orient selected, unbound Maya joints without detaching or freezing their children."""
import math

from maya_bridge import register_action
from .aim_match import _axis, _frame, _selection, _unit


def _chains(selected):
    # DAG paths, not click order, determine the selected chains.
    child = {}
    roots = []
    for node in sorted(selected):
        parent = node.rpartition("|")[0]
        if parent not in selected:
            roots.append(node)
        elif parent in child:
            raise ValueError(f"{parent} 下选中了多个直接子关节，请一次只选一条分支。")
        else:
            child[parent] = node
    for root in roots:
        chain = [root]
        while chain[-1] in child:
            chain.append(child[chain[-1]])
        yield chain


def _directions(om, chain, worlds, world_axis, auto_up):
    points = [om.MPoint(*list(worlds[n])[12:15]) for n in chain]
    tangents = [_unit(b - a, f"{name} 与下一个关节位置重合，无法定向。")
                for name, a, b in zip(chain, points, points[1:])]
    # A bend supplies the normal for both adjacent segments. Seed any straight
    # prefix with the first usable bend, then keep normals in one hemisphere.
    normals = {}
    if auto_up:
        for i in range(1, len(tangents)):
            normal = tangents[i] ^ tangents[i - 1]
            if normal.length() > 1e-6:
                normals[i] = normal.normal()
    last = next(iter(normals.values()), world_axis)
    for i, forward in enumerate(tangents):
        up = normals.get(i, last) if auto_up else world_axis
        if auto_up and up * last < 0:
            up = -up
        projected = up - forward * (up * forward)
        if projected.length() < 1e-7:
            # Even a two-joint chain pointing along the world up axis is valid.
            fallback = min((_axis(om, a) for a in "XYZ"), key=lambda v: abs(v * forward))
            if world_axis * forward < 0:
                fallback = -fallback
            projected = fallback - forward * (fallback * forward)
        last = projected.normal()
        yield forward, last


def _goals(om, selected, worlds, aim_axis, up_axis, world_axis, auto_up, end):
    aim, up, world = (_axis(om, name) for name in (aim_axis, up_axis, world_axis))
    if aim_axis[-1] == up_axis[-1]:
        raise ValueError("朝向轴和向上轴不能相同。")
    if end not in ("parent", "keep", "world") or type(auto_up) is not bool:
        raise ValueError("请检查末端和自动向上设置。")
    goals, roots_kept, ends = {}, 0, 0
    for chain in _chains(selected):
        for name, (forward, vertical) in zip(chain, _directions(om, chain, worlds, world, auto_up)):
            goals[name] = (aim, up, _frame(om, forward, vertical))
        terminal = chain[-1]
        ends += 1
        if end == "parent" and not terminal.rpartition("|")[0]:
            roots_kept += 1
        elif end != "keep":
            goals[terminal] = end
    return goals, dict(ends=ends, roots_kept=roots_kept)


def _tweaks(om, selected, worlds, axis, degrees):
    if (axis not in ("X", "Y", "Z") or type(degrees) not in (float, int)
            or not math.isfinite(degrees) or not 0 < abs(degrees) <= 360):
        raise ValueError("请选择微调轴并输入 0 到 360 度之间的非零角度。")
    turn = om.MQuaternion(math.radians(degrees), _axis(om, axis)).asMatrix()
    x, y = _axis(om, "X"), _axis(om, "Y")
    return {n: (x, y, turn * _frame(om, x * worlds[n], y * worlds[n])) for n in selected}


def _linear(om, matrix):
    values = list(matrix)
    values[12:15] = [0, 0, 0]
    return om.MMatrix(values)


def _angles(om, node, matrix, order, unit):
    euler = om.MEulerRotation.decompose(matrix, order)
    if not euler.asMatrix().isEquivalent(matrix, 1e-7):
        raise ValueError(f"{node} 无法只靠旋转保持轴向，请检查非均匀缩放或剪切。")
    return tuple(v / unit for v in euler)


def _solve(cmds, om, path, world, delta, goal):
    """Plan local edits and the expected world matrix given a parent world delta."""
    node = path.fullPathName()
    fn = om.MFnTransform(path)
    space = om.MSpace.kTransform
    parent = path.exclusiveMatrix()
    if world.isSingular() or parent.isSingular() or delta.isSingular():
        raise ValueError(f"{node} 的变换不可逆，请检查缩放。")
    next_parent = parent * delta
    angle = om.MAngle(1, om.MAngle.uiUnit()).asRadians()
    distance = om.MDistance(1, om.MDistance.uiUnit()).asCentimeters()
    edits = {}
    pivot = fn.rotatePivot(om.MSpace.kWorld)
    offset = pivot * next_parent.inverse() - pivot * parent.inverse()
    if offset.length() > 1e-10:
        edits["translate"] = tuple((fn.translation(space) + offset) / distance)

    rotation = fn.rotation(space)
    rotate = rotation.asMatrix()
    if not path.node().hasFn(om.MFn.kJoint):
        # Ordinary transform children keep their original world matrix and pivot.
        result = _linear(om, rotate * parent * next_parent.inverse())
        if not rotate.isEquivalent(result, 1e-10):
            edits["rotate"] = _angles(om, node, result, rotation.order, angle)
        return edits, world

    # Maya row vectors: world = scale * rotateAxis * rotate * jointOrient * post.
    # Recover post from the evaluated pose so inverseScale and offsetParentMatrix
    # are included, then propagate only the change in the actual parent's world.
    shape = om.MTransformationMatrix()
    shape.setScale(fn.scale(), space)
    shape.setShear(fn.shear(), space)
    pre = shape.asMatrix() * fn.rotateOrientation(space).asMatrix()
    orient = om.MEulerRotation(*(v * angle for v in cmds.getAttr(node + ".jointOrient")[0])).asMatrix()
    post = _linear(om, (pre * rotate * orient).inverse() * world * delta)
    if goal is None:
        # A preserved terminal or unselected child retains its rotate channels.
        result = (pre * rotate).inverse() * _linear(om, world) * post.inverse()
        expected = world
    else:
        aim, up, desired = goal
        source = _frame(om, aim * pre, up * pre)
        local = desired * post.inverse()
        target = _frame(om, om.MVector(*list(local)[:3]), om.MVector(*list(local)[4:7]))
        result = source.transpose() * target
        values = list(pre * result * post)
        values[12:15] = list(world)[12:15]
        expected = om.MMatrix(values)
        if not _frame(om, aim * expected, up * expected).isEquivalent(desired, 1e-7):
            raise ValueError(f"{node} 无法保持指定方向，请检查缩放。")
        if any(abs(v) > 1e-10 for v in rotation):
            edits["rotate"] = (0, 0, 0)
    if not orient.isEquivalent(result, 1e-10):
        edits["jointOrient"] = _angles(om, node, result, om.MEulerRotation.kXYZ, angle)
    return edits, expected


def _check_editable(cmds, om, path, edits):
    node = path.fullPathName()
    if path.isInstanced() or cmds.referenceQuery(node, isNodeReferenced=True):
        raise ValueError(f"{node} 是实例或引用，无法独立调整。")
    if cmds.listConnections(node, source=False, destination=True, type="skinCluster"):
        raise ValueError(f"{node} 已参与蒙皮，请在绑定前调整关节轴向。")
    # A keyed rotateY can have an incoming connection while rotate itself has none.
    # Leave Maya's normal parent.scale -> joint.inverseScale wiring intact.
    for plug in om.MFnDependencyNode(path.node()).getConnections():
        if not plug.isDestination:
            continue
        attr = plug.parent() if plug.isChild else plug
        if om.MFnAttribute(attr.attribute()).name in (
                "translate", "rotate", "scale", "rotateAxis", "jointOrient", "offsetParentMatrix",
                "rotateOrder", "shear", "inheritsTransform", "segmentScaleCompensate"):
            raise ValueError(f"{plug.name()} 有动画或驱动，请在绑定前调整关节轴向。")
    for channel in edits:
        for axis in "XYZ":
            plug = f"{node}.{channel}{axis}"
            if not cmds.getAttr(plug, settable=True):
                raise ValueError(f"{plug} 已锁定或不可写，无法调整关节轴向。")


def _plan(cmds, om, selected, worlds, goals):
    paths = dict(selected)
    for node in selected:
        for child in cmds.listRelatives(node, children=True, type="transform", fullPath=True) or []:
            if child not in paths:
                paths[child] = om.MSelectionList().add(child).getDagPath(0)
                worlds[child] = paths[child].inclusiveMatrix()

    plans, expected = {}, {}
    identity = om.MMatrix()
    for node in sorted(paths, key=lambda name: name.count("|")):
        path, world = paths[node], worlds[node]
        parent = node.rpartition("|")[0]
        delta = identity
        if parent in selected and cmds.getAttr(node + ".inheritsTransform"):
            delta = worlds[parent].inverse() * expected[parent]
        goal = goals.get(node)
        if goal in ("world", "parent"):
            ref = identity
            if goal == "parent":
                if parent in expected:
                    ref = expected[parent]
                else:
                    ref = om.MSelectionList().add(parent).getDagPath(0).inclusiveMatrix()
            x, y = _axis(om, "X"), _axis(om, "Y")
            goal = x, y, _frame(om, x * ref, y * ref)
        if goal is None and delta.isEquivalent(identity, 1e-10):
            expected[node] = world
            continue
        edits, expected[node] = _solve(cmds, om, path, world, delta, goal)
        if edits or not expected[node].isEquivalent(world, 1e-10):
            _check_editable(cmds, om, path, edits)
        if edits:
            plans[node] = edits
    return plans, paths, expected


def _apply(cmds, plans, paths, expected):
    if not plans:
        return
    if not cmds.undoInfo(query=True, state=True):
        raise ValueError("请先开启 Maya 撤销。")
    wrote = False
    cmds.undoInfo(openChunk=True, chunkName="QzOrientJoints")
    try:
        try:
            for node, edits in plans.items():
                for attr, values in edits.items():
                    cmds.setAttr(node + "." + attr, *values)
                    wrote = True
            for node, matrix in expected.items():
                if not paths[node].inclusiveMatrix().isEquivalent(matrix, 1e-6):
                    raise ValueError(f"{node} 世界位置或轴向读回不一致，已撤销本次操作。")
        finally:
            cmds.undoInfo(closeChunk=True)
    except Exception:
        if wrote:
            cmds.undo()
        raise


def _display(cmds, selected, visible):
    if type(visible) is not bool:
        raise ValueError("请指定显示或隐藏轴向。")
    plans = {}
    for node in selected:
        plug = node + ".displayLocalAxis"
        if bool(cmds.getAttr(plug)) != visible:
            if not cmds.getAttr(plug, settable=True) or cmds.listConnections(plug, s=True, d=False):
                raise ValueError(f"{plug} 已锁定或有驱动，无法修改显示。")
            plans[node] = {"displayLocalAxis": (visible,)}
    _apply(cmds, plans, selected, {})
    return dict(count=len(selected), changed=len(plans), visible=visible)


@register_action("orient_joints")
def orient_joints(operation, aim_axis="X", up_axis="Y", world_axis="Z", auto_up=False,
                  end="parent", axis=None, degrees=None, visible=None):
    from maya import cmds
    from maya.api import OpenMaya as om

    try:
        selected = {p.fullPathName(): p for p, comp in _selection(om)
                    if comp.isNull() and p.node().hasFn(om.MFn.kJoint)}
        if not selected:
            raise ValueError("请在 Maya 中选择关节。")
        if operation == "display":
            return _display(cmds, selected, visible)
        worlds = {node: path.inclusiveMatrix() for node, path in selected.items()}
        if operation == "orient":
            goals, info = _goals(om, selected, worlds, aim_axis, up_axis, world_axis, auto_up, end)
        elif operation == "tweak":
            goals = _tweaks(om, selected, worlds, axis, degrees)
            info = dict(axis=axis, degrees=degrees)
        else:
            raise ValueError("未知的关节轴向操作。")
        plans, paths, expected = _plan(cmds, om, selected, worlds, goals)
        _apply(cmds, plans, paths, expected)
        # A terminal can turn with its parent without needing a local channel edit.
        changed = sum(n in plans or not worlds[n].isEquivalent(expected[n], 1e-8) for n in selected)
        return dict(count=len(selected), changed=changed, compensated=len(plans.keys() - selected.keys()), **info)
    except ValueError as exc:
        return {"warning": str(exc), "count": 0}
