"""Native Maya tests run with tests/run_maya_native.py in an isolated process."""
from math import cos, dist, pi, sin
from unittest.mock import patch

from maya import cmds
from maya.api import OpenMaya as om

from maya_actions.local_mirror import _split_at_self_matches, local_mirror
from maya_bridge import ACTIONS
from maya_bridge.server import dispatch


def _shape(mesh):
    return cmds.listRelatives(mesh, shapes=True, noIntermediate=True, fullPath=True)[0]


def _mesh_fn(mesh):
    selection = om.MSelectionList()
    selection.add(_shape(mesh))
    return om.MFnMesh(selection.getDagPath(0))


def _mesh(name, points, faces):
    node = om.MFnMesh().create([om.MPoint(*p) for p in points], list(map(len, faces)),
                               [v for face in faces for v in face])
    return cmds.rename(om.MFnDagNode(node).fullPathName(), name)


def _points(mesh):
    return [tuple(p)[:3] for p in _mesh_fn(mesh).getPoints(om.MSpace.kWorld)]


def _metadata(mesh):
    fn = _mesh_fn(mesh)
    colors = {name: [tuple(c) for c in fn.getColors(name)] for name in fn.getColorSetNames()}
    uvs = {name: (tuple(map(list, fn.getUVs(name))), tuple(map(list, fn.getAssignedUVs(name))))
           for name in fn.getUVSetNames()}
    return (tuple(map(list, fn.getVertices())), fn.currentUVSetName(), uvs, colors,
            cmds.listHistory(mesh))


def _approx(actual, expected):
    assert len(actual) == len(expected), (actual, expected)
    assert all(dist(a, b) < 2e-5 for a, b in zip(actual, expected)), (actual, expected)


def _reflect(point, axis=0):
    return tuple(-p if i == axis else p for i, p in enumerate(point))


def _select(*names):
    cmds.select(names, replace=True)
    return cmds.ls(selection=True, long=True)


def _reject(fragment, **params):
    try:
        local_mirror(**params)
    except (ValueError, RuntimeError) as exc:
        assert fragment in str(exc), (fragment, str(exc))
        return
    raise AssertionError("Expected rejection: " + fragment)


def _new_scene():
    cmds.file(new=True, force=True)
    cmds.undoInfo(state=True)


def _whole_and_face_selection():
    _new_scene()
    # Two quads share an edge on the plane. A third quad is outside the face selection.
    mesh = _mesh("sheet", [(0, 0, 0), (0, 2, 0), (1, 0, 0), (1.5, 2, 0),
                           (-2, 0, 0), (-2, 2, 0), (-3, 0, 0), (-3, 2, 0)],
                 [(0, 2, 3, 1), (0, 1, 5, 4), (4, 5, 7, 6)])
    cmds.polyColorSet(mesh, create=True, colorSet="mirrorTestColors")
    cmds.polyColorPerVertex(mesh + ".vtx[4]", rgb=(.2, .4, .6))
    selection = _select(mesh + ".f[1]", mesh + ".f[0]")
    before, metadata = _points(mesh), _metadata(mesh)
    want = before[:4] + [_reflect(before[2]), _reflect(before[3])] + before[6:]
    response = dispatch("local_mirror", mode="topology")
    assert response["ok"], response
    result = response["data"]
    assert result["changed_vertices"] == 2, result
    _approx(_points(mesh), want)
    assert _metadata(mesh) == metadata
    assert cmds.ls(selection=True, long=True) == selection
    cmds.undo()
    assert _points(mesh) == before and cmds.ls(selection=True, long=True) == selection
    cmds.redo()
    _approx(_points(mesh), want)
    assert _metadata(mesh) == metadata
    selection = _select(mesh)
    assert local_mirror()["target_vertices"] == 4
    assert cmds.ls(selection=True, long=True) == selection


def _axes_and_reuse():
    for axis, direction in enumerate(("positive_to_negative", "negative_to_positive",
                                      "positive_to_negative")):
        _new_scene()
        src = _mesh("source", [(1, 0, 0), (1, 4, 0), (1, 1, 3)], [(0, 1, 2)])
        dst = _mesh("target", [(-1, 0, 0), (-1, 2, 0), (-1, 4, 0), (-1, 2, 3)],
                    [(0, 1, 2, 3)])
        if axis == 1:
            cmds.rotate(0, 0, -90, src, dst)
        elif axis == 2:
            cmds.rotate(0, -90, 0, src, dst)
        cmds.setAttr(dst + ".scale", -1.2, .7, 1.5, type="double3")
        shift = [0, 0, 0]
        shift[axis] = 8 if axis == 1 else -8
        cmds.setAttr(dst + ".translate", *shift, type="double3")
        group = cmds.group(dst, name="targetParent")
        cmds.setAttr(group + ".rotate", 2, 4, 6, type="double3")
        before_source = _points(src)
        reflected = [_reflect(p, axis) for p in before_source]
        # Keep the true partners closer than a self match on the transformed mesh.
        for v, owner in enumerate((0, 1, 2, 0)):
            position = tuple(p + (.035 if j == axis else .017 * (v + 1))
                             for j, p in enumerate(reflected[owner]))
            cmds.xform(f"{dst}.vtx[{v}]", worldSpace=True, translation=position)
        before_target = _points(dst)
        expected = [min(reflected, key=lambda p: dist(p, q)) for q in before_target]
        for order in ((dst, src), (src, dst)):
            selection = _select(*order)
            result = local_mirror(axis="XYZ"[axis], direction=direction)
            assert result["changed_vertices"] == 4 and result["reused"] > 0, result
            _approx(_points(dst), expected)
            assert _points(src) == before_source
            assert cmds.ls(selection=True, long=True) == selection
            cmds.undo()
            assert _points(dst) == before_target


def _assign_uvs(mesh, coords, faces):
    fn = _mesh_fn(mesh)
    fn.clearUVs()
    fn.setUVs([p.real for p in coords], [p.imag for p in coords])
    fn.assignUVs(list(map(len, faces)), [v for face in faces for v in face])


