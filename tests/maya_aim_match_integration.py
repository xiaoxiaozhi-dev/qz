"""Exercise the registered aim action in tests/run_maya_native.py's isolated batch."""
import itertools
import json
import math
import os


def run():
    from maya import cmds as c
    from maya.api import OpenMaya as om

    assert c.about(batch=True) and os.environ.get("QZ_NATIVE_TOKEN")
    from maya_bridge import server
    assert "aim_match" in server.reload_actions()
    c.file(new=True, force=True)
    c.currentUnit(linear="cm", angle="deg")
    c.undoInfo(state=True)
    checks = []

    def close(a, b, tol=1e-6):
        assert math.dist(a, b) < tol, (a, b)

    def path(n):
        return om.MSelectionList().add(n).getDagPath(0)

    def pivot(n):
        return list(om.MFnTransform(path(n)).rotatePivot(om.MSpace.kWorld))[:3]

    def world(n):
        return path(n).inclusiveMatrix()

    def selection():
        return c.ls(selection=True, flatten=True, long=True) or []

    def call(op="apply", warn=False, **kwargs):
        response = server.dispatch("aim_match", operation=op, **kwargs)
        assert response["ok"], response
        result = json.loads(json.dumps(response["data"], allow_nan=False))
        assert bool(result.get("warning")) == warn, (op, result, kwargs)
        return result

    def capture(items, expected):
        c.select(items, replace=True)
        c.flushUndo()
        before = selection(), set(c.ls(long=True))
        close(call("capture")["point"], expected)
        assert (selection(), set(c.ls(long=True))) == before
        assert c.undoInfo(q=True, undoQueueEmpty=True)

    def check_axis(node, axis, target, up_axis="Y", up=None):
        def vector(label):
            sign = -1 if label.startswith("-") else 1
            i = "XYZ".index(label[-1])
            return om.MVector(*list(world(node))[4*i:4*i+3]) * sign

        origin = om.MVector(*pivot(node))
        front = (om.MVector(*target) - origin).normal()
        close(vector(axis).normal(), front)
        if up is not None:
            v = om.MVector(*up) - origin
            desired = (v - front * (v * front)).normal()
            actual = vector(up_axis)
            close((actual - front * (actual * front)).normal(), desired)

    def match(nodes, **kwargs):
        c.select(nodes, replace=True)
        c.flushUndo()
        before = [world(n) for n in nodes]
        pivots = [pivot(n) for n in nodes]
        scene = set(c.ls(long=True)), selection()
        result = call(**kwargs)
        assert result["count"] == len(nodes) and result["changed"] > 0, result
        after = [world(n) for n in nodes]
        for n, old in zip(nodes, pivots):
            close(pivot(n), kwargs.get("position", old))
            if "target" in kwargs:
                check_axis(n, kwargs.get("aim_axis", "X"), kwargs["target"],
                           kwargs.get("up_axis", "Y"), kwargs.get("up"))
        assert scene == (set(c.ls(long=True)), selection())
        c.undo()
        assert c.undoInfo(q=True, undoQueueEmpty=True)
        for n, matrix in zip(nodes, before):
            close(world(n), matrix)
        c.redo()
        for n, matrix in zip(nodes, after):
            close(world(n), matrix)
        assert scene == (set(c.ls(long=True)), selection())

    mesh = c.polyPlane(w=2, h=2, sx=1, sy=1, ch=False)[0]
    for i, p in enumerate([(0, 0, 0), (1, 0, 0), (8, 0, 0), (11, 2, 2)]):
        c.xform(f"{mesh}.vtx[{i}]", ws=True, translation=p)
    capture(mesh+".vtx[0:2]", (4, 0, 0))
    capture(mesh+".e[0]", (0.5, 0, 0))
    capture(mesh+".f[0]", (5.5, 1, 1))
    capture(mesh, (5.5, 1, 1))
    capture([mesh+".vtx[0]", mesh+".e[0]", mesh+".f[0]"], (5.5, 1, 1))
    assert len(c.listRelatives(mesh, shapes=True)) == 1
    checks.append("mesh_bbox_no_orig_selection_or_undo")

    group = c.createNode("transform", name="EmptyRoot")
    empty = c.createNode("transform", parent=group, name="AimOffset")
    curve = c.curve(d=1, p=[(2, 1, 0), (4, 3, 1), (9, -2, 2)])
    c.setAttr(curve+".rotatePivot", 0.5, 2, -1)
    c.setAttr(curve+".translate", 10, 0, 2)
    capture(curve, (10.5, 2, 1))
    capture(curve+".cv[0:1]", (13, 2, 2.5))
    capture(empty, (0, 0, 0))
    locator = c.spaceLocator()[0]
    c.setAttr(locator+".t", -6, 8, 2)
    capture([locator, empty], (-3, 4, 1))
    joint = c.createNode("joint")
    c.setAttr(joint+".t", 1, 2, 3)
    c.setAttr(joint+".jo", 15, -22, 38)
    capture(joint, (1, 2, 3))
    checks.append("empty_joint_curve_cv_locator_capture")
    c.select(clear=True)
    c.flushUndo()
    call("capture", warn=True)
    assert c.undoInfo(q=True, undoQueueEmpty=True)
    checks.append("empty_pick")

    p, t, u = [2, 3, 4], [2, 3, 9], [2, 8, 5]
    match([empty], position=p, target=t, up=u)
    assert c.objExists(group) and c.objExists(empty)
    checks.append("empty_group_survives")
    c.setAttr(mesh+".rz", 37)
    c.setAttr(mesh+".rx", lock=True)
    match([mesh], position=p)
    close(c.getAttr(mesh+".r")[0], (0, 0, 37))
    c.setAttr(mesh+".rx", lock=False)
    checks.append("position_only_keeps_rotation")
    c.setAttr(locator+".tx", lock=True)
    c.setAttr(locator+".rx", 27)
    initial = world(locator)
    swing = om.MQuaternion(om.MVector(1, 0, 0), (om.MVector(*t) - om.MVector(*pivot(locator))).normal())
    match([locator], target=t)
    close(om.MVector(0, 1, 0) * world(locator), (om.MVector(0, 1, 0) * initial).rotateBy(swing))
    c.setAttr(locator+".tx", lock=False)
    checks.append("target_only_shortest_swing")
    match([curve], position=p, target=t)
    checks.append("position_target_offset_pivot")
    match([joint], target=t, up=u)
    close(c.getAttr(joint+".jo")[0], (15, -22, 38))
    checks.append("target_up_preserves_joint_orient")
    match([curve, empty, locator, joint], target=[-6, 9, 5], up=[-5, 7, 3],
          aim_axis="-Z", up_axis="X")
    checks.append("batch_separate_origins")
    match([curve, empty, locator, joint], position=p, target=t, up=u)
    checks.append("batch_shared_origin")
    c.flushUndo()
    assert call(position=p, target=t, up=u)["changed"] == 0
    assert c.undoInfo(q=True, undoQueueEmpty=True)
    checks.append("repeat_noop")

    parent = c.createNode("transform")
    child = c.createNode("joint", parent=parent)
    c.setAttr(parent+".r", 20, 12, -53)
    c.setAttr(parent+".s", 2, .7, 1.3)
    c.setAttr(child+".t", 3, 5, -2)
    c.setAttr(child+".rotateAxis", 12, 22, 32)
    c.setAttr(child+".jo", -11, 14, 22)
    c.connectAttr(parent+".scale", child+".inverseScale", force=True)
    match([child, parent], target=[10, -4, 5], up=[7, 8, 10])
    checks.append("parent_child_reverse_order")

    obj = c.createNode("transform", parent=parent)
    c.setAttr(obj+".s", -1.2, .5, 2)
    c.setAttr(obj+".shear", .05, .1, -.03)
    c.setAttr(obj+".rotateAxis", 17, -5, 37)
    c.setAttr(obj+".rotatePivot", .5, -.2, .12)
    c.setAttr(obj+".offsetParentMatrix", *list(world(joint)), type="matrix")
    for order, (a, b) in enumerate(itertools.permutations("XYZ", 2)):
        c.setAttr(obj+".rotateOrder", order)
        for first, second in itertools.product(("", "-"), repeat=2):
            match([obj], position=[5+order, -3, 4], target=t, up=u, aim_axis=first+a, up_axis=second+b)
    checks.append("24_signed_axis_pairs_six_orders_scaled_parent_offset_shear")
    for unit, cm in (("m", 100), ("mm", .1)):
        c.currentUnit(linear=unit, angle="rad")
        c.setAttr(locator+".translate", 1, 2, 3)
        capture(locator, (cm, 2*cm, 3*cm))
        match([locator], position=p, target=t, up=u, aim_axis="Z", up_axis="-X")
    c.currentUnit(linear="cm", angle="deg")
    checks.append("snapshot_internal_units")

    c.select(empty)
    c.flushUndo()
    previous = world(empty)
    for options in (dict(), dict(up=u), dict(position=p, up=u), dict(position=p, target=p),
                    dict(position=p, target=t, up=[2, 3, -10]),
                    dict(target=t, aim_axis="X", up_axis="-X"), dict(position=[1, 2]),
                    dict(position=[1, 2, float("nan")])):
        call(warn=True, **options)
        assert c.undoInfo(q=True, undoQueueEmpty=True)
        close(previous, world(empty))
    c.select(mesh+".vtx[0]")
    call(warn=True, target=t)
    checks.append("invalid_combinations_and_components_zero_write")

    c.select(empty, locator)
    c.setAttr(locator+".ry", lock=True)
    c.flushUndo()
    call(warn=True, position=[12, 13, 14], target=t)
    assert c.undoInfo(q=True, undoQueueEmpty=True)
    close(world(empty), previous)
    c.setAttr(locator+".ry", lock=False)
    c.setKeyframe(locator, attribute="ry", value=10)
    c.flushUndo()
    call(warn=True, position=[12, 13, 14], target=t)
    assert c.undoInfo(q=True, undoQueueEmpty=True) and c.listConnections(locator+".ry", type="animCurve")
    close(world(empty), previous)
    checks.append("locked_and_animated_batch_preflight")

    c.select(empty, joint)
    c.setAttr(empty+".tx", 7)
    before = world(empty), world(joint)
    original = c.setAttr

    def fail(plug, *args, **kwargs):
        if plug == path(joint).fullPathName() + ".rotate":
            raise RuntimeError("test injected")
        return original(plug, *args, **kwargs)

    c.setAttr = fail
    try:
        response = server.dispatch("aim_match", operation="apply", position=[12, 13, 14], target=t)
    finally:
        c.setAttr = original
    assert not response["ok"] and "test injected" in response["error"], response
    close(world(empty), before[0])
    close(world(joint), before[1])
    c.undo()
    close(world(empty), previous)
    checks.append("second_object_failure_rollback_preserves_undo")
    return dict(ok=True, checks=checks)
