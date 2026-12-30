"""Read world-space points and match Maya transforms without creating helper nodes."""
import math

from maya_bridge import register_action


def _selection(om):
    it = om.MItSelectionList(om.MGlobal.getActiveSelectionList())
    while not it.isDone():
        if it.itemType() != om.MItSelectionList.kDagSelectionItem:
            raise ValueError("请选择场景中的物体或组件。")
        yield it.getComponent()
        it.next()


def _points(om, path, component):
    world = om.MSpace.kWorld
    if component.isNull() and path.node().hasFn(om.MFn.kTransform):
        meshes = []
        for index in range(path.numberOfShapesDirectlyBelow()):
            shape = om.MDagPath(path)
            shape.extendToShape(index)
            if shape.node().hasFn(om.MFn.kMesh) and not om.MFnDagNode(shape).isIntermediateObject:
                meshes.append(shape)
        if not meshes:
            yield om.MFnTransform(path).rotatePivot(world)
        for shape in meshes:
            yield from om.MFnMesh(shape).getPoints(world)
        return

    if path.node().hasFn(om.MFn.kNurbsCurve):
        curve = om.MFnNurbsCurve(path)
        if component.isNull():
            path = om.MDagPath(path)
            path.pop()
            yield om.MFnTransform(path).rotatePivot(world)
        elif component.apiType() == om.MFn.kCurveCVComponent:
            indices = om.MFnSingleIndexedComponent(component)
            for i in range(curve.numCVs) if indices.isComplete else indices.getElements():
                yield curve.cvPosition(i, world)
        else:
            raise ValueError("曲线请选控制器或 CV 点。")
        return

    if path.node().hasFn(om.MFn.kMesh):
        mesh = om.MFnMesh(path)
        if component.isNull():
            yield from mesh.getPoints(world)
            return
        ids = om.MFnSingleIndexedComponent(component)
        kind = component.apiType()
        if kind == om.MFn.kMeshVertComponent:
            if ids.isComplete:
                yield from mesh.getPoints(world)
            else:
                for vertex in ids.getElements():
                    yield mesh.getPoint(vertex, world)
            return
        if kind in (om.MFn.kMeshEdgeComponent, om.MFn.kMeshPolygonComponent):
            edge = kind == om.MFn.kMeshEdgeComponent
            count = mesh.numEdges if edge else mesh.numPolygons
            vertices = mesh.getEdgeVertices if edge else mesh.getPolygonVertices
            for index in range(count) if ids.isComplete else ids.getElements():
                for vertex in vertices(index):
                    yield mesh.getPoint(vertex, world)
            return
    raise ValueError("请拾取网格点、边、面、物体、关节或曲线 CV。")


def _capture(om):
    # OpenMaya uses cm internally. Keep the snapshot independent of later UI unit changes.
    box = om.MBoundingBox()
    found = False
    for path, component in _selection(om):
        for point in _points(om, path, component):
            box.expand(point)
            found = True
    if not found:
        raise ValueError("请先在 Maya 中选择要拾取的物体或组件。")
    return {"point": list(box.center)[:3]}


def _point(om, values):
    if values is None:
        return None
    if not (isinstance(values, (tuple, list)) and len(values) == 3 and
            all(type(x) in (int, float) and math.isfinite(x) for x in values)):
        raise ValueError("拾取坐标无效，请重新拾取。")
    return om.MPoint(*values)


def _axis(om, name):
    if name not in ("X", "Y", "Z", "-X", "-Y", "-Z"):
        raise ValueError("轴向无效。")
    sign = -1 if name.startswith("-") else 1
    return om.MVector(*(sign if axis == name[-1] else 0 for axis in "XYZ"))


def _unit(vector, error):
    length = vector.length()
    if not math.isfinite(length) or length < 1e-10:
        raise ValueError(error)
    return vector / length


def _frame(om, aim, up):
    x = _unit(aim, "朝向无法确定，请检查物体缩放。")
    z = _unit(x ^ up, "向上点与瞄准方向共线，请重新拾取。")
    y = z ^ x
    return om.MMatrix([*x, 0, *y, 0, *z, 0, 0, 0, 0, 1])


def _desired(om, path, origin, target, up, aim_axis, up_axis):
    forward = _unit(target - origin, "位置与目标重合，无法确定朝向。")
    if up is not None:
        vertical = _unit(up - origin, "向上点与位置重合，请重新拾取。")
    else:
        # Shortest swing from the current aim. At 180 degrees keep the old up.
        world = path.inclusiveMatrix()
        old = _unit(aim_axis * world, "物体朝向轴缩放为零。")
        vertical = up_axis * world
        if (old + forward).length() > 1e-10:
            vertical = vertical.rotateBy(om.MQuaternion(old, forward))
    return _frame(om, forward, vertical)