def _permuted_meshes():
    points = [(1, 0, 0), (1, 3, 0), (1.2, 4, 2), (2, 1, 4), (1.5, -2, 1)]
    faces = [(0, 1, 2, 3), (0, 3, 4)]
    perm = [3, 1, 4, 0, 2]
    target_faces = [tuple(perm.index(v) for v in face[::-1]) for face in faces[::-1]]
    source = _mesh("source", points, faces)
    want = [_reflect(points[v]) for v in perm]
    target = _mesh("target", [(x - .3, y + .2, z) for x, y, z in want], target_faces)
    return source, target, want, faces, target_faces, perm


def _topology_and_uv():
    _new_scene()
    source, target, want, faces, target_faces, perm = _permuted_meshes()
    _select(target, source)
    assert local_mirror(mode="topology")["changed_vertices"] == 5
    _approx(_points(target), want)
    cmds.undo()
    uv = [0j, 2 + .2j, 3 + 1.9j, .5 + 2.2j, -1 + .9j]
    _assign_uvs(source, uv, faces)
    for align in (lambda v: v, lambda v: 5 - 3j + (1.2 + .6j) * v,
                  lambda v: 2 + 6j + (.2 + 2j) * v.conjugate()):
        _assign_uvs(target, [align(uv[v]) for v in perm], target_faces)
        before = _metadata(source), _metadata(target)
        assert local_mirror(mode="uv")["changed_vertices"] == 5
        _approx(_points(target), want)
        assert (_metadata(source), _metadata(target)) == before
        cmds.undo()
    _assign_uvs(target, [uv[v] + (0.2j if v == 2 else 0) for v in perm], target_faces)
    before = _points(target)
    _reject("UV", mode="uv")
    assert _points(target) == before

    # Same-position corners from independent vertices are still separate.
    coincident = uv[:]
    coincident[4] = coincident[2]
    _assign_uvs(source, coincident, faces)
    _assign_uvs(target, [coincident[v] for v in perm], target_faces)
    assert local_mirror(mode="uv")["changed_vertices"] == 5
    _approx(_points(target), want)
    cmds.undo()

    # Seams split the two faces even when their shared-edge UVs overlap numerically.
    src_ids = [(0, 1, 2, 3), (5, 6, 4)]
    dst_ids = [tuple(ids[::-1]) for ids in src_ids[::-1]]
    seam_coords = uv + [uv[0], uv[3]]
    _assign_uvs(source, seam_coords, src_ids)
    _assign_uvs(target, seam_coords, dst_ids)
    assert local_mirror(mode="uv")["changed_vertices"] == 5
    _approx(_points(target), want)
    cmds.undo()
    independent_islands = [p if i < 4 else 10 + 2j - 3j * p for i, p in enumerate(seam_coords)]
    _assign_uvs(target, independent_islands, dst_ids)
    metadata = _metadata(target)
    assert local_mirror(mode="uv")["changed_vertices"] == 5
    _approx(_points(target), want)
    assert _metadata(target) == metadata
    cmds.undo()
    _assign_uvs(target, [uv[v] for v in perm], target_faces)
    _reject("接缝", mode="uv")
    assert _points(target) == before


def _vertex_edge_and_uv_selection():
    _new_scene()
    source, target, want, _, _, perm = _permuted_meshes()
    uv = [0j, 2 + .2j, 3 + 1.9j, .5 + 2.2j, -1 + .9j]
    uv_faces = [(0, 1, 2, 3), (5, 6, 4)]
    _assign_uvs(source, uv + [uv[0], uv[3]], uv_faces)
    _assign_uvs(target, uv + [uv[0], uv[3]], [tuple(row[::-1]) for row in reversed(uv_faces)])
    src_points, dst_points = _points(source), _points(target)
    metadata = _metadata(source), _metadata(target)

    def edge(mesh, a, b):
        fn = _mesh_fn(mesh)
        i = next(i for i in range(fn.numEdges) if set(fn.getEdgeVertices(i)) == {a, b})
        return f"{mesh}.e[{i}]"

    def verify(selection, mode, desired, source_count):
        selected = _select(*selection)
        result = local_mirror(mode=mode)
        assert (result["source_vertices"], result["target_vertices"], result["changed_vertices"]) == (
            source_count, len(desired), len(desired)), result
        after = _points(target)
        _approx(after, [desired.get(i, p) for i, p in enumerate(dst_points)])
        assert all(after[i] == p for i, p in enumerate(dst_points) if i not in desired)
        assert _points(source) == src_points and (_metadata(source), _metadata(target)) == metadata
        assert cmds.ls(selection=True, long=True) == selected
        cmds.undo()
        assert _points(target) == dst_points
        assert cmds.ls(selection=True, long=True) == selected
        cmds.redo()
        _approx(_points(target), after)
        assert cmds.ls(selection=True, long=True) == selected
        cmds.undo()
        assert _points(target) == dst_points

    dst0 = perm.index(0)
    verify((source + ".vtx[0]", f"{target}.vtx[{dst0}]"), "nearest", {dst0: want[dst0]}, 1)
    dst_edge = {perm.index(v) for v in (1, 2)}
    verify((edge(target, *dst_edge), edge(source, 1, 2)), "nearest", {i: want[i] for i in dst_edge}, 2)

    # UV 0 and 5 are separate face corners of the same source vertex.
    uv_targets = {perm.index(0), perm.index(4)}
    verify((source + ".map[0]", source + ".map[5]", target + ".map[0]", target + ".map[4]"),
           "nearest", {i: _reflect(src_points[0]) for i in uv_targets}, 1)

    # Mixed face, edge and vertex input covers the whole topology, with overlap.
    verify((source + ".f[0]", edge(source, 0, 4), source + ".vtx[0]", target + ".vtx[0:4]"),
           "topology", dict(enumerate(want)), 5)
    quad_targets = {perm.index(v) for v in (0, 1, 2, 3)}
    verify((target + ".map[0:3]", source + ".map[0:3]"),
           "uv", {i: want[i] for i in quad_targets}, 4)

    _select(edge(target, *dst_edge), edge(source, 1, 2))
    _reject("完整的面", mode="topology")
    _reject("完整的面", mode="uv")
    assert _points(target) == dst_points


