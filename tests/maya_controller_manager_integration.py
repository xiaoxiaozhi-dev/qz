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
        call("create", shapes=doc["shapes"], zero=False)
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
    checks.append("joint_zero_undo")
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
    call("replace", shapes=box)
    assert c.ls(b, uuid=True) == uid and c.ls(shape, uuid=True) == shape_id
    assert core.identical(read(), data.sized(box, data.radius(before)))
    for s in core.Editor().shapes(b):
        assert c.getAttr(s+".lineWidth") == 3.5 and c.getAttr(s+".overrideColor") == 13
    assert c.keyframe(b+".testAttr", q=True, valueChange=True) == [11]
    restored(b, old)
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
    return dict(ok=True, checks=checks, presets=len(docs))
