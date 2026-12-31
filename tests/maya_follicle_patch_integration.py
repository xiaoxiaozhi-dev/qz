"""Run only in the isolated Maya batch process via tests/run_maya_native.py."""
import json
import math
import os


def run():
    from maya import cmds as c
    from maya.api import OpenMaya as om

    assert c.about(batch=True) and os.environ.get("QZ_NATIVE_TOKEN")
    from maya_bridge import server
    assert {"follicle_patch", "follicle_patch_up_axis"} <= set(server.reload_actions())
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
        assert c.getAttr(follicle + ".visibility") and not c.getAttr(shape + ".visibility")
        assert c.getAttr(shape + ".isHistoricallyInteresting") == 0
        assert c.getAttr(shape + ".parameterU") == c.getAttr(shape + ".parameterV") == 0.5
        assert c.isConnected(path.fullPathName() + ".outMesh", shape + ".inputMesh")
        assert c.isConnected(path.fullPathName() + ".worldMatrix[0]", shape + ".inputWorldMatrix")
        assert c.isConnected(shape + ".outRotate", follicle + ".rotate")
        assert c.isConnected(shape + ".outTranslate", follicle + ".translate")
        return shape

    def create(label, targets, center, direction, count, kind="component", mixed=False,
               expected_up=None, **options):
        c.select(targets, replace=True)
        before = selected()
        previous = set(c.ls(type="follicle", long=True))
        previous_nodes = set(c.ls(type="transform", long=True))
        data = dispatch(**options)
        each = options.get("mode") == "each"
        expected = count if each else 1
        assert data["count"] == expected and data["source_count"] == count, data
        assert data["source_type"] == kind and data["mixed"] == mixed, data
        info = data["orientation"]
        assert info["up_axis"] == options.get("up_axis", "Y")
        assert info["topology"] == options.get("topology", True)
        assert 0 <= info["aligned"] <= expected
        assert ("angle" in info) == (expected == 1 and info["aligned"] == 1)
        if kind == "node" or not info["topology"]:
            assert info["aligned"] == 0
        children = [n for n in c.listRelatives(data["group"], children=True, fullPath=True)
                    if n not in previous_nodes]
        assert data["appended"] == (c.ls(data["group"], long=True)[0] in previous_nodes)
        follicles = selected()
        assert len(follicles) == expected and len(children) == expected * 2
        planes = [n for n in children if c.listRelatives(n, shapes=True, type="mesh")]
        assert len(planes) == expected and set(planes + follicles) == set(children)
        if expected == 1:
            assert planes == [data["patch"]] and follicles == [data["follicle"]]
        centers, normals = (center, direction) if each else ([center], [direction])
        assert len(centers) == len(normals) == expected

        def check_frames():
            if expected_up is None:
                return
            verticals = expected_up if each else [expected_up]
            assert len(verticals) == expected
            for p, y, z in zip(planes, verticals, normals):
                matrix = c.xform(p, query=True, worldSpace=True, matrix=True)
                close(matrix[:3], om.MVector(y) ^ om.MVector(z))
                close(matrix[4:7], y)
                close(matrix[8:11], z)

        check_frames()
        added = {check_pair(p, f, point, normal, options.get("size", 1.0))
                 for p, f, point, normal in zip(planes, follicles, centers, normals)}
        assert set(c.ls(type="follicle", long=True)) == previous | added
        c.undo()
        assert set(c.ls(type="transform", long=True)) == previous_nodes and selected() == before, (before, selected())
        assert set(c.ls(type="follicle", long=True)) == previous
        c.redo()
        assert selected() == follicles
        check_frames()
        for p, f, point, normal in zip(planes, follicles, centers, normals):
            check_pair(p, f, point, normal, options.get("size", 1.0))
        checks.append(label)
        return data

    mesh = c.polyPlane(width=4, height=2, sx=2, sy=1, ch=False, cuv=0)[0]
    assert c.polyEvaluate(mesh, uvcoord=True) == 0
    c.move(3, 4, 6, mesh)
    original_axis = c.upAxis(query=True, axis=True)
    try:
        for axis in ("y", "z"):
            c.upAxis(axis=axis)
            c.select(mesh + ".vtx[0:1]")
            c.flushUndo()
            before = selected(), set(c.ls(long=True)), c.file(query=True, modified=True)
            response = server.dispatch("follicle_patch_up_axis")
            assert response == {"ok": True, "data": {"up_axis": axis.upper()}}, response
            assert c.upAxis(query=True, axis=True) == axis
            assert (selected(), set(c.ls(long=True)), c.file(query=True, modified=True)) == before
            assert c.undoInfo(query=True, undoQueueEmpty=True)
            checks.append("read_only_up_axis_" + axis)
    finally:
        c.upAxis(axis=original_axis)

    def check_names(data, group, bases):
        assert data["group"].lstrip("|") == group, data
        expected = []
        for base in bases:
            for suffix, kind in (("_patch", "mesh"), ("_follicle", "follicle")):
                leaf = base + suffix
                path = f"|{group}|{leaf}"
                expected.append(path)
                shape, = c.listRelatives(path, shapes=True, fullPath=True)
                assert shape == path + "|" + leaf + "Shape", shape
                assert c.nodeType(shape) == kind
        assert c.listRelatives(group, children=True, fullPath=True)[-len(expected):] == expected
        assert selected() == expected[1::2]

    up = (0, 1, 0)
    default = create("vertices_without_uv", mesh + ".vtx[0:1]", (2, 4, 7), up, 2)
    check_names(default, "sec_grp", ["sec"])
    reserved = c.createNode("transform", name="sec01_follicleShape", skipSelect=True)
    blank = create("blank_name_skips_occupied_serial", mesh + ".f[*]", (3, 4, 6), up, 2, name="  ")
    check_names(blank, "sec_grp", ["sec02"])
    assert c.objExists(reserved)

    region = mesh + ".vtx[0:2]"
    positions = [(1, 4, 7), (3, 4, 7), (5, 4, 7)]
    whole = create("named_whole", region, positions[1], up, 3, name=" L_brow ")
    check_names(whole, "L_brow_grp", ["L_brow"])
    again = create("named_whole_increment", region, positions[1], up, 3, name="L_brow")
    check_names(again, "L_brow_grp", ["L_brow01"])
    first = create("named_batch", region, positions, [up] * 3, 3, name="R_brow", mode="each")
    check_names(first, "R_brow_grp", ["R_brow01", "R_brow02", "R_brow03"])
    more = create("named_batch_continue", region, positions, [up] * 3, 3, name="R_brow", mode="each")
    check_names(more, "R_brow_grp", ["R_brow04", "R_brow05", "R_brow06"])
    occupied = ["jaw_grp", "jaw01_patch", "jaw02_follicle", "jaw03_patchShape", "jaw04_follicleShape"]
    for leaf in occupied:
        c.createNode("transform", name=leaf, parent=mesh, skipSelect=True)
    unique = create("collision_on_any_leaf", region, positions[1], up, 3, name="jaw")
    check_names(unique, "jaw05_grp", ["jaw05"])
    assert all(c.objExists(f"|{mesh}|{leaf}") for leaf in occupied)
    c.namespace(add="character")
    c.namespace(set=":character")
    try:
        batch = create("blank_batch_defaults_to_sec", region, positions, [up] * 3, 3, mode="each", name="")
        check_names(batch, "character:sec_grp", ["character:sec01", "character:sec02", "character:sec03"])
        more = create("explicit_sec_continues_blank_batch", region, positions, [up] * 3, 3,
                      mode="each", name="sec")
        check_names(more, "character:sec_grp", ["character:sec04", "character:sec05", "character:sec06"])
        c.createNode("transform", name="L_brow02_patchShape", skipSelect=True)
        scoped = create("named_batch_current_namespace", region, positions, [up] * 3, 3,
                        name="L_brow", mode="each")
        check_names(scoped, "character:L_brow_grp", ["character:L_brow01", "character:L_brow03",
                                                     "character:L_brow04"])
    finally:
        c.namespace(set=":")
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
    create("joint_orient", joint, (1, 2, 3), (1, 0, 0), 1, "node", expected_up=up)
    parent = c.createNode("transform")
    node = c.createNode("transform", parent=parent)
    c.setAttr(parent + ".rotateX", -90)
    c.setAttr(node + ".translate", 3, -3, 4)
    c.setAttr(node + ".scaleZ", 3)
    create("parented_transform", node, (3, 4, 3), up, 1, "node", expected_up=(0, 0, 1))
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

    # A rotated grid distinguishes world up from topology and from the old +Z rotation.
    grid = c.polyPlane(width=4, height=4, sx=2, sy=2, axis=(0, 0, 1), ch=False, cuv=0)[0]
    c.setAttr(grid + ".rotateZ", 30)
    c.setAttr(grid + ".scaleX", 3)
    origin, front = (0, 0, 0), (0, 0, 1)
    along_x, along_y = (math.sqrt(3) / 2, 0.5, 0), (-0.5, math.sqrt(3) / 2, 0)
    vertex = grid + ".vtx[4]"
    create("single_vertex_topology_y", vertex, origin, front, 1, expected_up=along_y)
    create("single_vertex_topology_x", vertex, origin, front, 1, up_axis="X", expected_up=along_x)
    create("single_vertex_world_y", vertex, origin, front, 1, topology=False, expected_up=up)
    create("each_vertex_world_x", vertex, [origin], [front], 1, mode="each", topology=False,
           up_axis="X", expected_up=[(1, 0, 0)])
    pole = create("parallel_world_up_fallback", vertex, origin, front, 1, topology=False,
                  up_axis="Z", expected_up=up)
    assert pole["orientation"]["alternate"] == "Y"
    create("rotated_faces_whole", grid + ".f[*]", origin, front, 4, expected_up=along_y)
    reverse = create("rotated_reverse", grid + ".f[*]", origin, (0, 0, -1), 4, reverse=True,
                     expected_up=tuple(-v for v in along_y))
    assert abs(reverse["orientation"]["angle"] - 30) < 1e-5
    horizontal = c.polyListComponentConversion([grid + ".vtx[3]", vertex],
                                               fromVertex=True, toEdge=True, internal=True)
    middle = tuple(v * 0.5 for v in c.pointPosition(grid + ".vtx[3]", world=True))
    create("explicit_edge_wins_over_up", horizontal, middle, front, 1, expected_up=along_x)
    c.setAttr(grid + ".rotateZ", 0)
    fallback = create("edge_parallel_to_fixed_normal", horizontal, (-3, 0, 0), (1, 0, 0), 1,
                      axis="X", expected_up=up)
    assert fallback["orientation"]["aligned"] == 0

    sphere = c.polySphere(sx=20, sy=20, axis=up, ch=False)[0]
    equator = max(c.ls(sphere + ".vtx[*]", flatten=True), key=lambda v: c.pointPosition(v, world=True)[2])
    shape = c.listRelatives(sphere, shapes=True, fullPath=True)[0]
    fn = om.MFnMesh(om.MSelectionList().add(shape).getDagPath(0))
    for tilt in (0, 30):
        c.setAttr(sphere + ".rotateZ", tilt)
        point = om.MVector()
        ids = fn.getPolygonVertices(184)
        for i in ids:
            point += om.MVector(fn.getPoint(i, om.MSpace.kWorld))
        normal = fn.getPolygonNormal(184, om.MSpace.kWorld)
        for kind, target, center, direction in (("vertex", equator, front, front),
                                                ("face", sphere + ".f[184]", point / len(ids), normal)):
            results = []
            for enabled in (False, True):
                d = create(f"sphere_{kind}_{tilt}_topology_{enabled}", target, center, direction,
                           1, topology=enabled, size=0.5)
                assert d["orientation"]["aligned"] == int(enabled)
                results.append(d)
            measured = []
            for key in ("patch", "follicle"):
                a, b = [om.MVector(c.xform(d[key], query=True, worldSpace=True, matrix=True)[4:7])
                        for d in results]
                measured.append(math.degrees(a.angle(b)))
            assert max(abs(a - results[1]["orientation"]["angle"]) for a in measured) < 1e-4
            assert all(abs(a - tilt) < (0.5 if tilt else 0.001) for a in measured), measured
    create("tilted_sphere_single_vertex", equator, front, front, 1, expected_up=along_y)

    def quads(points, faces):
        obj = om.MFnMesh().create([om.MPoint(*p) for p in points], [4] * len(faces),
                                  [v for face in faces for v in face])
        return om.MFnDagNode(obj).fullPathName()

    # The shared slanted edge must have the same weight as either outside edge.
    angles = [math.radians(a) for a in (0, 6, 24)]
    offsets = [math.tan(a) for a in angles]
    strip = quads([(2*i, 0, 0) for i in range(3)] + [(2*i+t, 1, 0) for i, t in enumerate(offsets)],
                  [(0, 1, 4, 3), (1, 2, 5, 4)])
    avg = om.MVector(sum(map(math.sin, angles)), sum(map(math.cos, angles)), 0).normal()
    create("whole_unique_edge_average", strip + ".f[*]",
           (2 + (2 * offsets[1] + offsets[2]) / 8, 0.5, 0), front, 2, expected_up=avg)

    # A complete ring requires consistent signs even where world Y becomes tangent
    # to the loop in the opposite direction, or parallel to the surface normal.
    n = 16
    step = 2 * math.pi / n
    ring = [i * step for i in range(n)]
    sides = [(2*i, (2*i+2) % (2*n), (2*i+3) % (2*n), 2*i+1) for i in range(n)]
    cylinder = quads([(math.cos(a-step/2), math.sin(a-step/2), h) for a in ring for h in (-1, 1)], sides)
    radial = [(math.cos(a), math.sin(a), 0) for a in ring]
    tangent = [(-math.sin(a), math.cos(a), 0) for a in ring]
    centers = [tuple(v * math.cos(step/2) for v in r) for r in radial]
    create("transport_through_both_poles", cylinder + ".f[*]", centers, radial, n,
           mode="each", expected_up=tangent)
    create("disconnected_faces_reseed", [cylinder + ".f[0]", cylinder + ".f[8]"],
           [centers[0], centers[8]], [radial[0], radial[8]], 2, mode="each", expected_up=[up, up])
    create("oblique_projection", cylinder + ".f[1]", centers[1], radial[1], 1,
           topology=False, expected_up=tangent[1])
    flat = quads([(r*math.cos(a-step/2), r*math.sin(a-step/2), 0) for a in ring for r in (2, 4)],
                 [tuple(reversed(side)) for side in sides])
    create("continuous_flat_face_loop", flat + ".f[*]", [tuple(3*v for v in p) for p in centers],
           [front] * n, n, mode="each", expected_up=tangent)
    outer = [flat + f".vtx[{i*2+1}]" for i in range(n)]
    create("continuous_vertex_loop", outer,
           [(4*math.cos(a-step/2), 4*math.sin(a-step/2), 0) for a in ring], [front] * n, n,
           mode="each", expected_up=[(-math.sin(a-step/2), math.cos(a-step/2), 0) for a in ring])
    perimeter = c.polyListComponentConversion(outer, fromVertex=True, toEdge=True, internal=True)
    create("continuous_selected_edges", perimeter, [tuple(4*v for v in p) for p in centers],
           [front] * n, n, mode="each", expected_up=tangent)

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
            dict(axis="W"), dict(mode="other"), dict(reverse="false"),
            dict(up_axis="normal"), dict(up_axis=[]), dict(topology="false"), dict(topology=1),
            dict(name=None), dict(name="1brow"), dict(name="a|b"), dict(name="L.brow"),
            dict(name="a:b"), dict(name="brow#"), dict(name="two words")]:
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
        response = server.dispatch("follicle_patch", mode="each", name="L_brow")
    finally:
        c.connectAttr = original
    assert not response["ok"] and "injected connection failure" in response["error"], response
    assert rotations == 2 and set(c.ls(long=True)) == nodes and selected() == before
    assert c.getAttr(joint + ".translateX") == 12
    c.undo()
    assert c.getAttr(joint + ".translateX") != 12
    checks.append("rollback_preserves_previous_undo")
    return {"ok": True, "checks": checks}