def _garment(with_center, narrow=False, distorted_uv=False, subdivide=False, far=False,
             extra_uv_face=False):
    _new_scene()
    rows = (0., 1.7, 4.1, 7.2)
    positive, negative = (2e-5, -3e-5) if narrow else (.7, -.72)
    if far:
        negative = -24.
    points, uv = [], []
    for j, y in enumerate(rows):
        points.append((positive * (1. + .1*j), y, .08*j))
        uv.append(complex(0, y))
        if with_center:
            points.append(((-1 if j % 2 == 0 else 1) * (j + 1) * 1e-5, y, .23*j))
            uv.append(complex(.5, y))
        points.append((negative * (1. + .1*j), y + .008, .08*j - .004))
        uv.append(complex(1, y))
    if distorted_uv:
        uv[-1] += .23j
    columns = 3 if with_center else 2
    faces = [(i, i + 1, i + columns + 1, i + columns)
             for i in range(len(points) - columns) if i % columns != columns - 1]
    if subdivide:
        face = faces.pop(0)
        middle = len(points)
        points.append(tuple(sum(points[v][i] for v in face) / 4 for i in range(3)))
        uv.append(sum(uv[v] for v in face) / 4)
        faces.extend((face[i - 1], v, middle) for i, v in enumerate(face))
    uv_faces = faces[:]
    if extra_uv_face:
        # The face's vertices are in the selected band, but its UV corners are not.
        faces.append((3, 1, 0))
        uv_faces.append(tuple(range(len(uv), len(uv) + 3)))
        uv.extend((7j, 1 + 8j, 8j))
    mesh = _mesh("continuousGarment", points, faces)
    _assign_uvs(mesh, uv, uv_faces)
    return mesh, columns


def _continuous_garments():
    for with_center in (True, False):
        for mode in (("nearest", "topology", "uv") if with_center else ("nearest",)):
            for direction in ("positive_to_negative", "negative_to_positive"):
                mesh, columns = _garment(with_center)
                face_count = _mesh_fn(mesh).numPolygons
                selection = _select(*[f"{mesh}.f[{i}]" for i in reversed(range(face_count))])
                before, metadata = _points(mesh), _metadata(mesh)
                side = 0 if direction == "positive_to_negative" else columns - 1
                want = before[:]
                for i in range(0, len(before), columns):
                    want[i + columns - 1 - side] = _reflect(before[i + side])
                result = local_mirror(mode=mode, direction=direction, center=False)
                assert result["source_vertices"] == result["target_vertices"] == 4, result
                assert result["changed_vertices"] == 4, result
                after = _points(mesh)
                _approx(after, want)
                if with_center:
                    assert after[1::columns] == before[1::columns]
                assert cmds.ls(selection=True, long=True) == selection and _metadata(mesh) == metadata
                cmds.undo()
                assert _points(mesh) == before
                cmds.redo()
                _approx(_points(mesh), want)
                assert _metadata(mesh) == metadata
                cmds.undo()
                if with_center:
                    for i in range(1, len(want), columns):
                        want[i] = (0., *before[i][1:])
                    result = local_mirror(mode=mode, direction=direction)
                    assert result["center_vertices"] == result["centered_vertices"] == 4, result
                    after = _points(mesh)
                    _approx(after, want)
                    assert all(after[i] == want[i] for i in range(1, len(want), columns))
                    cmds.undo()
                    assert _points(mesh) == before

    mesh, _ = _garment(False, narrow=True)
    _select(mesh)
    before, info = _points(mesh), _metadata(mesh)
    # These are actual side points, but every reflected point is closest to
    # itself. The Maya rule uses those self matches in all three modes.
    for mode in ("nearest", "topology", "uv"):
        unchanged = local_mirror(mode=mode, center=False)
        assert unchanged["center_vertices"] == 8 and unchanged["changed_vertices"] == 0, unchanged
        assert _points(mesh) == before
        result = local_mirror(mode=mode)
        assert result["center_vertices"] == result["centered_vertices"] == result["changed_vertices"] == 8
        assert _points(mesh) == [(0., *p[1:]) for p in before]
        assert _metadata(mesh) == info
        cmds.undo()
        assert _points(mesh) == before

    mesh, _ = _garment(True, distorted_uv=True)
    _select(mesh)
    before, metadata = _points(mesh), _metadata(mesh)
    undo_name = cmds.undoInfo(query=True, undoName=True)
    _reject("UV", mode="uv")
    assert (_points(mesh), _metadata(mesh), cmds.undoInfo(query=True, undoName=True)) == (
        before, metadata, undo_name)


def _continuous_strict_large_displacement():
    for mode in ("topology", "uv"):
        mesh, columns = _garment(True, far=True)
        selection = _select(mesh)
        before, metadata = _points(mesh), _metadata(mesh)
        for side, direction in ((0, "positive_to_negative"), (2, "negative_to_positive")):
            expected = before[:]
            for i in range(0, len(before), columns):
                expected[i + 2 - side] = _reflect(before[i + side])
            assert max(dist(a, b) for a, b in zip(before, expected)) > 20.
            result = local_mirror(mode=mode, direction=direction, center=False)
            assert result["changed_vertices"] == result["center_vertices"] == 4, result
            assert result["centered_vertices"] == 0, result
            _approx(_points(mesh), expected)
            assert _points(mesh)[1::columns] == before[1::columns]
            assert _metadata(mesh) == metadata and cmds.ls(selection=True, long=True) == selection
            cmds.undo()
            assert _points(mesh) == before
            cmds.redo()
            _approx(_points(mesh), expected)
            cmds.undo()
            assert _points(mesh) == before


