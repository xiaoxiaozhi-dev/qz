"""Run via tests/run_maya_native.py only. All objects are created in an isolated scene."""
import json
import math
import os
from pathlib import Path


def run():
    from maya import cmds as c
    assert c.about(batch=True) and os.environ.get("QZ_NATIVE_TOKEN")
    from maya_bridge import server
    assert "controller_manager" in server.reload_actions()
    from maya_actions import _controller_core as core, _controller_data as data
    c.file(new=True, force=True)
    c.undoInfo(state=True)
    checks = []

    def call(op, fail=False, **kwargs):
        res = server.dispatch("controller_manager", operation=op, **kwargs)
        assert res["ok"], res
        result = json.loads(json.dumps(res["data"], allow_nan=False))
        assert bool(result.get("warning")) == fail, (op, result)
        return result

    def read():
        return call("capture")["shapes"]

    def verts(node):
        return [c.pointPosition(v, world=True) for shape in core.Editor().shapes(node)
                for v in c.ls(shape+".cv[*]", flatten=True, long=True)]

    def same(a, b):
        assert len(a) == len(b) and all(math.dist(p, q) < 1e-5 for p, q in zip(a, b)), (a[:3], b[:3])

    def restored(node, before):
        after = verts(node)
        c.undo()
        same(verts(node), before)
        c.redo()
        same(verts(node), after)

    shapes = Path(os.environ["QZ_NATIVE_PROJECT"]) / "plugins/maya/controller_manager/shapes"
    docs = [data.document(json.loads(p.read_text(encoding="utf8"))) for p in sorted(shapes.glob("*.json"))]
    assert len(docs) >= 25
    arrow, ring, square, box = [doc["shapes"] for doc in docs[:4]]
    for doc in docs:
        c.select(clear=True)
        ctrl = call("create", shapes=doc["shapes"], zero=False)["names"][0]
        curves = core.Editor().shapes(ctrl)
        assert len(curves) == len(doc["shapes"]) == len(c.ls(curves, visible=True))
        assert all(c.getAttr(s + ".ihi") == 0 for s in curves)
        result = read()
        assert core.identical(result, data.sized(doc["shapes"], 1))
        if doc["name"] == "环形箭头":
            arc, head = [shape["points"] for shape in result]
            left, tip, right = head
            assert math.dist(arc[-1], tip) < 1e-8
            # The arrow points up-right, bisecting its two wings along the final arc segment.
            tangent = [a-b for a, b in zip(tip, arc[-2])]
            direction = [v-(a+b)/2 for v, a, b in zip(tip, left, right)]
            assert direction[0] > 0 and direction[1] > 0
            assert math.dist(left, tip) > .1 and abs(math.dist(left, tip)-math.dist(right, tip)) < 1e-8
            cosine = sum(a*b for a, b in zip(direction, tangent)) / (math.hypot(*direction)*math.hypot(*tangent))
            assert cosine > .99999
            checks.append("arc_arrow")
    assert "arc_arrow" in checks
    checks.append("library")
    checks.append("new_shapes_hidden_in_channel_box_visible_in_scene")
    c.select(clear=True)
    joint = c.joint(position=(4, 2, 3))
    c.setAttr(joint+".jointOrientZ", 32)
    c.select(joint)
    a = call("create", shapes=arrow, radius=2)["names"][0]
    same([c.xform(a, q=True, ws=True, t=True)], [[4, 2, 3]])
    assert abs(c.xform(a, q=True, ws=True, rotation=True)[2] - 32) < .001
    assert c.getAttr(a+".translate")[0] == (0, 0, 0) and c.getAttr(a+".rotate")[0] == (0, 0, 0)
    c.undo()
    assert not c.objExists(a) and c.ls(sl=True) == [joint]
    c.redo()
    assert c.objExists(a)
    assert all(c.getAttr(s + ".ihi") == 0 for s in core.Editor().shapes(a))
    checks.append("joint_zero_undo")

    # Controller names normalize terminal joint/jnt suffixes and increment the
    # complete generated set when the normalized controller already exists.
    c.select(clear=True)
    wrist = c.joint(name="wrist_joint", position=(8, 0, 0))
    wrist_upper = c.joint(name="wrist_Joint", position=(10, 0, 0))
    c.select(wrist)
    first = call("create", shapes=arrow, create_options={"ctrl": True, "grp": True, "offset": False})
    assert first["names"][0].endswith("|wrist_ctrl")
    assert c.objExists("wrist_ctrl_grp") and c.objExists("wrist_ctrl")
    c.select(wrist_upper)
    second = call("create", shapes=arrow, create_options={"ctrl": True, "grp": True, "offset": False})
    assert second["names"][0].endswith("|wrist01_ctrl")
    assert c.objExists("wrist01_ctrl_grp") and c.objExists("wrist01_ctrl")
    checks.append("joint_name_normalization")

    # Without Ctrl the generated groups are parallel driver nodes. Ordinary
    # drive modes keep the source DAG parent unchanged.
    mesh = c.polyCube(name="driver_mesh", constructionHistory=False)[0]
    source_parent = (c.listRelatives(mesh, parent=True, fullPath=True) or [None])[0]
    c.select(mesh)
    group_only = call("create", shapes=arrow,
                      create_options={"ctrl": False, "grp": True, "offset": True},
                      driver="prs")
    assert group_only["names"][0].endswith("|driver_mesh_grp")
    assert c.objExists("driver_mesh_offset") and c.objExists("driver_mesh_grp")
    assert (c.listRelatives(mesh, parent=True, fullPath=True) or [None])[0] == source_parent
    assert c.listConnections(mesh + ".translateX", source=True, type="pointConstraint")
    assert c.listConnections(mesh + ".rotateX", source=True, type="orientConstraint")
    assert c.listConnections(mesh + ".scaleX", source=True, type="scaleConstraint")
    c.setAttr(group_only["names"][0] + ".tx", 3)
    assert abs(c.getAttr(mesh + ".tx") - 3) < 1e-6
    c.select(mesh)
    call("create", fail=True, create_options={"grp": True}, driver="child")
    assert not c.listRelatives(mesh, parent=True)
    checks.append("group_driver_keeps_parent")

    # Child is the only mode that changes the source hierarchy.
    mesh = c.polyCube(name="free_mesh", constructionHistory=False)[0]
    c.select(mesh)
    child = call("create", shapes=arrow,
                 create_options={"ctrl": False, "grp": True, "offset": False}, driver="child")
    child_driver = child["names"][0]
    assert (c.listRelatives(mesh, parent=True, fullPath=True) or [None])[0] == child_driver
    c.select(clear=True)
    oriented = c.joint(name="oriented_joint", position=(14, 0, 0))
    c.setAttr(oriented + ".jointOrient", 12, -7, 23)
    before_oriented = c.xform(oriented, q=True, ws=True, matrix=True)
    c.select(oriented)
    oriented_group = call("create", shapes=arrow,
                          create_options={"ctrl": False, "grp": True, "offset": True}, driver="child")
    assert c.getAttr(oriented + ".jointOrient")[0] == (0, 0, 0)
    after_oriented = c.xform(oriented, q=True, ws=True, matrix=True)
    assert all(abs(a - b) < 1e-6 for a, b in zip(after_oriented, before_oriented))
    assert (c.listRelatives(oriented, parent=True, fullPath=True) or [None])[0] == oriented_group["names"][0]
    checks.append("group_child_reparent")

    mesh = c.polyCube()[0]
    c.select(mesh+".vtx[0:2]")
    positions = [c.pointPosition(mesh+f".vtx[{i}]", world=True) for i in range(3)]
    c.softSelect(softSelectDistance=3.25)
    nodes = call("create", shapes=ring, zero=False, soft=True)["names"]
    same([c.xform(n, q=True, ws=True, t=True) for n in nodes], positions)
    assert len(nodes) == 3 and abs(data.radius(core.Editor().read(nodes[0]))-3.25) < 1e-5
    c.undo()
    assert not any(c.objExists(n) for n in nodes)
    c.redo()
    checks.append("vertex_batch_soft")
    b = nodes[0]
    c.setAttr(b+".scale", -1, 2, .5)
    c.setAttr(b+".rotate", 13, 12, 76)
    c.select(b)
    call("color", color=dict(index=13), outliner=True)
    call("width", value=3.5)
    call("width", value=3.6)
    width_plug = core.Editor().shapes(b)[0]+".lineWidth"
    assert math.isclose(c.getAttr(width_plug), 3.6, abs_tol=1e-6)
    c.undo()
    assert c.getAttr(width_plug) == 3.5
    checks.append("line_width_tenth")
    style = call("copy_color")["color"]
    assert style["index"] == 13 and style["enabled"] and style["out_enabled"]
    old = verts(b)
    call("color", color=dict(rgb_mode=True, rgb=[.3,.5,.9]), outliner=True)
    assert call("copy_color")["color"]["rgb_mode"]
    c.undo()
    assert call("copy_color")["color"] == style
    call("reset_color", outliner=True)
    assert not call("copy_color")["color"]["enabled"]
    call("color", color=style, outliner=True)
    same(verts(b), old)
    checks.append("color_width")
    old = verts(b)
    uid = c.ls(b, uuid=True)
    before = read()
    c.addAttr(b, longName="testAttr", attributeType="double", keyable=True)
    c.setKeyframe(b+".testAttr", time=1, value=11)
    shape = core.Editor().shapes(b)[0]
    shape_id = c.ls(shape, uuid=True)
    c.setAttr(shape + ".ihi", 2)
    call("replace", shapes=box)
    assert c.ls(b, uuid=True) == uid and c.ls(shape, uuid=True) == shape_id
    assert core.identical(read(), data.sized(box, data.radius(before)))
    for s in core.Editor().shapes(b):
        assert c.getAttr(s+".lineWidth") == 3.5 and c.getAttr(s+".overrideColor") == 13
    assert c.keyframe(b+".testAttr", q=True, valueChange=True) == [11]
    restored(b, old)
    assert [c.getAttr(s + ".ihi") for s in core.Editor().shapes(b)] == [2] + [0] * (len(box)-1)
    checks.append("replace_keeps_existing_shape_channel_box_setting")
    checks.append("replace_multi_shape_keep_animation")
    c.select(a)
    clip = read()
    c.select(b)
    old = verts(b)
    call("paste", shapes=clip)
    assert core.identical(read(), clip)
    restored(b, old)
    assert call("copy_color")["color"] == style
    checks.append("paste_true_size")
    for axis in "XYZ":
        c.select(a,b)
        src, old = verts(a), verts(b)
        call("mirror", axis=axis, space="world")
        same(verts(b), [[-v if i == axis else v for i, v in zip("XYZ", p)] for p in src])
        same(src, verts(a))
        restored(b, old)
        assert c.ls(sl=True, long=True) == [a,b]
    checks.append("mirror_world_nonuniform")
    c.select(b)
    old = read()
    call("mirror", axis="Y", space="self")
    same(read()[0]["points"], [[x,-y,z] for x,y,z in old[0]["points"]])
    checks.append("mirror_self")
    c.select(a, b)
    before = [verts(n) for n in (a,b)]
    call("scale", axis="XYZ", value=10)
    call("scale", axis="XYZ", value=-10)
    for n, old in zip((a,b), before):
        same(verts(n),old)
    call("rotate", axis="X", value=90)
    c.undo()
    for n, old in zip((a,b), before):
        same(verts(n),old)
    checks.append("batch_edit")
    c.select(clear=True)
    x = call("create", shapes=box, zero=False)["names"][0]
    c.setAttr(x+".translateX", 9)
    c.setAttr(x+".scale", -1, 3, .3)
    c.select(clear=True)
    extra = call("create", shapes=arrow, zero=False)["names"][0]
    c.setAttr(extra+".translateY", -3)
    c.setAttr(extra+".rotateZ", 45)
    c.select(x,extra,b)
    expected = verts(b)+verts(x)+verts(extra)
    bmat = c.xform(b,q=True,ws=True,matrix=True)
    call("merge")
    assert not c.objExists(x) and not c.objExists(extra)
    same(verts(b), expected)
    assert c.xform(b,q=True,ws=True,matrix=True) == bmat
    c.undo()
    assert c.objExists(x) and c.objExists(extra)
    same(verts(b)+verts(x)+verts(extra), expected)
    c.redo()
    same(verts(b), expected)
    checks.append("merge_all_shapes")
    c.select(b,a)
    last = c.undoInfo(q=True, undoName=True)
    call("merge", fail=True)
    assert c.undoInfo(q=True, undoName=True) == last
    checks.append("protected_merge")
    c.select(clear=True)
    live = c.circle()[0]
    old = verts(live)
    call("offset", axis="X", value=.5)
    same(verts(live), [[x+.5,y,z] for x,y,z in old])
    restored(live, old)
    c.select(a,live)
    last = c.undoInfo(q=True, undoName=True)
    call("replace", shapes=square, fail=True)
    assert c.undoInfo(q=True, undoName=True) == last
    checks.append("history")
    other = c.circle()[0]
    c.setAttr(other+".tx", 4)
    c.setAttr(other+".rz", 20)
    c.select(live, other)
    expected = verts(other)+verts(live)
    call("merge")
    same(verts(other), expected)
    assert all(c.listConnections(s+".create", type="makeNurbCircle") for s in core.Editor().shapes(other))
    c.undo()
    same(verts(other)+verts(live), expected)
    c.redo()
    same(verts(other), expected)
    checks.append("merge_live_generators")
    for unit, cm in (("m",100), ("mm",.1)):
        c.currentUnit(linear=unit)
        n = c.curve(d=1, pw=[(0,0,0,1), (1,0,0,.5), (1,2,1,.8)])
        c.select(n)
        shape = read()
        assert shape[0]["weights"] == [1,.5,.8]
        assert core.close(shape[0]["points"][1][0], cm)
        call("create", shapes=shape, radius=1.0)
        assert core.identical(read(), data.sized(shape, 1))
        c.select(n)
        call("offset", axis="Y", value=1)
        same([c.pointPosition(n+".cv[1]", local=True)], [[1, 1/cm, 0]])
    c.currentUnit(linear="cm")
    checks.append("rational_scene_units")
    c.select(clear=True)
    connected = call("create", shapes=arrow)["names"][0]
    driven = c.createNode("curveInfo", skipSelect=True)
    c.connectAttr(core.Editor().shapes(connected)[0]+".worldSpace[0]", driven+".inputCurve")
    c.select(a, connected)
    old = verts(a)
    last = c.undoInfo(q=True, undoName=True)
    call("rotate", fail=True, axis="Y", value=45)
    assert c.undoInfo(q=True, undoName=True) == last
    same(verts(a), old)
    checks.append("protect_driven_shape")
    c.select(a, b)
    before = [verts(n) for n in (a,b)]
    original = core.Editor.verify

    def broken(self, node, specs):
        original(self, node, specs)
        if node == b:
            raise RuntimeError("test rollback")

    core.Editor.verify = broken
    try:
        response = server.dispatch("controller_manager", operation="offset", axis="Z", value=2)
        assert not response["ok"] and "test rollback" in response["error"]
    finally:
        core.Editor.verify = original
    for n, old in zip((a,b), before):
        same(verts(n), old)
    checks.append("rollback")
    _drivers(c, call, ring, checks)
    return dict(ok=True, checks=checks, presets=len(docs))