def _rotation(om, path, desired, aim_axis, up_axis):
    world = path.inclusiveMatrix()
    if world.isSingular():
        raise ValueError(f"{path.fullPathName()} 的世界变换不可逆，请检查缩放。")
    fn = om.MFnTransform(path)
    space = om.MSpace.kTransform
    current = fn.rotation(space)
    shape = om.MTransformationMatrix()
    shape.setScale(fn.scale(), space)
    shape.setShear(fn.shear(), space)
    before = shape.asMatrix() * fn.rotateOrientation(space).asMatrix()
    # For directions, World = before * rotate * after. Recover after^-1 from
    # the evaluated matrix so jointOrient, scale compensation and parents survive.
    inverse_after = world.inverse() * before * current.asMatrix()
    source = _frame(om, aim_axis * before, up_axis * before)
    local = desired * inverse_after
    dest = _frame(om, om.MVector(*list(local)[:3]), om.MVector(*list(local)[4:7]))
    matrix = source.transpose() * dest
    # Maya 2024's closestSolution can change the orientation when the previous
    # rotation is at a gimbal singularity. Only compare equivalent Euler cuts.
    raw = om.MEulerRotation.decompose(matrix, current.order)
    cuts = (raw, raw.alternateSolution())
    offsets = [[math.remainder(v - old, math.tau) for v, old in zip(cut, current)]
               for cut in cuts if cut.asMatrix().isEquivalent(matrix, 1e-8)]
    if not offsets:
        raise ValueError(f"{path.fullPathName()} 无法按原旋转顺序还原朝向。")
    delta = min(offsets, key=lambda values: sum(v * v for v in values))
    result = om.MEulerRotation(*(v + d for v, d in zip(current, delta)), current.order)
    return current, result


def _writable(cmds, node, channel):
    for suffix in "XYZ":
        plug = node + "." + channel + suffix
        if (not cmds.getAttr(plug, settable=True) or
                cmds.listConnections(plug, source=True, destination=False)):
            raise ValueError(f"{plug} 已锁定或有驱动，无法匹配。")


def _plans(cmds, om, position, target, up, aim_axis, up_axis):
    plans = []
    for path, component in _selection(om):
        if not component.isNull() or not path.node().hasFn(om.MFn.kTransform):
            raise ValueError("匹配时请选择物体、控制器或关节，不要选择组件。")
        if path.isInstanced():
            raise ValueError("实例节点有多个世界位置，无法独立匹配。")
        node = path.fullPathName()
        pivot = om.MFnTransform(path).rotatePivot(om.MSpace.kWorld)
        origin = position if position is not None else pivot
        desired = None
        if target is not None:
            desired = _desired(om, path, origin, target, up, aim_axis, up_axis)
            _writable(cmds, node, "rotate")
        if (origin - pivot).length() > 1e-8:
            _writable(cmds, node, "translate")
        plans.append((path, origin, desired))
    if not plans:
        raise ValueError("请在 Maya 中选择要匹配的物体、控制器或关节。")
    return sorted(plans, key=lambda plan: plan[0].length())


def _match(cmds, om, plans, aim_axis, up_axis):
    if not cmds.undoInfo(query=True, state=True):
        raise ValueError("请先开启 Maya 撤销。")
    distance = om.MDistance(1, om.MDistance.uiUnit()).asCentimeters()
    angle = om.MAngle(1, om.MAngle.uiUnit()).asRadians()
    changed = 0
    cmds.undoInfo(openChunk=True, chunkName="QzAimMatch")
    try:
        try:
            # A selected ancestor may have moved a child since preflight.
            for path, origin, desired in plans:
                node = path.fullPathName()
                fn = om.MFnTransform(path)
                delta = origin - fn.rotatePivot(om.MSpace.kWorld)
                moved = delta.length() > 1e-8
                if moved:
                    _writable(cmds, node, "translate")
                    parent = path.exclusiveMatrix()
                    if parent.isSingular():
                        raise ValueError(f"{node} 的父级变换不可逆。")
                    offset = fn.translation(om.MSpace.kTransform) + delta * parent.inverse()
                    cmds.setAttr(node + ".translate", *(offset / distance))
                    changed += 1
                if desired is not None:
                    current, result = _rotation(om, path, desired, aim_axis, up_axis)
                    if not current.asMatrix().isEquivalent(result.asMatrix(), 1e-10):
                        cmds.setAttr(node + ".rotate", *(v / angle for v in result))
                        if not moved:
                            changed += 1

            for path, origin, desired in plans:
                name = path.fullPathName()
                if (om.MFnTransform(path).rotatePivot(om.MSpace.kWorld) - origin).length() > 1e-6:
                    raise ValueError(f"{name} 的位置读回不一致，已取消匹配。")
                if desired is not None:
                    world = path.inclusiveMatrix()
                    actual = _frame(om, aim_axis * world, up_axis * world)
                    if not actual.isEquivalent(desired, 1e-6):
                        raise ValueError(f"{name} 的朝向读回不一致，已取消匹配。")
        finally:
            cmds.undoInfo(closeChunk=True)
    except Exception:
        if changed:
            cmds.undo()
        raise
    return {"count": len(plans), "changed": changed}


@register_action("aim_match")
def aim_match(operation, position=None, target=None, up=None, aim_axis="X", up_axis="Y"):
    from maya import cmds
    from maya.api import OpenMaya as om

    try:
        if operation == "capture":
            return _capture(om)
        if operation != "apply":
            raise ValueError("未知的朝向匹配操作。")
        position, target, up = (_point(om, p) for p in (position, target, up))
        if position is None and target is None:
            raise ValueError("请至少启用位置或目标。")
        if up is not None and target is None:
            raise ValueError("向上点需要配合目标使用。")
        aim, vertical = _axis(om, aim_axis), _axis(om, up_axis)
        if aim_axis[-1] == up_axis[-1]:
            raise ValueError("朝向轴和向上轴不能相同。")
        plans = _plans(cmds, om, position, target, up, aim, vertical)
        return _match(cmds, om, plans, aim, vertical)
    except ValueError as exc:
        return {"warning": str(exc), "count": 0}