def _unequal_continuous_garment():
    mesh, columns = _garment(True, subdivide=True)
    before, metadata = _points(mesh), _metadata(mesh)
    selection = _select(mesh)
    # The added side vertex in this fixture also self-matches.
    centers = set(range(1, 12, columns)) | {12}
    positive = set(range(0, 12, columns))
    negative = set(range(2, 12, columns))
    for source, target, direction in ((positive, negative, "positive_to_negative"),
                                      (negative, positive, "negative_to_positive")):
        expected = before[:]
        mirrored = {v: _reflect(before[v]) for v in sorted(source)}
        matches = {v: min(mirrored, key=lambda w: dist(before[v], mirrored[w])) for v in target}
        for v, w in matches.items():
            expected[v] = mirrored[w]
        result = local_mirror(direction=direction, center=False)
        assert (result["source_vertices"], result["target_vertices"]) == (len(source), len(target)), result
        assert result["center_vertices"] == len(centers), result
        assert result["changed_vertices"] == len(target), result
        assert result["reused"] == len(target) - len(set(matches.values())), result
        after = _points(mesh)
        _approx(after, expected)
        assert all(after[v] == before[v] for v in (positive | negative | centers) - target)
        assert _metadata(mesh) == metadata and cmds.ls(selection=True, long=True) == selection
        cmds.undo()
        assert _points(mesh) == before
    undo_name = cmds.undoInfo(query=True, undoName=True)
    _reject("不相容", mode="topology")
    _reject("UV", mode="uv")
    assert (_points(mesh), _metadata(mesh), cmds.undoInfo(query=True, undoName=True)) == (
        before, metadata, undo_name)


def _near_plane_separated_and_crossing_shells():
    _new_scene()
    uv = [0j, .9j, 1 + 1.6j, 1 + .1j]
    face = [(0, 1, 2, 3)]
    source = _mesh("nearsideA", [(2e-5, y, z) for y, z in ((0, 0), (1.5, .1), (3, .2), (0, 1))], face)
    target = _mesh("nearsideB", [(-3e-5, y, z) for _, y, z in _points(source)], face)
    _assign_uvs(source, uv, face)
    _assign_uvs(target, uv, face)
    want = [_reflect(p) for p in _points(source)]
    before, info = _points(target), _metadata(target)
    selection = _select(target, source)
    for mode in ("nearest", "topology", "uv"):
        assert local_mirror(mode=mode)["changed_vertices"] == 4
        _approx(_points(target), want)
        assert _metadata(target) == info and cmds.ls(selection=True, long=True) == selection
        cmds.undo()
        assert _points(target) == before

    _new_scene()
    # Two crossing shells use the same UV coordinates. Each must pair within its own shell.
    one = [(.6, 0, 0), (-.8, .1, 0), (-.8, 2, .2), (.6, 2, .2)]
    two = [(x + .2, y, z + .03) for x, y, z in one]
    rings = face + [(4, 5, 6, 7)]
    mesh = _mesh("twoCrossingShells", one + two, rings)
    _assign_uvs(mesh, [0j, 1 + 0j, 1 + 2j, 2j] * 2, rings)
    _select(mesh)
    before, info = _points(mesh), _metadata(mesh)
    want = before[:]
    for i in (0, 4):
        want[i + 1], want[i + 2] = _reflect(before[i]), _reflect(before[i + 3])
    _reject("中线", mode="topology")
    _reject("中线", mode="uv")
    assert (_points(mesh), _metadata(mesh)) == (before, info)
    result = local_mirror()
    assert result["continuous_shells"] == 2 and result["changed_vertices"] == 4, result
    _approx(_points(mesh), want)
    assert _metadata(mesh) == info
    cmds.undo()
    assert _points(mesh) == before


def _continuous_components_and_conflicts():
    _new_scene()
    mesh = _mesh("compSnap", [(1, 0, 0), (-1.01, 0, 0), (-1.01, 3, 0), (1, 3, 0)],
                 [(0, 1, 2, 3)])
    _assign_uvs(mesh, [0j, 1 + 0j, 1 + 1j, 1j], [(0, 1, 2, 3)])
    fn = _mesh_fn(mesh)
    def edge(a, b):
        return next(f"{mesh}.e[{i}]" for i in range(fn.numEdges)
                    if set(fn.getEdgeVertices(i)) == {a, b})
    before, metadata = _points(mesh), _metadata(mesh)
    wanted = before[:]
    wanted[1] = _reflect(before[0])
    for picks in ((mesh + ".vtx[0:1]",), (edge(0, 1),), (mesh + ".map[0:1]",)):
        selection = _select(*picks)
        result = local_mirror()
        assert result["continuous_shells"] == 1 and result["changed_vertices"] == 1, result
        _approx(_points(mesh), wanted)
        assert _points(mesh)[2:] == before[2:] and _metadata(mesh) == metadata
        assert cmds.ls(selection=True, long=True) == selection
        cmds.undo()
        assert _points(mesh) == before
    _select(edge(0, 3), edge(1, 2))
    for mode in ("topology", "uv"):
        _reject("完整的面", mode=mode)
        assert _points(mesh) == before
    result = local_mirror()
    assert result["continuous_shells"] == 0 and result["changed_vertices"] == 2, result
    cmds.undo()
    assert _points(mesh) == before

    _new_scene()
    mesh = _mesh("reuseDistantSource", [(1, 0, 0), (-1.01, 0, 0), (-8, .01, 0), (-81, .02, 0)],
                 [(0, 1, 2, 3)])
    selection = _select(mesh)
    before = _points(mesh)
    result = local_mirror()
    assert (result["changed_vertices"], result["target_vertices"], result["reused"]) == (3, 3, 2), result
    assert abs(result["max_distance_cm"] - dist(before[3], _reflect(before[0]))) < 1e-8, result
    _approx(_points(mesh), [before[0]] + [_reflect(before[0])] * 3)
    assert cmds.ls(selection=True, long=True) == selection
    cmds.undo()
    assert _points(mesh) == before
    cmds.redo()
    _approx(_points(mesh), [before[0]] + [_reflect(before[0])] * 3)