def _drivers(c, call, ring, checks):
    from maya.api import OpenMaya as om
    from maya_actions import _controller_core as core

    def world(node):
        return core.Editor().path(node).inclusiveMatrix()

    def expect(node, expected):
        actual = world(node)
        assert actual.isEquivalent(expected, 1e-6), (node, list(actual), list(expected))

    def parent(node):
        return (c.listRelatives(node, parent=True, fullPath=True) or [""])[0]

    def create(mode, ctrl, grp=True, offset=True, fail=False):
        return call("create", fail=fail, create_options=dict(ctrl=ctrl, grp=grp, offset=offset),
                    driver=mode, **({"shapes": ring} if ctrl else {}))

    def clean(node):
        for attr in ("translate", "rotate", "scale"):
            value = 1 if attr == "scale" else 0
            assert all(abs(v-value) < 1e-6 for v in c.getAttr(node+"."+attr)[0]), (node, attr)

    for mode in ("none", "prs", "parent_scale", "matrix", "child"):
        for ctrl in (False, True):
            c.file(new=True, force=True)
            root = c.createNode("transform", name="original")
            c.setAttr(root+".translate", 2, 7, -3)
            c.setAttr(root+".rotate", 12, -16, 24)
            mesh = c.polyCube(name="box", constructionHistory=False)[0]
            curve = c.circle(name="path", constructionHistory=False)[0]
            follicle = c.createNode("transform", name="hair")
            c.createNode("follicle", parent=follicle, name="hairShape")
            joint = c.createNode("joint", name="wrist_JnT")
            c.setAttr(joint+".jointOrient", 20, -6, 33)
            nodes = [mesh, curve, follicle, joint]
            c.parent(nodes, root, relative=True)
            for i, n in enumerate(nodes):
                c.setAttr(n+".translate", 1+i, 2, -3)
                c.setAttr(n+".rotate", 20, 5, 3+i)
                c.setAttr(n+".scale", 1.2, 1.2, 1.2)
            shapes = [c.listRelatives(n, shapes=True, fullPath=True)[0] for n in nodes[:3]]
            c.select(shapes + [joint, mesh], replace=True)
            selection = c.ls(selection=True, long=True)
            before = [world(n) for n in nodes]
            names = create(mode, ctrl)["names"]
            assert len(names) == 4 and names == c.ls(sl=True, long=True), names
            for n, name, old in zip(nodes, names, before):
                base = (n if n != joint else "wrist") + "_ctrl" if ctrl else n
                expected = "|" + base + "_offset|" + base + "_grp" + ("|" + base if ctrl else "")
                assert name == expected, (name, expected)
                assert bool(core.Editor().shapes(name)) == ctrl
                clean(name)
                if ctrl:
                    clean(parent(name))
                expect(n, old)
                expect(name, old)
                assert parent(n) == (name if mode == "child" else "|original"), n
                if mode == "none":
                    assert not c.listConnections(n, type="constraint")
                if mode in ("prs", "parent_scale"):
                    for attr, typ in (("tx", "point"), ("rx", "orient"), ("sx", "scale")):
                        if mode == "parent_scale" and typ != "scale":
                            typ = "parent"
                        assert c.listConnections(n+"."+attr, s=True, d=False, type=typ+"Constraint"), (n, attr)
                if mode == "matrix":
                    assert c.listConnections(n+".offsetParentMatrix", s=True, d=False, type="multMatrix")
            c.undo()
            assert c.ls(sl=True, long=True) == selection
            assert not any(c.objExists(name) for name in names)
            for n, old in zip(nodes, before):
                assert parent(n) == "|original"
                expect(n, old)
            assert c.getAttr(joint+".jointOrient")[0] != (0, 0, 0)
            c.redo()
            for n, name, old in zip(nodes, names, before):
                expect(n, old)
                c.setAttr(name+".translate", 2, -1, 3)
                c.setAttr(name+".rotate", 17, 9, -24)
                c.setAttr(name+".scale", 1.5, 1.5, 1.5)
                expect(n, old if mode == "none" else world(name))
            assert not c.cycleCheck(all=True, list=True)
            checks.append(("ctrl_" if ctrl else "group_") + mode + "_mixed_shapes")

    for mode in ("none", "prs", "parent_scale", "matrix", "child"):
        c.file(new=True, force=True)
        arm = c.joint(name="arm_joint", p=(2, -2, 5))
        elbow = c.joint(name="elbow_jnt", p=(4, 1, 7))
        hand = c.joint(name="hand_JNT", p=(7, 3, 8))
        finger = c.joint(name="finger", p=(9, 2, 8))
        c.select(elbow)
        branch = c.joint(name="side_JOINT", p=(4, 7, 3))
        c.setAttr(arm+".jointOrient", 12, 23, 34)
        c.setAttr(elbow+".rotate", 13, -9, 21)
        c.setAttr(hand+".jointOrient", 36, -5, 27)
        nodes = [hand, branch, elbow, arm]
        before = [world(n) for n in nodes + [finger]]
        c.select(nodes)
        names = create(mode, False, grp=False)["names"]
        top = "|arm_joint_offset"
        mid = top + "|elbow_jnt_offset"
        assert names == [mid+"|hand_JNT_offset", mid+"|side_JOINT_offset", mid, top], names
        assert not c.objExists("finger_offset")
        for n, old in zip(nodes + [finger], before):
            expect(n, old)
        if mode == "child":
            for n, name in zip(nodes, names):
                clean(n)
                assert parent(n) == name and c.getAttr(n+".jointOrient")[0] == (0, 0, 0)
        else:
            assert parent(hand) == "|arm_joint|elbow_jnt"
        assert parent(finger).endswith("|hand_JNT")
        c.undo()
        assert not c.objExists(top) and parent(hand) == "|arm_joint|elbow_jnt"
        assert c.isConnected(arm+".scale", elbow+".inverseScale")
        for n, old in zip(nodes + [finger], before):
            expect(n, old)
        c.redo()
        c.setAttr(top+".tx", 12)
        for n, name, old in zip(nodes, names, before):
            expect(n, old if mode == "none" else world(name))
        assert not c.cycleCheck(all=True, list=True)
        checks.append("reverse_branch_" + mode)

    c.file(new=True, force=True)
    c.currentUnit(linear="m")
    root = c.createNode("transform", name="parent")
    source = c.createNode("transform", parent=root, name="source")
    c.setAttr(root+".r", 31, 12, -22)
    c.setAttr(root+".s", 2, .7, 1.2)
    c.setAttr(source+".rotatePivot", .02, -.07, .1)
    c.setAttr(source+".t", .5, -.2, .3)
    c.setAttr(source+".r", 17, 13, 27)
    initial = list(om.MEulerRotation(.1, .3, -.5).asMatrix())
    initial[12:15] = [21, -14, 9]
    c.setAttr(source+".offsetParentMatrix", *initial, type="matrix")
    old = world(source)
    c.select(source)
    name = create("matrix", True, grp=False, offset=False)["names"][0]
    rest = world(name)
    expect(source, old)
    c.setAttr(root+".t", 7, 8, 9)
    c.setAttr(name+".rx", 32)
    c.setAttr(name+".ty", .123)
    expect(source, old * rest.inverse() * world(name))
    assert not c.cycleCheck(all=True, list=True)
    c.currentUnit(linear="cm")
    checks.append("matrix_static_offset_pivot_units_parent_motion")

    c.file(new=True, force=True)
    c.select(c.polyCube()[0])
    from maya_bridge import server
    patch = server.dispatch("follicle_patch", axis="Z")["data"]
    hair = patch["follicle"]
    shape = c.listRelatives(hair, shapes=True, fullPath=True)[0]
    c.select(shape)
    old = world(hair)
    for mode in ("prs", "parent_scale", "child"):
        create(mode, False, fail=True)
        assert c.ls(sl=True, long=True) == [shape]
        assert c.isConnected(shape+".outTranslate", hair+".translate")
        assert c.isConnected(shape+".outRotate", hair+".rotate")
    name = create("matrix", False)["names"][0]
    rest = world(name)
    c.setAttr(name+".ty", 7)
    expect(hair, old * rest.inverse() * world(name))
    assert c.isConnected(shape+".outTranslate", hair+".translate")
    assert c.isConnected(shape+".outRotate", hair+".rotate")
    assert not c.cycleCheck(all=True, list=True)
    checks.append("live_follicle_matrix_preserves_connections")

    c.file(new=True, force=True)
    root = c.createNode("transform", name="root")
    pair = [c.createNode("transform", name=n, parent=root) for n in ("A", "B")]
    c.setAttr(pair[1]+".rz", lock=True)
    c.select(pair)
    c.flushUndo()
    for mode in ("prs", "parent_scale", "child"):
        warning = create(mode, True, fail=True)["warning"]
        assert "锁定" in warning and "rotateZ" in warning, warning
    create("none", False, grp=False, offset=False, fail=True)
    create("invalid", True, fail=True)
    assert c.undoInfo(q=True, undoQueueEmpty=True)
    assert not c.objExists("A_ctrl")
    c.setAttr(pair[1]+".rz", lock=False)
    c.setKeyframe(pair[1], attribute="rx", time=1, value=5)
    create("parent_scale", False, fail=True)
    assert not c.objExists("A_grp")
    assert c.keyframe(pair[1]+".rx", q=True, valueChange=True) == [5]
    c.select(pair[0])
    create("matrix", True)
    c.select(pair[0])
    create("matrix", True, fail=True)
    assert not c.objExists("A01_ctrl")
    c.select(clear=True)
    create("matrix", False, fail=True)
    checks.append("invalid_locked_keyed_existing_drivers_zero_write")

    c.file(new=True, force=True)
    c.namespace(add="rig")
    nodes = [c.createNode("joint", name="rig:wrist"+suffix)
             for suffix in ("_Jnt", "_joint", "_JOINT", "Jnt")]
    c.select(nodes)
    names = create("none", True, grp=False)["names"]
    for i, name in enumerate(names):
        base = "rig:wrist" + (f"{i:02d}" if i else "") + "_ctrl"
        assert name == "|" + base + "_offset|" + base, name
    c.select(nodes[0])
    assert create("none", False)["names"] == ["|rig:wrist_Jnt_offset|rig:wrist_Jnt_grp"]
    assert not c.listRelatives(nodes[0], parent=True)
    checks.append("namespace_suffix_and_group_only_naming")

    c.file(new=True, force=True)
    root = c.joint(name="root_joint", p=(1, 2, 3))
    tip = c.joint(name="tip_joint", p=(7, 5, 3))
    c.setAttr(root+".jointOrient", 24, -5, 17)
    c.select(root, tip)
    before = [world(root), world(tip)]
    original = core.Editor._apply_driver

    def interrupted(self, record, mode):
        original(self, record, mode)
        if record.target.endswith("|root_joint"):
            raise ValueError("test rollback")

    core.Editor._apply_driver = interrupted
    try:
        assert create("child", False, fail=True)["warning"] == "test rollback"
    finally:
        core.Editor._apply_driver = original
    assert c.ls(sl=True, long=True) == ["|root_joint", "|root_joint|tip_joint"]
    assert not c.objExists("root_joint_offset") and not c.objExists("tip_joint_grp")
    assert c.isConnected(root+".scale", tip+".inverseScale")
    expect(root, before[0])
    expect(tip, before[1])
    checks.append("child_batch_failure_rollback")

    c.setAttr(root+".scale", 2, 2, 2)
    c.select(root)
    before = [world(root), world(tip)]
    warning = create("child", False, fail=True)["warning"]
    assert "缩放补偿" in warning and not c.objExists("root_joint_grp")
    expect(tip, before[1])
    assert c.isConnected(root+".scale", tip+".inverseScale")
    c.select(tip, root)
    names = create("child", True)["names"]
    assert names[0] == names[1]+"|tip_ctrl_offset|tip_ctrl_grp|tip_ctrl"
    for n, old in zip((root, tip), before):
        clean(n)
        expect(n, old)
    c.undo()
    assert c.isConnected(root+".scale", tip+".inverseScale")
    for n, old in zip((root, tip), before):
        expect(n, old)
    checks.append("scaled_joint_preserve_unselected_compensation")
