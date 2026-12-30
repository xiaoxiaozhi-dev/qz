"""Run only in the isolated Maya batch process via tests/run_maya_native.py."""
import json
import math
import os


def run():
    from maya import cmds as c
    from maya.api import OpenMaya as om

    assert c.about(batch=True) and os.environ.get("QZ_NATIVE_TOKEN")
    from maya_bridge import server
    assert "follicle_patch" in server.reload_actions()
    c.file(new=True, force=True)
    c.currentUnit(linear="cm", angle="deg")
    c.undoInfo(state=True)
    checks = []

    def close(a, b):
        assert math.dist(a, b) < 1e-5, (a, b)

    def position(node):
        return c.xform(node, query=True, worldSpace=True, translation=True)

    def selected():
        return c.ls(selection=True, long=True, flatten=True) or []

    def dispatch(**options):
        response = server.dispatch("follicle_patch", **options)
        assert response["ok"], response
        return json.loads(json.dumps(response["data"], allow_nan=False))

    def corners(plane):
        return [c.pointPosition(f"{plane}.vtx[{i}]", world=True) for i in range(4)]

    def check_pair(plane, follicle, center, direction, size):
        assert c.polyEvaluate(plane, face=True) == 1 and c.polyEvaluate(plane, vertex=True) == 4
        points = corners(plane)
        for i, p in enumerate(points):
            close(sorted(math.dist(p, q) for j, q in enumerate(points) if i != j),
                  (size, size, size * math.sqrt(2)))
        close(position(plane), center)
        close(position(follicle), center)
        paths = om.MSelectionList()
        paths.add(plane)
        path = paths.getDagPath(0)
        path.extendToShape()
        close(om.MFnMesh(path).getPolygonNormal(0, om.MSpace.kWorld), direction)
        shape, = c.listRelatives(follicle, shapes=True, type="follicle", fullPath=True)
        assert c.getAttr(shape + ".parameterU") == c.getAttr(shape + ".parameterV") == 0.5
        assert c.isConnected(path.fullPathName() + ".outMesh", shape + ".inputMesh")
        assert c.isConnected(path.fullPathName() + ".worldMatrix[0]", shape + ".inputWorldMatrix")
        assert c.isConnected(shape + ".outRotate", follicle + ".rotate")
        assert c.isConnected(shape + ".outTranslate", follicle + ".translate")
        return shape

    def create(label, targets, center, direction, count, kind="component", mixed=False, **options):
        c.select(targets, replace=True)
        before = selected()
        previous = set(c.ls(type="follicle", long=True))
        data = dispatch(**options)
        each = options.get("mode") == "each"
        expected = count if each else 1
        assert data["count"] == expected and data["source_count"] == count, data
        assert data["source_type"] == kind and data["mixed"] == mixed, data
        children = c.listRelatives(data["group"], children=True, fullPath=True)
        follicles = selected()
        assert len(follicles) == expected and len(children) == expected * 2
        planes = [n for n in children if c.listRelatives(n, shapes=True, type="mesh")]
        assert len(planes) == expected and set(planes + follicles) == set(children)
        if expected == 1:
            assert planes == [data["patch"]] and follicles == [data["follicle"]]
        centers, normals = (center, direction) if each else ([center], [direction])
        assert len(centers) == len(normals) == expected
        added = {check_pair(p, f, point, normal, options.get("size", 1.0))
                 for p, f, point, normal in zip(planes, follicles, centers, normals)}
        assert set(c.ls(type="follicle", long=True)) == previous | added
        c.undo()
        assert not c.objExists(data["group"]) and selected() == before, (before, selected())
        assert set(c.ls(type="follicle", long=True)) == previous
        c.redo()
        assert selected() == follicles
        for p, f, point, normal in zip(planes, follicles, centers, normals):
            check_pair(p, f, point, normal, options.get("size", 1.0))
        checks.append(label)
        return data

    mesh = c.polyPlane(width=4, height=2, sx=2, sy=1, ch=False, cuv=0)[0]
    assert c.polyEvaluate(mesh, uvcoord=True) == 0
    c.move(3, 4, 6, mesh)
    up = (0, 1, 0)
    create("vertices_without_uv", mesh + ".vtx[0:1]", (2, 4, 7), up, 2)
    create("boundary_edges", mesh + ".e[0:1]", (1.5, 4, 6.5), up, 2)
    create("all_faces", mesh + ".f[*]", (3, 4, 6), up, 2)
    create("all_edges", mesh + ".e[*]", (3, 4, 6), up, 7)
    create("all_vertices", mesh + ".vtx[*]", (3, 4, 6), up, 6)
    create("mixed_components", [mesh + ".vtx[0]", mesh + ".e[0]", mesh + ".f[1]"],
           (7 / 3, 4, 20 / 3), up, 3)
    create("each_vertex", mesh + ".vtx[0:2]", [(1, 4, 7), (3, 4, 7), (5, 4, 7)],
           [up] * 3, 3, mode="each", size=2.35)
    create("each_edge_midpoint", mesh + ".e[0:1]", [(2, 4, 7), (1, 4, 6)],
           [(0, -1, 0)] * 2, 2, mode="each", reverse=True, size=0.25)
    cube = c.polyCube(width=2, height=2, depth=2, ch=False)[0]
    half = math.sqrt(0.5)
    create("two_face_edge", cube + ".e[0]", (0, -1, 1), (0, -half, half), 1)
    create("each_face_normal", cube + ".f[0:1]", [(0, 0, 1), (0, 1, 0)],
           [(0, 0, 1), up], 2, mode="each", size=1.2)
    c.setAttr(mesh + ".rz", 90)
    c.setAttr(mesh + ".sx", 2)
    create("rotated_face", mesh + ".f[0]", (3, 2, 6), (-1, 0, 0), 1)
    second = c.polyPlane(sx=1, sy=1, ch=False)[0]
    data = create("multiple_meshes", [mesh + ".f[0]", second + ".f[0]"],
                  (1.5, 1, 3), (-half, half, 0), 2)
    flipped = create("reverse_keeps_corners", [mesh + ".f[0]", second + ".f[0]"],
                     (1.5, 1, 3), (half, -half, 0), 2, reverse=True)
    for p in corners(data["patch"]):
        assert min(math.dist(p, q) for q in corners(flipped["patch"])) < 1e-5
    for axis, vector in zip("XYZ", [(1, 0, 0), up, (0, 0, 1)]):
        for reverse in (False, True):
            normal = tuple(-v if reverse else v for v in vector)
            create(f"world_{axis}_{reverse}", mesh + ".f[*]", (3, 4, 6), normal, 2,
                   axis=axis, reverse=reverse, size=0.65)
    c.move(12, 2, 1, mesh, relative=True)
    close(position(data["follicle"]), (1.5, 1, 3))
    c.move(0, 2, 3, data["patch"], relative=True, worldSpace=True)
    close(position(data["follicle"]), (1.5, 3, 6))
    c.move(0, 2, 0, data["group"], relative=True)
    close(position(data["follicle"]), (1.5, 5, 6))
    c.setAttr(data["group"] + ".rotate", 30, 60, 45)
    c.setAttr(data["group"] + ".scale", 1.5, 2, 0.5)
    close(position(data["follicle"]), position(data["patch"]))
    checks.append("independent_source_follows_plane_and_parent_once")

    joint = c.createNode("joint")
    c.setAttr(joint + ".jointOrientY", 90)
    c.setAttr(joint + ".translate", 1, 2, 3)
    create("joint_orient", joint, (1, 2, 3), (1, 0, 0), 1, "node")
    parent = c.createNode("transform")
    node = c.createNode("transform", parent=parent)
    c.setAttr(parent + ".rotateX", -90)
    c.setAttr(node + ".translate", 3, -3, 4)
    c.setAttr(node + ".scaleZ", 3)
    create("parented_transform", node, (3, 4, 3), up, 1, "node")
    create("mixed_node_priority", [mesh + ".vtx[0]", joint, node],
           (2, 3, 3), (half, half, 0), 2, "node", True)
    create("each_node_priority", [mesh + ".vtx[0]", joint, node],
           [(1, 2, 3), (3, 4, 3)], [(1, 0, 0), up], 2, "node", True, mode="each")
    create("each_node_negative_world_z", [joint, node], [(1, 2, 3), (3, 4, 3)],
           [(0, 0, -1)] * 2, 2, "node", mode="each", axis="Z", reverse=True, size=2.5)
    c.setAttr(parent + ".rotateX", 0)
    c.setAttr(node + ".rotateY", -90)
    create("cancelled_direction", [joint, node], (2, -0.5, 3.5), (0, 0, 1), 2, "node")
    for unit in ("m", "mm"):
        c.currentUnit(linear=unit, angle="rad")
        c.xform(joint, worldSpace=True, translation=(5, 2, 3))
        create("units_" + unit, joint, (5, 2, 3), (1, 0, 0), 1, "node", size=2.75)
    c.currentUnit(linear="cm", angle="deg")

    for target in (None, second + ".map[0]", "lambert1"):
        if target:
            c.select(target)
        else:
            c.select(clear=True)
        before = selected()
        c.flushUndo()
        result = dispatch()
        assert result["count"] == 0 and result["warning"]
        assert selected() == before and c.undoInfo(query=True, undoQueueEmpty=True)
    checks.append("unsupported_and_empty_zero_write")

    c.select(joint)
    c.flushUndo()
    for options in [dict(size=v) for v in (0, -1, True, "2", math.inf, math.nan)] + [
            dict(axis="W"), dict(mode="other"), dict(reverse="false")]:
        result = dispatch(**options)
        assert result["count"] == 0 and result["warning"]
        assert c.ls(selection=True) == [joint] and c.undoInfo(query=True, undoQueueEmpty=True)
    checks.append("invalid_options_zero_write")
    c.undoInfo(state=False)
    assert dispatch()["warning"]
    c.undoInfo(state=True)
    checks.append("undo_disabled")
    c.select(joint, node)
    before = selected()
    c.setAttr(joint + ".translateX", 12)
    nodes = set(c.ls(long=True))
    original = c.connectAttr

    rotations = 0

    def fail(*args, **kwargs):
        nonlocal rotations
        if args[0].endswith(".outRotate"):
            rotations += 1
            if rotations == 2:
                raise RuntimeError("injected connection failure")
        return original(*args, **kwargs)

    c.connectAttr = fail
    try:
        response = server.dispatch("follicle_patch", mode="each")
    finally:
        c.connectAttr = original
    assert not response["ok"] and "injected connection failure" in response["error"], response
    assert rotations == 2 and set(c.ls(long=True)) == nodes and selected() == before
    assert c.getAttr(joint + ".translateX") == 12
    c.undo()
    assert c.getAttr(joint + ".translateX") != 12
    checks.append("rollback_preserves_previous_undo")
    return {"ok": True, "checks": checks}