def _shared_center_for_component_selections():
    # The first two quads use one drifting welded seam. The rest of the same
    # mesh has unselected vertices that must stay unchanged.
    for kind in ("vertices", "edges", "faces", "uvs"):
        for direction, side in (("positive_to_negative", 0), ("negative_to_positive", 2)):
            for mode in ("nearest", "topology", "uv"):
                mesh, columns = _garment(True, extra_uv_face=kind == "uvs")
                if kind == "edges":
                    # Pick the band's perimeter, leaving the shared middle edge unselected.
                    perimeter = {(0, 1), (1, 2), (0, 3), (2, 5), (3, 4), (4, 5)}
                    fn = _mesh_fn(mesh)
                    picks = [f"{mesh}.e[{i}]" for i in range(fn.numEdges)
                             if tuple(sorted(fn.getEdgeVertices(i))) in perimeter]
                    assert len(picks) == 6
                else:
                    pattern = {"vertices": ".vtx[0:5]", "faces": ".f[0:1]", "uvs": ".map[0:5]"}[kind]
                    picks = [mesh + pattern]
                selection = _select(*picks)
                before, metadata = _points(mesh), _metadata(mesh)
                expected = before[:]
                for row in (0, columns):
                    expected[row + 2 - side] = _reflect(before[row + side])
                for center in (False, True):
                    outcome = local_mirror(mode=mode, direction=direction, center=center)
                    counts = tuple(outcome[key] for key in ("continuous_shells", "source_vertices",
                                                             "target_vertices", "center_vertices"))
                    assert counts == (1, 2, 2, 2), (kind, mode, direction, outcome)
                    assert outcome["centered_vertices"] == (2 if center else 0), outcome
                    want = expected[:]
                    if center:
                        for i in (1, 4):
                            want[i] = (0., *before[i][1:])
                    after = _points(mesh)
                    _approx(after, want)
                    assert all(after[i] == want[i] for i in (1, 4))
                    assert after[6:] == before[6:]
                    assert _metadata(mesh) == metadata and cmds.ls(selection=True, long=True) == selection
                    cmds.undo()
                    assert _points(mesh) == before
                    assert _metadata(mesh) == metadata and cmds.ls(selection=True, long=True) == selection

    # A sparse component selection has no complete original face to supply
    # evidence, but nearest mode can use the selected pair on a real edge.
    mesh, _ = _garment(False)
    selection = _select(mesh + ".vtx[0:1]")
    before, metadata = _points(mesh), _metadata(mesh)
    undo_name = cmds.undoInfo(query=True, undoName=True)
    for mode in ("topology", "uv"):
        _reject("完整的面", mode=mode)
        assert _points(mesh) == before and cmds.undoInfo(query=True, undoName=True) == undo_name
    result = local_mirror()
    assert (result["continuous_shells"], result["target_vertices"], result["center_vertices"]) == (1, 1, 0)
    _approx(_points(mesh), [before[0], _reflect(before[0]), *before[2:]])
    assert _points(mesh)[2:] == before[2:]
    assert _metadata(mesh) == metadata and cmds.ls(selection=True, long=True) == selection
    cmds.undo()
    assert _points(mesh) == before


def _continuous_strict_ambiguity():
    _new_scene()
    faces = [(0, 2, 3, 1), (0, 4, 5, 1), (0, 1, 7, 6), (0, 1, 9, 8)]
    mesh = _mesh("ambiguousSeam", [(0, 0, 0), (0, 2, 0), (1, 0, 1), (1, 2, 1),
                                  (1, 0, -1), (1, 2, -1), (-1, -.5, 0), (-1, 1.5, 0),
                                  (-1, .5, 0), (-1, 2.5, 0)], faces)
    _assign_uvs(mesh, [.5 + 0j, .5 + 2j, 0j, 2j, 0j, 2j, 1 + 0j, 1 + 2j, 1 + 0j, 1 + 2j], faces)
    selection = _select(mesh)
    snapshot = _points(mesh), _metadata(mesh), cmds.undoInfo(query=True, undoName=True)
    for mode in ("topology", "uv"):
        _reject("无法唯一", mode=mode)
        assert (_points(mesh), _metadata(mesh), cmds.undoInfo(query=True, undoName=True)) == snapshot
        assert cmds.ls(selection=True, long=True) == selection


def _self_match_ties_and_one_side_gate():
    _new_scene()
    mesh = _mesh("tiedCenters", [(0, 0, 0), (0, 0, 0), (1, 0, 0), (1, 1, 0),
                                (-1.1, 0, 0), (-1.1, 1, 0)], [(0, 2, 3), (1, 5, 4)])
    before = _points(mesh)
    assert before[0] == before[1] and len(before) == 6
    points = {(0, v): p for v, p in reversed(list(enumerate(before)))}
    source, target, center = _split_at_self_matches(points, 0, "positive_to_negative")
    assert (source, target, center) == ({(0, 2), (0, 3)}, {(0, 4), (0, 5)}, {(0, 0)})
    selection = _select(mesh)
    result = local_mirror()
    assert (result["center_vertices"], result["centered_vertices"], result["changed_vertices"]) == (1, 0, 2)
    assert _points(mesh)[:4] == before[:4] and cmds.ls(selection=True, long=True) == selection
    cmds.undo()
    assert _points(mesh) == before
    selection = _select(mesh + ".vtx[2]")
    undo = cmds.undoInfo(query=True, undoName=True)
    for mode in ("nearest", "topology", "uv"):
        _reject("两侧", mode=mode)
        assert _points(mesh) == before and cmds.ls(selection=True, long=True) == selection
        assert cmds.undoInfo(query=True, undoName=True) == undo

    _new_scene()
    mesh = _mesh("strictRawSigns", [(1e-10, 0, 0), (-1e-10, 1, 0), (0, 0, 1)],
                 [(0, 1, 2)])
    before = _points(mesh)
    assert before[0][0] > 0 > before[1][0]
    selection = _select(mesh)
    for mode in ("nearest", "topology", "uv"):
        result = local_mirror(mode=mode)
        assert (result["source_vertices"], result["target_vertices"],
                result["center_vertices"], result["changed_vertices"]) == (0, 0, 3, 2)
        assert _points(mesh) == [(0., *p[1:]) for p in before]
        assert cmds.ls(selection=True, long=True) == selection
        cmds.undo()
        assert _points(mesh) == before


