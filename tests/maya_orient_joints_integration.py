"""Isolated Maya integration. Run via tests/run_maya_native.py only."""
import json
import math
import os


def run():
    from maya import cmds as c
    from maya.api import OpenMaya as om

    assert c.about(batch=True) and os.environ.get("QZ_NATIVE_TOKEN")
    from maya_bridge import server
    assert "orient_joints" in server.reload_actions()
    c.file(new=True, force=True)
    c.currentUnit(linear="cm", angle="deg")
    c.undoInfo(state=True)
    checks = []

    def create(parent=None, t=(0, 0, 0), r=(0, 0, 0), kind="joint"):
        n = c.createNode(kind, skipSelect=True, **({"parent": parent} if parent else {}))
        c.setAttr(n + ".translate", *t)
        c.setAttr(n + ".rotate", *r)
        if parent and kind == "joint" and c.nodeType(parent) == "joint":
            c.connectAttr(parent + ".scale", n + ".inverseScale", force=True)
        return n

    def chain(*vectors):
        nodes = []
        for v in vectors:
            nodes.append(create(nodes[-1] if nodes else None, v))
        return nodes

    def world(n):
        return om.MSelectionList().add(n).getDagPath(0).inclusiveMatrix()

    def pos(m):
        return om.MVector(*list(m)[12:15])

    def vec(m, axis):
        start = 4 * "XYZ".index(axis[-1])
        v = om.MVector(*list(m)[start:start + 3]).normal()
        return -v if axis[0] == "-" else v

    def close(a, b):
        assert math.dist(a, b) < 1e-6, (list(a), list(b))

    def align(m, ref):
        for axis in "XYZ":
            close(vec(m, axis), vec(ref, axis))

    def aimed(a, b, up, aim_axis="X", up_axis="Y"):
        front = (pos(world(b)) - pos(world(a))).normal()
        close(vec(world(a), aim_axis), front)
        up = om.MVector(*up)
        close(vec(world(a), up_axis), (up - front * (up * front)).normal())

    def raw(n, attr):
        return c.getAttr(n + "." + attr)[0]

    def state(nodes):
        attrs = ("translate", "rotate", "rotateAxis", "scale", "shear")
        return {n: (list(world(n)), tuple(raw(n, a) for a in attrs), c.getAttr(n + ".rotateOrder"),
                    c.getAttr(n + ".displayLocalAxis"), raw(n, "jointOrient") if c.nodeType(n) == "joint" else ())
                for n in nodes}

    def unchanged(snapshot):
        for n, (matrix, channels, order, visible, jo) in snapshot.items():
            current = state([n])[n]
            close(matrix, current[0])
            for a, b in zip(channels, current[1]):
                close(a, b)
            assert current[2:4] == (order, visible)
            close(current[4], jo)

    def scene():
        return c.ls(sl=True, long=True), set(c.ls(long=True))

    def call(items, op="orient", also=(), warn="", noop=False, **kwargs):
        c.select(items, replace=True)
        c.flushUndo()
        nodes = list(items) + list(also)
        before, original = state(nodes), scene()
        response = server.dispatch("orient_joints", operation=op, **kwargs)
        assert response["ok"], response
        data = json.loads(json.dumps(response["data"], allow_nan=False))
        assert bool(data.get("warning")) == bool(warn), (op, items, data, kwargs)
        assert scene() == original
        if warn or noop:
            if warn:
                assert warn in data["warning"], data
            else:
                assert data["changed"] == 0, data
            unchanged(before)
            assert c.undoInfo(q=True, undoQueueEmpty=True)
            return data
        assert data["changed"] > 0, data
        after = state(nodes)
        for n, previous in before.items():
            close(previous[0][12:15], after[n][0][12:15])
            assert previous[1][2:] == after[n][1][2:] and previous[2] == after[n][2]
            if n in also or op == "display":
                close(previous[0], after[n][0])
        c.undo()
        assert c.undoInfo(q=True, undoQueueEmpty=True) and scene() == original
        unchanged(before)
        c.redo()
        assert scene() == original
        unchanged(after)
        return data

    root = create(t=(1, 3, 2), r=(0, 0, 30))
    wrist = create(root, (4, 0, 0), (15, 20, 70))
    fingers = [create(wrist, (1, i, .5), (5 * i, 12, 20)) for i in range(5)]
    tips = [create(n, (2, 0, 0)) for n in fingers]
    hand = [root] + fingers + tips
    data = call([wrist], also=hand)
    assert data["compensated"] == 5 and data["ends"] == 1
    align(world(wrist), world(root))
    close(raw(wrist, "rotate"), (0, 0, 0))
    call([wrist], also=hand, noop=True)
    call([wrist], also=hand, end="world")
    align(world(wrist), om.MMatrix())
    call([wrist], also=hand, end="keep", noop=True)
    assert call([root], also=[wrist], noop=True)["roots_kept"] == 1
    checks.append("single_joint_is_terminal_five_fingers_and_descendants_stay_put")

    call([wrist, fingers[1], fingers[3]], also=hand, warn="多个直接子关节")
    call([fingers[3], wrist], also=fingers[:3] + fingers[4:] + tips + [root])
    aimed(wrist, fingers[3], (0, 0, 1))
    align(world(fingers[3]), world(wrist))
    checks.append("selected_child_only_ambiguous_selected_fork_zero_write")

    a, b, d, e = chain((0, 0, 0), (3, 2, 0), (3, -1, 0), (1, 0, 2))
    original = [world(n) for n in (a, b, d, e)]
    call([d, b, a], auto_up=True, also=[e])
    aimed(a, b, (0, 0, 1))
    aimed(b, d, (0, 0, 1))
    align(world(d), world(b))
    first = [world(n) for n in (a, b, d)]
    c.undo()
    for n, m in zip((a, b, d, e), original):
        close(world(n), m)
    call([a, b, d], auto_up=True, also=[e])
    for n, m in zip((a, b, d), first):
        close(world(n), m)
    call([a, b, d], auto_up=True, also=[e], noop=True)
    checks.append("bend_normal_independent_of_pick_order_idempotent")

    terminal = world(d)
    call([a, d, b], aim_axis="-Z", up_axis="-X", world_axis="-Y", end="keep", also=[e])
    aimed(a, b, (0, -1, 0), "-Z", "-X")
    aimed(b, d, (0, -1, 0), "-Z", "-X")
    close(world(d), terminal)
    checks.append("signed_axes_keep_terminal_world")

    p, q, r = chain((7, 2, 1), (0, 0, 2), (0, 0, 7))
    call([r, p, q], auto_up=True)
    aimed(p, q, (1, 0, 0))
    aimed(q, r, (1, 0, 0))
    align(world(r), world(q))
    call([q, p, r], world_axis="-Y", auto_up=True)
    aimed(p, q, (0, -1, 0))
    checks.append("straight_chain_parallel_fallback_and_world_up")

    f, g, h = chain((10, 5, 1), (3, -2, 0), (3, 1, 0))
    data = call([g, a, f, d, h, b], auto_up=True, also=[e])
    assert data["ends"] == 2
    aimed(f, g, (0, 0, -1))
    aimed(a, b, (0, 0, 1))
    checks.append("independent_chains_do_not_share_bend_sign")

    call([b, e], end="world", also=[a, d])
    for n in (b, e):
        align(world(n), om.MMatrix())
    checks.append("selection_gap_creates_two_single_ends")

    control = create(b, (4, 2, -1), (5, 20, 32), kind="transform")
    c.setAttr(control + ".rotatePivot", .3, .5, 1)
    c.setAttr(control + ".rotateOrder", 3)
    c.setAttr(control + ".scale", 1.3, .8, .5)
    c.setAttr(b + ".rotateOrder", 4)
    c.setAttr(b + ".rotateAxis", 12, 14, 33)
    c.setAttr(b + ".rotate", -15, 8, 41)
    c.setAttr(b + ".jointOrient", 22, 48, -17)
    c.setAttr(b + ".scale", 1.3, .8, .5)
    # A scaled joint with an ordinary child may require shear to preserve it.
    call([b], "tweak", axis="X", degrees=41.5, also=[control, d, e], warn="非均匀缩放")
    c.setAttr(b + ".scale", 1.3, 1.3, 1.3)
    call([b], "tweak", axis="X", degrees=41.5, also=[control, d, e])
    close(raw(b, "rotate"), (0, 0, 0))
    checks.append("pivoted_transform_and_rotated_joint_preserved_unsafe_shear_refused")

    for axis in "XYZ":
        previous = [world(n) for n in (b, d)]
        call([d, b], "tweak", axis=axis, degrees=12.3, also=[control, e, a])
        turn = om.MQuaternion(math.radians(12.3), vec(om.MMatrix(), axis)).asMatrix()
        for n, old in zip((b, d), previous):
            align(world(n), turn * old)
        call([b, d], "tweak", axis=axis, degrees=-12.3, also=[control, e, a])
        for n, old in zip((b, d), previous):
            close(world(n), old)
    call([b], "tweak", axis="Z", degrees=360, also=[d, control], noop=True)
    checks.append("six_local_tweaks_independent_parent_child_roundtrip")

    c.currentUnit(linear="mm", angle="rad")
    call([p, q], "tweak", axis="Z", degrees=30, also=[r])
    call([q, p], aim_axis="Y", up_axis="X", world_axis="X", also=[r])
    aimed(p, q, (1, 0, 0), "Y", "X")
    c.currentUnit(linear="cm", angle="deg")
    checks.append("millimetre_radian_scene")

    base = create(kind="transform", t=(5, 3, -1), r=(7, 20, 50))
    start = create(base, (1, 2, 3), (30, 5, 40))
    c.setAttr(start + ".scale", 2.5, .8, 1.2)
    stop = create(start, (1, 2, -2), (30, 4, 10))
    call([start], also=[stop, base])
    align(world(start), world(base))
    call([stop, start], also=[base], world_axis="-X")
    aimed(start, stop, (-1, 0, 0))
    align(world(stop), world(start))
    checks.append("nonuniform_joint_scale_compensation_ordinary_parent")

    arm, elbow, hand_tip = chain((0, 0, 2), (2, 1, 3), (0, 2, 1))
    c.setAttr(arm + ".rotateAxis", 33, 18, -4)
    c.setAttr(arm + ".rotateOrder", 5)
    c.setAttr(arm + ".rotate", 13, -7, 25)
    c.setAttr(elbow + ".rotateOrder", 2)
    c.setAttr(elbow + ".rotate", 10, 17, -31)
    axes = ("X", "Y", "Z", "-X", "-Y", "-Z")
    for aim in axes:
        for up in axes:
            if aim[-1] == up[-1]:
                continue
            call([elbow, arm], aim_axis=aim, up_axis=up, world_axis="-Z", also=[hand_tip])
            aimed(arm, elbow, (0, 0, -1), aim, up)
            align(world(elbow), world(arm))
            for n in (arm, elbow):
                close(raw(n, "rotate"), (0, 0, 0))
    checks.append("24_signed_axis_pairs_with_rotate_axis_and_nondefault_rotate_order")

    straight = chain((0, 0, 0), (2, 0, 0), (2, 0, 0), (2, 1, 0), (2, -1, 0))
    call(straight, auto_up=True, world_axis="Y")
    for n, child in zip(straight, straight[1:]):
        aimed(n, child, (0, 0, -1))
    checks.append("straight_prefix_and_reverse_bend_keep_continuous_normal")
    line = chain((0, 0, 0), (3, 0, 0), (3, 0, 0))
    data = call(line, "tweak", axis="X", degrees=90)
    assert data["changed"] == 3, data
    for n in line:
        close(vec(world(n), "Y"), (0, 0, 1))
    checks.append("inherited_turn_counted_on_all_selected_joints")

    # Preflight must finish for every chain before writing the first attribute.
    def refused(items, message, op="orient", **kwargs):
        writes = []
        original = c.setAttr

        def record(plug, *args, **options):
            writes.append(plug)
            return original(plug, *args, **options)

        c.setAttr = record
        try:
            call(items, op, warn=message, **kwargs)
        finally:
            c.setAttr = original
        assert not writes, writes

    refused([a, b], "不能相同", aim_axis="-Y", up_axis="Y")
    refused([a, b], "轴向无效", world_axis="W")
    refused([a], "非零角度", "tweak", axis="Y", degrees=0)
    refused([a], "非零角度", "tweak", axis="Y", degrees=float("nan"))
    refused([a], "显示或隐藏", "display", visible=1)
    refused([base], "选择关节")
    c.select(clear=True)
    assert "选择关节" in server.dispatch("orient_joints", operation="orient")["data"]["warning"]
    same, same2 = chain((4, 3, 2), (0, 0, 0))
    refused([p, q, same, same2], "位置重合")
    checks.append("empty_non_joint_invalid_parameters_and_coincident_points_zero_write")

    protect, lock = chain((20, 1, 1), (4, 2, 2))
    c.setAttr(lock + ".tx", lock=True)
    refused([p, protect], "锁定", "tweak", axis="Z", degrees=40, also=[q, lock])
    c.setAttr(lock + ".tx", lock=False)
    c.setAttr(protect + ".jointOrientY", lock=True)
    refused([p, protect], "锁定", "tweak", axis="Y", degrees=40, also=[q, lock])
    c.setAttr(protect + ".jointOrientY", lock=False)
    c.setKeyframe(lock, attribute="rotateY", value=20)
    refused([p, protect], "驱动", "tweak", axis="X", degrees=20, also=[q, lock])
    assert c.listConnections(lock + ".rotateY", type="animCurve")
    target = create(kind="transform", r=(33, 20, 1))
    constrained = create()
    c.orientConstraint(target, constrained)
    refused([p, constrained], "驱动", "tweak", axis="Z", degrees=90, also=[q])
    checks.append("locked_channels_keyframes_and_constraints_whole_batch_zero_write")

    bound, tip = chain((0, 0, 0), (1, .5, 0))
    mesh = c.polyPlane(subdivisionsX=2, subdivisionsY=2, constructionHistory=False)[0]
    skin = c.skinCluster([bound, tip], mesh, toSelectedBones=True)[0]
    vertices = c.xform(mesh + ".vtx[*]", q=True, t=True, ws=True)
    refused([p, bound, tip], "蒙皮", also=[q])
    refused([bound], "蒙皮", "tweak", axis="Z", degrees=30, also=[tip])
    assert vertices == c.xform(mesh + ".vtx[*]", q=True, t=True, ws=True) and c.objExists(skin)
    checks.append("bound_joints_blocked_skin_mesh_unchanged")

    data = call([bound, base], "display", visible=True, also=[tip])
    assert data["count"] == 1
    assert c.getAttr(bound + ".displayLocalAxis") and not c.getAttr(tip + ".displayLocalAxis")
    call([bound], "display", visible=True, noop=True)
    call([bound], "display", visible=False)
    assert not c.getAttr(bound + ".displayLocalAxis")
    checks.append("display_selection_only_bound_allowed_and_idempotent")

    # Fail the second node and confirm one earlier user edit is still undoable.
    first, second = create(t=(3, 0, 0)), create(t=(6, 1, 0))
    c.select(first, second, replace=True)
    c.flushUndo()
    c.setAttr(first + ".tx", 8)
    before = state([first, second])
    original = c.setAttr
    writes = []

    def fail(plug, *args, **kwargs):
        writes.append(plug)
        if len(writes) == 2:
            raise RuntimeError("test injected")
        return original(plug, *args, **kwargs)

    c.setAttr = fail
    try:
        response = server.dispatch("orient_joints", operation="tweak", axis="Y", degrees=15)
    finally:
        c.setAttr = original
    assert not response["ok"] and "test injected" in response["error"] and len(writes) == 2, response
    unchanged(before)
    c.undo()
    assert c.getAttr(first + ".tx") == 3 and c.undoInfo(q=True, undoQueueEmpty=True)
    checks.append("runtime_failure_rolls_back_and_preserves_previous_undo")
    return dict(ok=True, checks=checks)