def _symmetric_already_is_no_write():
    _new_scene()
    faces = [(0, 1, 4, 3), (1, 2, 5, 4)]
    mesh = _mesh("symmetricPanel", [(1, 0, 0), (0, 0, .1), (-1, 0, 0),
                                   (1.4, 2, 0), (0, 2, .2), (-1.4, 2, 0)], faces)
    _assign_uvs(mesh, [0j, 1 + 0j, 0j, .2 + 1j, 1.1 + 1j, .2 + 1j], faces)
    _select(mesh)
    before, metadata = _points(mesh), _metadata(mesh)
    undo = cmds.undoInfo(query=True, undoName=True)
    for mode in ("nearest", "topology", "uv"):
        result = local_mirror(mode=mode)
        assert (result["center_vertices"], result["centered_vertices"], result["changed_vertices"]) == (2, 0, 0)
        assert _points(mesh) == before and _metadata(mesh) == metadata
        assert cmds.undoInfo(query=True, undoName=True) == undo


def _continuous_ordinary_skin():
    mesh, _ = _garment(True)
    cmds.select(clear=True)
    joints = [cmds.joint(position=(0, 0, 0), name="snapJointA"),
              cmds.joint(position=(0, 4, 0), name="snapJointB")]
    skin = cmds.skinCluster(*joints, mesh, toSelectedBones=True)[0]
    for i in range(12):
        a = .1 + .07 * i
        cmds.skinPercent(skin, f"{mesh}.vtx[{i}]", transformValue=[(joints[0], a), (joints[1], 1-a)])
    plug = joints[1] + ".translateY"
    cmds.setAttr(plug, cmds.getAttr(plug) + .005)
    def weights():
        return [cmds.skinPercent(skin, f"{mesh}.vtx[{i}]", query=True, value=True) for i in range(12)]
    selection = _select(mesh + ".f[*]")
    before, geometry, weight_rows = _points(mesh), _metadata(mesh), weights()
    expected = before[:]
    for i in range(0, 12, 3):
        expected[i + 1] = (0., *before[i + 1][1:])
        expected[i + 2] = _reflect(before[i])
    result = local_mirror(mode="uv")
    assert result["changed_vertices"] == 8, result
    _approx(_points(mesh), expected)
    assert _metadata(mesh) == geometry and weights() == weight_rows
    assert cmds.ls(selection=True, long=True) == selection
    cmds.undo()
    assert _points(mesh) == before
    cmds.redo()
    _approx(_points(mesh), expected)
    assert _metadata(mesh) == geometry and weights() == weight_rows
    assert cmds.ls(selection=True, long=True) == selection


def _round_tube(thick=False, subdivide=False, half_step=False, narrow=False, caps=False):
    _new_scene()
    segments = 16
    heights = (0., 1.7, 4.1, 7.2, 10.6)
    radii = (5., 4.2) if thick else (5.,)
    points, uv, rings, seam = [], [], [], set()

    def vertex(layer, row, col):
        return (layer * len(heights) + row) * segments + col % segments

    for layer, radius in enumerate(radii):
        for row, y in enumerate(heights):
            for col in range(segments):
                angle = 2 * pi * (col + (.5 if half_step else 0.)) / segments
                x, z = radius * sin(angle), radius * cos(angle)
                if not half_step and col in (0, 8):
                    x = -3e-5 if col == 0 else 4e-5
                    seam.add(vertex(layer, row, col))
                elif narrow and abs(x) < radius / 4:
                    x = 2e-5 if x > 0 else -3e-5
                elif x < 0:
                    x, z = x * 1.047, z + .055
                points.append((x, y, z))
                uv.append(complex(2 * layer + min(col, segments - col) / 8., y / heights[-1]))
        for row in range(len(heights) - 1):
            for col in range(segments):
                face = (vertex(layer, row, col), vertex(layer, row, col + 1),
                        vertex(layer, row + 1, col + 1), vertex(layer, row + 1, col))
                rings.append(face[::-1] if layer else face)
    for row in (0, len(heights) - 1):
        if thick:
            for col in range(segments):
                face = (vertex(0, row, col), vertex(1, row, col),
                        vertex(1, row, col + 1), vertex(0, row, col + 1))
                rings.append(face[::-1] if row else face)
        if caps:
            face = tuple(vertex(0, row, col) for col in range(segments))
            rings.append(face if row else face[::-1])
    if subdivide:
        # Leave the seam edge intact but give its negative side different faces and one more vertex.
        face = rings.pop(15)
        middle = len(points)
        points.append(tuple(sum(points[v][i] for v in face) / 4 for i in range(3)))
        uv.append(sum(uv[v] for v in face) / 4)
        rings.extend((face[i - 1], v, middle) for i, v in enumerate(face))
    mesh = _mesh("roundTube", points, rings)
    _assign_uvs(mesh, uv, rings)
    return mesh, seam, segments


def _tube_multiple_midlines():
    for thick in (False, True):
        mesh, seam, segments = _round_tube(thick=thick)
        selection = _select(mesh)
        before, metadata = _points(mesh), _metadata(mesh)
        assert len(seam) == (20 if thick else 10)
        for direction, sign in (("positive_to_negative", 1), ("negative_to_positive", -1)):
            target = {v for v, p in enumerate(before) if v not in seam and p[0] * sign < 0}
            expected = before[:]
            for v in target:
                row, col = divmod(v, segments)
                expected[v] = _reflect(before[row * segments + (-col % segments)])
            for mode in ("nearest", "topology", "uv"):
                for center in (False, True):
                    response = dispatch("local_mirror", mode=mode, direction=direction, center=center)
                    assert response["ok"], (thick, mode, direction, center, response)
                    result = response["data"]
                    want = expected[:]
                    if center:
                        for v in seam:
                            want[v] = (0., *before[v][1:])
                    counts = [result[key] for key in ("center_vertices", "target_vertices", "centered_vertices")]
                    assert counts == [len(seam), len(target), len(seam) if center else 0], result
                    after = _points(mesh)
                    _approx(after, want)
                    changed = {v for v, p in enumerate(after) if p != before[v]}
                    assert changed == target | (seam if center else set())
                    assert all(after[v] == want[v] for v in seam)
                    assert _metadata(mesh) == metadata and cmds.ls(selection=True, long=True) == selection
                    cmds.undo()
                    assert _points(mesh) == before
                    cmds.redo()
                    assert _points(mesh) == after
                    assert _metadata(mesh) == metadata and cmds.ls(selection=True, long=True) == selection
                    cmds.undo()


def _tube_asymmetric_subdivision_and_crossing_controls():
    mesh, seam, _ = _round_tube(subdivide=True)
    _select(mesh)
    before, metadata = _points(mesh), _metadata(mesh)
    for mode in ("topology", "uv"):
        _reject("不相容" if mode == "topology" else "UV", mode=mode)
        assert _points(mesh) == before
    for direction, sign in (("positive_to_negative", 1), ("negative_to_positive", -1)):
        source = {v: _reflect(p) for v, p in enumerate(before) if v not in seam and p[0] * sign > 0}
        target = {v for v, p in enumerate(before) if v not in seam and p[0] * sign < 0}
        expected = before[:]
        for v in target:
            best = min(source, key=lambda w: (dist(before[v], source[w]), w))
            expected[v] = source[best]
        result = local_mirror(direction=direction, center=False)
        assert result["center_vertices"] == 10 and result["target_vertices"] == len(target), result
        actual = _points(mesh)
        _approx(actual, expected)
        assert all(actual[v] == before[v] for v in seam)
        assert _metadata(mesh) == metadata
        cmds.undo()
        assert _points(mesh) == before

    for spec in (dict(half_step=True), dict(half_step=True, narrow=True), dict(caps=True)):
        mesh, _, _ = _round_tube(**spec)
        _select(mesh)
        before, metadata = _points(mesh), _metadata(mesh)
        for mode in ("topology", "uv"):
            _reject("中线", mode=mode)
            assert _points(mesh) == before
        result = local_mirror()
        # A cap still blocks strict pairing across the plane. The self-match
        # rule keeps its 10 meridian vertices classified independently.
        centers = 10 if spec.get("caps") else 0
        targets = 35 if centers else 40
        assert result["center_vertices"] == result["centered_vertices"] == centers, (spec, result)
        assert result["target_vertices"] == targets and result["changed_vertices"] == targets + centers
        assert _metadata(mesh) == metadata
        cmds.undo()
        assert _points(mesh) == before


def _cross_plane_and_primitive_history():
    _new_scene()
    mesh = _mesh("strip", [(1, 0, 0), (1, 2, 0), (3, 2, 0), (3, 0, 0),
                            (-1.1, 0, 0), (-1.1, 2, 0), (-3.4, 2, 0), (-3.4, 0, 0)],
                 [(0, 1, 2, 3), (4, 7, 6, 5), (0, 4, 5, 1)])
    _select(mesh)
    before = _points(mesh)
    _reject("中线", mode="topology")
    _reject("中线", mode="uv")
    assert local_mirror()["changed_vertices"] == 4
    _approx(_points(mesh), before[:4] + [_reflect(p) for p in before[:4]])
    cmds.undo()
    assert _points(mesh) == before

    # Verify that construction history evaluates the tweak and preserves its connection.
    cmds.currentUnit(linear="m")
    cube, history = cmds.polyCube(name="historyCube")
    cmds.move(.001, .002, .003, cube + ".vtx[0]", relative=True)
    shape = _shape(cube)
    assert cmds.listConnections(shape + ".inMesh", source=True, destination=False) == [history]
    _select(cube)
    before, metadata = _points(cube), _metadata(cube)
    assert local_mirror(direction="negative_to_positive")["changed_vertices"] == 1
    assert _metadata(cube) == metadata
    cmds.undo()
    assert _points(cube) == before


def _material_group_mesh(mesh_output, triangulated=False):
    _new_scene()
    points = [(0, 0, 0), (0, 2, 0), (1, 0, 0), (1.5, 2, 0),
              (-1.4, 0, 0), (-1.9, 2, 0), (-3, 0, 0), (-3, 2, 0)]
    faces = [(0, 2, 3, 1), (0, 1, 5, 4), (4, 5, 7, 6)]
    mesh = _mesh("materialMesh", points, faces)
    history = cmds.polyTriangulate(mesh, constructionHistory=True)[0] if triangulated else None
    original = cmds.rename(_shape(mesh), "materialMeshShapeOrig")
    cmds.setAttr(original + ".intermediateObject", True)
    shape = cmds.createNode("mesh", name="materialMeshShape", parent=mesh)
    cmds.connectAttr(original + "." + mesh_output, shape + ".inMesh")

    last_face = cmds.polyEvaluate(shape, face=True) - 1
    for label, face_range in (("positive", "0"), ("negative", f"1:{last_face}")):
        material = cmds.createNode("lambert", name=label + "Material")
        group = cmds.sets(renderable=True, noSurfaceShader=True, empty=True, name=material + "SG")
        cmds.connectAttr(material + ".outColor", group + ".surfaceShader")
        cmds.sets(f"{shape}.f[{face_range}]", edit=True, forceElement=group)

    def source(plug):
        return cmds.connectionInfo(plug, sourceFromDestination=True)

    # The per-face assignments make Maya insert two groupParts on the input path.
    geometry = source(shape + ".inMesh")
    for _ in range(2):
        node, output = geometry.split(".", 1)
        assert cmds.nodeType(node) == "groupParts" and output == "outputGeometry"
        geometry = source(node + ".inputGeometry")
    assert geometry == original + "." + mesh_output, geometry
    assert source(original + ".inMesh") == (history + ".output" if history else "")
    cmds.setAttr(mesh + ".translate", 0., 3., -2.)
    cmds.setAttr(mesh + ".rotateX", 20.)
    cmds.setAttr(mesh + ".scale", 1.25, 1.5, .8)
    return mesh


def _material_only_group_parts_history():
    for mesh_output in ("outMesh", "worldMesh[0]"):
        mesh = _material_group_mesh(mesh_output)
        _select(mesh + ".f[0]", mesh + ".f[1]")
        before = _points(mesh)
        expected = before[:4] + [_reflect(before[2]), _reflect(before[3])] + before[6:]
        response = dispatch("local_mirror")
        assert response["ok"] and response["data"]["changed_vertices"] == 2, response
        after = _points(mesh)
        _approx(after, expected)
        assert after[:4] == before[:4] and after[6:] == before[6:]
        cmds.undo()
        assert _points(mesh) == before
        cmds.redo()
        assert _points(mesh) == after


def _reject_unverified_history_before_group_parts():
    mesh = _material_group_mesh("worldMesh[0]", triangulated=True)
    _select(mesh)
    before = _points(mesh)
    undo = cmds.undoInfo(query=True, undoName=True)
    with patch("maya.cmds.setAttr", wraps=cmds.setAttr) as write:
        _reject("历史栈未验证")
        write.assert_not_called()
    assert _points(mesh) == before
    assert cmds.undoInfo(query=True, undoName=True) == undo


def _direct_uv_with_different_faces():
    _new_scene()
    points = [(1, 0, 0), (1, 3, 0), (1.2, 4, 2), (2, 1, 4)]
    src_faces = [(0, 1, 2, 3)]
    dst_faces = [(0, 2, 1), (0, 3, 2)]
    source = _mesh("quad", points, src_faces)
    want = [_reflect(p) for p in points]
    target = _mesh("triangulated", [(x - .3, y + .2, z) for x, y, z in want], dst_faces)
    uv = [0j, 2 + .2j, 3 + 1.9j, .5 + 2.2j]
    _assign_uvs(source, uv, src_faces)
    _assign_uvs(target, uv, dst_faces)
    _select(target, source)
    before, metadata = _points(target), _metadata(target)
    _reject("不相容", mode="topology")
    assert _points(target) == before
    assert local_mirror(mode="uv")["changed_vertices"] == 4
    assert _metadata(target) == metadata
    _approx(_points(target), want)
    cmds.undo()
    assert _points(target) == before


def _rejections_and_rollback():
    _new_scene()
    source = _mesh("source", [(1, 1, 0), (1, 0, 1), (1, -1, 0), (1, 0, -1)],
                   [(0, 1, 2, 3)])
    target = _mesh("target", [(-1, 1, 1), (-1, -1, 1), (-1, -1, -1), (-1, 1, -1)],
                   [(0, 1, 2, 3)])
    _select(source, target)
    before = _points(target)
    _reject("多套", mode="topology")
    assert _points(target) == before
    _assign_uvs(source, [0j] * 4, [(0, 1, 2, 3)])
    _assign_uvs(target, [0j] * 4, [(0, 1, 2, 3)])
    _reject("多套", mode="uv")
    assert _points(target) == before
    cmds.setAttr(_shape(target) + ".pnts[0].pntx", lock=True)
    _reject("锁定")
    assert _points(target) == before
    cmds.setAttr(_shape(target) + ".pnts[0].pntx", lock=False)
    from maya_actions.local_mirror import _verify
    def fail_readback(*args, **kwargs):
        if kwargs.get("rollback"):
            return _verify(*args, **kwargs)
        raise RuntimeError("readback")
    with patch("maya_actions.local_mirror._verify", side_effect=fail_readback):
        _reject("已恢复原顶点")
    assert _points(target) == before
    cmds.redo()
    assert _points(target) == before
    channel = _shape(target) + ".pnts[0].pntx"
    cmds.setKeyframe(channel, value=0)
    _reject("连接")
    assert _points(target) == before
    cmds.delete(cmds.listConnections(channel, source=True, destination=False))
    cmds.polyTriangulate(target, constructionHistory=True)
    _reject("历史")
    assert _points(target) == before


def _posed_skin():
    _new_scene()
    source, target, _, _, _, _ = _permuted_meshes()
    cmds.select(clear=True)
    joint_a = cmds.joint(position=(0, 0, 0), name="mirrorJointA")
    joint_b = cmds.joint(position=(0, 2, 1), name="mirrorJointB")
    skin = cmds.skinCluster(joint_a, joint_b, target, toSelectedBones=True)[0]
    for v in range(5):
        a = .1 + .18 * v
        cmds.skinPercent(skin, f"{target}.vtx[{v}]", transformValue=[(joint_a, a), (joint_b, 1-a)])
    cmds.setAttr(joint_b + ".rotateX", 28)
    cmds.setAttr(joint_a + ".translateZ", 1)
    def weights():
        return [cmds.skinPercent(skin, f"{target}.vtx[{v}]", query=True, value=True) for v in range(5)]
    snapshot, metadata, skin_weights = _points(target), _metadata(target), weights()
    selection = _select(source, target)
    reflected = [_reflect(p) for p in _points(source)]
    want = [min(reflected, key=lambda p: dist(p, q)) for q in snapshot]
    assert local_mirror()["changed_vertices"] == 5
    _approx(_points(target), want)
    assert _metadata(target) == metadata and weights() == skin_weights
    assert cmds.ls(selection=True, long=True) == selection
    cmds.undo()
    assert _points(target) == snapshot
    cmds.redo()
    _approx(_points(target), want)
    assert _metadata(target) == metadata and weights() == skin_weights


def run():
    assert ACTIONS["local_mirror"] is local_mirror
    cases = (_whole_and_face_selection, _axes_and_reuse, _topology_and_uv, _vertex_edge_and_uv_selection,
             _continuous_garments, _continuous_strict_large_displacement, _unequal_continuous_garment,
             _near_plane_separated_and_crossing_shells,
             _continuous_components_and_conflicts, _shared_center_for_component_selections,
             _continuous_strict_ambiguity, _self_match_ties_and_one_side_gate,
             _symmetric_already_is_no_write, _continuous_ordinary_skin,
             _tube_multiple_midlines, _tube_asymmetric_subdivision_and_crossing_controls,
             _cross_plane_and_primitive_history, _material_only_group_parts_history,
             _reject_unverified_history_before_group_parts,
             _direct_uv_with_different_faces, _rejections_and_rollback, _posed_skin)
    for case in cases:
        case()
    reload_result = dispatch("reload_actions")
    assert reload_result["ok"] and "local_mirror" in reload_result["data"], reload_result
    return dict(ok=True, cases=[case.__name__ for case in cases])
