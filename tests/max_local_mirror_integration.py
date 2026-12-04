# -*- coding: utf-8 -*-
"""Native Max fixture. Run only in a disposable 3dsmaxbatch instance."""
from __future__ import unicode_literals

import io
import json
import os
import shutil
import tempfile
from contextlib import contextmanager


_ACTION = 'local_mirror_max'
_POSITIVE = [(2, 0, 0), (3, 5, .5), (2, 1, 3)]
_NEGATIVE = [(-2.5, .1, .2), (-3.4, 5.1, .4), (-2.2, 1.2, 3.1)]


def _approx(actual, expected, tolerance=.0002):
    assert len(actual) == len(expected), (actual, expected)
    for found, wanted in zip(actual, expected):
        assert len(found) == len(wanted), (found, wanted)
        assert all(abs(a - b) < tolerance for a, b in zip(found, wanted)), (found, wanted)


def _reflect(point, axis=0):
    return tuple(-value if i == axis else value for i, value in enumerate(point))


def _nearest(query, candidates):
    return min(candidates, key=lambda point: sum((a - b)**2 for a, b in zip(point, query)))


@contextmanager
def _exchange():
    directory = tempfile.mkdtemp(prefix='qz-local-mirror-')
    try:
        yield directory
    finally:
        shutil.rmtree(directory)


def run(rt, case=None):
    from max_bridge.server import dispatch, reload_actions

    assert rt.maxOps.isInNonInteractiveMode(), 'Start a disposable 3dsmaxbatch instance'
    assert _ACTION in reload_actions()
    from max_actions import skin_weight_clipboard as skin_rows
    from max_actions.skin_weights import _activate

    ops = rt.polyop
    cases = []

    def reset():
        rt.resetMaxFile(rt.Name('noPrompt'))
        rt.units.SystemType = rt.Name('Centimeters')
        rt.units.SystemScale = 1.

    def mesh(name, points, faces, poly=True):
        node = rt.mesh(name=name, vertices=rt.Array(*(rt.Point3(*row) for row in points)),
                       faces=rt.Array(*(rt.Point3(*row) for row in faces)))
        if poly:
            rt.convertToPoly(node)
        return node

    def local(node):
        base = node.baseObject
        operation = ops if rt.isKindOf(base, rt.Editable_Poly) else rt.meshop
        return [tuple(float(value) for value in row) for row in
                operation.getVerts(base, rt.Name('all'))]

    def world(node, scale=1.):
        return [tuple(float(v) * scale for v in rt.Point3(*row) * node.objectTransform)
                for row in local(node)]

    def handle(node):
        return int(rt.getHandleByAnim(node))

    def selection(node=None):
        state = (list(map(handle, rt.selection)), int(rt.subObjectLevel or 0))
        if node is not None:
            return state + tuple(str(getter(node.baseObject)) for getter in
                                 (ops.getVertSelection, ops.getEdgeSelection, ops.getFaceSelection))
        return state

    def component(node, level, setter, ids):
        rt.select(node)
        rt.setCommandPanelTaskMode(rt.Name('modify'))
        rt.modPanel.setCurrentObject(node.baseObject, node=node)
        rt.subObjectLevel = level
        setter(node.baseObject, rt.execute('#{%s}' % ','.join(str(i) for i in ids)))

    def topology(node):
        base = node.baseObject
        return [list(map(int, ops.getFaceVerts(base, face)))
                for face in range(1, int(ops.getNumFaces(base)) + 1)]

    def channel(node, channel_id, points, faces):
        base = node.baseObject
        ops.setMapSupport(base, channel_id, True)
        ops.setNumMapVerts(base, channel_id, len(points), keep=False)
        for index, point in enumerate(points, 1):
            ops.setMapVert(base, channel_id, index, rt.Point3(*point))
        for index, face in enumerate(faces, 1):
            ops.setMapFace(base, channel_id, index, rt.Array(*face))

    def map_data(node, channel_id):
        base = node.baseObject
        count = int(ops.getNumMapVerts(base, channel_id))
        return ([tuple(ops.getMapVert(base, channel_id, v)) for v in range(1, count + 1)],
                [list(map(int, ops.getMapFace(base, channel_id, f)))
                 for f in range(1, len(topology(node)) + 1)])

    def snapshot(directory, axis='X', direction='positive_to_negative', mode='nearest', ok=True,
                 partition_version=4, center=True):
        response = dispatch(_ACTION, op='snapshot', directory=directory, axis=axis,
                            direction=direction, mode=mode, center=center)
        assert response['ok'] is ok, response
        if not ok:
            return response['error']
        token = response['data']['token']
        assert token, response
        with io.open(os.path.join(directory, 'snapshot.json'), encoding='utf-8') as stream:
            payload = json.load(stream)
        assert payload.get('partition_version') == partition_version, payload
        return token, payload['meshes']

    def apply(directory, token, points, count=None):
        payload = json.dumps({'points': points}, ensure_ascii=False)
        with io.open(os.path.join(directory, 'patch.json'), 'w', encoding='utf-8') as stream:
            stream.write(payload if isinstance(payload, type(u'')) else payload.decode('utf-8'))
        response = dispatch(_ACTION, op='apply', directory=directory, token=token)
        if count is None:
            assert response['ok'] is False, response
            return response['error']
        assert response['ok'] and response['data']['changed_vertices'] == count, response

    def sheet(name, xs):
        node = mesh(name, [], [])
        vertices = [(x, y, .02 * y) for y in (0., 2.) for x in xs]
        width = len(xs)
        faces = [[i, i + 1, i + width + 1, i + width] for i in range(1, width)]
        for i, point in enumerate(vertices, 1):
            assert int(ops.createVert(node, rt.Point3(*point))) == i
        for i, face in enumerate(faces, 1):
            assert int(ops.createPolygon(node, rt.Array(*face))) == i
        rt.update(node)
        component(node, 1, ops.setVertSelection, range(1, len(vertices) + 1))
        native_faces = topology(node)
        assert list(map(set, native_faces)) == list(map(set, faces)), native_faces
        return node, vertices, native_faces

    def check_partition():
        reset()
        node, points, faces = sheet('NearlyCenteredSeam', (.8, -.00002, -1.1))
        original, selected = local(node), selection(node)
        target_rows = [[0, 3] + list(_reflect(points[0])), [0, 6] + list(_reflect(points[3]))]
        center_rows = [[0, v, 0., original[v - 1][1], original[v - 1][2]] for v in (2, 5)]
        for rejected_rows in (target_rows, target_rows + [center_rows[0], [0, 5, 0., 2., 7.]],
                              target_rows + [center_rows[0], [0, 5, .1, 2., original[4][2]]]):
            with _exchange() as directory:
                token, captured = snapshot(directory, mode='topology')
                data = captured[0]
                assert data['faces'] == faces and [2, 5] in data['edges'], data
                position = {row[0]: row[1:] for row in data['points']}
                assert len(position) == len(points) and all(abs(position[i][0] + .00002) < 1e-9
                                                            for i in (2, 5)), data
                apply(directory, token, rejected_rows)
            assert local(node) == original and selection(node) == selected
        with _exchange() as directory:
            token, _ = snapshot(directory, mode='topology', center=False)
            apply(directory, token, target_rows + center_rows)
        with _exchange() as directory:
            token, _ = snapshot(directory, mode='topology', center=False)
            apply(directory, token, target_rows, count=2)
        current = local(node)
        _approx([current[2], current[5]], [row[2:] for row in target_rows])
        assert all(current[i] == original[i] for i in (0, 1, 3, 4)) and selection(node) == selected
        rt.execute('max undo')
        with _exchange() as directory:
            token, _ = snapshot(directory, mode='topology')
            apply(directory, token, target_rows + center_rows, count=4)
        assert all(local(node)[v - 1] == (0.,) + original[v - 1][1:] for v in (2, 5))
        rt.execute('max undo')
        assert local(node) == original

        seam_base = node.baseObject
        all_edges = {frozenset(map(int, ops.getEdgeVerts(seam_base, i))): i
                     for i in range(1, int(ops.getNumEdges(seam_base)) + 1)}
        # These three disconnected edges cover both quads' corners without selecting the faces.
        horizontal = [(1, 4), (2, 5), (3, 6)]
        component(node, 2, ops.setEdgeSelection, [all_edges[frozenset(pair)] for pair in horizontal])
        with _exchange() as directory:
            token, captured = snapshot(directory, center=False)
            assert captured[0]['faces'] == [] and captured[0]['edges'] == list(map(list, horizontal)), captured
            assert len(captured[0]['points']) == 6
            apply(directory, token, target_rows + center_rows)
        assert local(node) == original

        reset()
        node, points, faces = sheet('NarrowCrossingWithoutSeam', (1., .00002, -.00003, -1.1))
        original, selected = local(node), selection(node)
        narrow_rows = [[0, 3] + list(_reflect(points[1])), [0, 7] + list(_reflect(points[5]))]
        far_rows = [[0, 4] + list(_reflect(points[0])), [0, 8] + list(_reflect(points[4]))]
        with _exchange() as directory:
            token, captured = snapshot(directory)
            data = captured[0]
            assert data['faces'] == faces, data
            position = {row[0]: row[1:] for row in data['points']}
            xs = sorted(position[v][0] for v in faces[1])
            assert all(abs(x - expected) < 1e-9 for x, expected in zip(xs, (-.00003, -.00003, .00002, .00002))), xs
            apply(directory, token, far_rows)
        assert local(node) == original and selection(node) == selected
        with _exchange() as directory:
            token, _ = snapshot(directory)
            apply(directory, token, far_rows + narrow_rows, count=4)
        current = local(node)
        for row in far_rows + narrow_rows:
            _approx([current[row[1] - 1]], [row[2:]], tolerance=1e-7)
        assert all(current[i] == original[i] for i in (0, 1, 4, 5)) and selection(node) == selected
        reset()
        node = mesh('AllSelfHits', [(.02, 0., 0.), (-.02, 2., 0.), (0., 4., 0.)], [])
        rt.select(node)
        original, selected = local(node), selection(node)
        history = int(rt.theHold.getCurrentUndoLevels())
        with _exchange() as directory:
            token, data = snapshot(directory, center=False)
            assert data[0]['faces'] == [] and data[0]['edges'] == [], data
            apply(directory, token, [], count=0)
        assert local(node) == original and selection(node) == selected
        assert int(rt.theHold.getCurrentUndoLevels()) == history
        with _exchange() as directory:
            token, _ = snapshot(directory)
            apply(directory, token, [[0, v, 0.] + list(original[v - 1][1:]) for v in (1, 2)], count=2)
        assert all(point[0] == 0. for point in local(node)) and selection(node) == selected
        rt.execute('max undo')
        assert local(node) == original and selection(node) == selected
        rt.execute('max redo')
        assert all(point[0] == 0. for point in local(node)) and selection(node) == selected
        return dict(ok=True, partition_version=4, cases=[
            'continuous_seam_center_toggle_projection_and_patch_coverage',
            'disconnected_edges_do_not_expand_face_evidence',
            'narrow_real_crossing_without_shared_seam_remains_in_strict_target_set',
            'all_self_hits_allow_empty_patch_and_center_only_undo_redo'])

    def check_rollback():
        from max_actions import local_mirror as mirror

        reset()
        faces = [(1, 2, 3), (4, 6, 5)]
        nodes = [mesh('First', _POSITIVE + _NEGATIVE, faces), mesh('Second', _POSITIVE + _NEGATIVE, faces)]
        nodes[1].pos = rt.Point3(0, 10, 0)
        rt.select(rt.Array(*nodes))
        rt.clearUndoBuffer()

        def geometry():
            return {handle(node): local(node) for node in nodes}

        def history():
            hold = rt.theHold
            levels = int(hold.getCurrentUndoLevels())
            if int(rt.maxVersion()[0]) >= 26000:
                text_type = type(u'')
                return dict(levels=levels, undo=list(map(text_type, hold.getUndoNames())),
                            redo=list(map(text_type, hold.getRedoNames())))
            return dict(levels=levels)

        def rows(captured, source_order):
            patch = []
            for group, model in enumerate(captured):
                points = {row[0]: row[1:] for row in model['points']}
                patch.extend([group, target] + list(_reflect(points[source]))
                             for target, source in enumerate(source_order, 4))
            return patch

        setup_geometry = geometry()
        prior_states = []
        for source_order in ((1, 2, 3), (2, 3, 1)):
            with _exchange() as directory:
                token, captured = snapshot(directory)
                apply(directory, token, rows(captured, source_order), count=6)
            prior_states.append(geometry())
        assert setup_geometry != prior_states[0] and prior_states[0] != prior_states[1]
        rt.execute('max undo')
        original = geometry()
        assert original == prior_states[0], original
        before_history = history()
        if 'undo' in before_history:
            assert before_history['undo'] and before_history['redo'], before_history
        selected, calls = selection(), []
        write = mirror._write_points

        def fail_after_second_write(runtime, node, base, operations, ids, points):
            write(runtime, node, base, operations, ids, points)
            if len(calls) < 2:
                calls.append(handle(node))
                if len(calls) == 2:
                    assert all(local(obj) != original[handle(obj)] for obj in nodes)
                    raise RuntimeError('injected failure after second mirror write')

        with _exchange() as directory:
            token, captured = snapshot(directory)
            patch = rows(captured, (3, 1, 2))
            mirror._write_points = fail_after_second_write
            try:
                error = apply(directory, token, patch)
            finally:
                mirror._write_points = write
            assert 'injected failure after second mirror write' in error and '已恢复并读回核对' in error, error
            assert len(calls) == 2 and set(calls) == set(original), calls
            assert geometry() == original and selection() == selected
            after_history = history()
            assert before_history == after_history, (before_history, after_history)
            apply(directory, token, patch)
            assert geometry() == original and selection() == selected and history() == before_history

        for command, expected in [('max undo', setup_geometry), ('max undo', setup_geometry),
                                  ('max redo', prior_states[0]), ('max redo', prior_states[1]),
                                  ('max redo', prior_states[1])]:
            rt.execute(command)
            assert geometry() == expected and selection() == selected, (command, geometry(), expected)
        return dict(ok=True, undo_redo_history_before=before_history, undo_redo_history_after=after_history,
                    history_evidence='names_and_native_operations' if 'undo' in before_history else 'native_operations',
                    cases=['second_native_write_failure_restores_both_meshes_and_consumes_token',
                           'prior_undo_redo_survives_and_failed_edit_cannot_be_replayed'])

    if case == 'partition':
        return check_partition()
    if case == 'rollback':
        return check_rollback()

    # A rotated Editable Mesh uses world Y and non-centimeter system units.
    reset()
    rt.units.SystemType = rt.Name('Inches')
    rt.units.SystemScale = 2.
    scale = 5.08
    node = mesh('Transformed', _POSITIVE + _NEGATIVE, [(1, 2, 3), (4, 6, 5)], poly=False)
    node.pos = rt.Point3(10, .4, -2)
    rt.rotate(node, rt.eulerAngles(0, 0, 90))
    node.scale = rt.Point3(1.25, .7, 1.5)
    node.objectOffsetPos = rt.Point3(.25, .1, .2)
    rt.select(node)
    before, before_selection = world(node, scale), selection()
    assert [p[1] > 0 for p in before] == [True] * 3 + [False] * 3, before
    desired = [_nearest(p, [_reflect(q, 1) for q in before[3:]]) for p in before[:3]]
    with _exchange() as directory:
        token, snapshot_meshes = snapshot(directory, axis='Y', direction='negative_to_positive')
        assert len(snapshot_meshes) == 1
        points = sorted(snapshot_meshes[0]['points'])
        assert [row[0] for row in points] == list(range(1, 7)), points
        _approx([row[1:] for row in points], before)
        patch = [[0, i] + list(p) for i, p in enumerate(desired, 1)]
        apply(directory, token, patch, count=3)
        _approx(world(node, scale), desired + before[3:])
        assert selection() == before_selection
        rt.execute('max undo')
        _approx(world(node, scale), before)
        rt.execute('max redo')
        _approx(world(node, scale), desired + before[3:])
        rt.execute('max undo')
        apply(directory, token, patch)
        _approx(world(node, scale), before)
    cases.append('editable_mesh_rotated_world_y_reverse_inches_and_token_consumption')

    # Editable Mesh stores edge selection IDs per triangle, unlike Editable Poly.
    for level, setter, selected, expected_points, expected_edges, face_count in (
            (1, rt.setVertSelection, [1, 4], [1, 4], [], 0),
            (2, rt.setEdgeSelection, [1, 4], [1, 2, 4, 6], [[1, 2], [4, 6]], 0),
            (3, rt.setFaceSelection, [1, 2], list(range(1, 7)), [], 2)):
        component(node, level, lambda base, bits: setter(node, bits), selected)
        with _exchange() as directory:
            _, captured = snapshot(directory, axis='Y', direction='negative_to_positive')
            assert [row[0] for row in captured[0]['points']] == expected_points, captured
            assert captured[0]['edges'] == expected_edges and len(captured[0]['faces']) == face_count, captured
        _approx(world(node, scale), before)
    cases.append('editable_mesh_component_ids_and_triangle_edge_numbering')

    # A local Editable Poly can restrict writes to points, edge endpoints, or complete faces.
    reset()
    faces = [(1, 2, 3), (4, 6, 5), (4, 5, 7)]
    node = mesh('LocalSelection', _POSITIVE + _NEGATIVE + [(-6, 3, 1)], faces)
    base = node.baseObject
    geom = topology(node)
    channel(node, 0, [(v / 10., .34, .56) for v in range(1, 8)], geom)
    channel(node, 17, [(.12, .26, v / 9.) for v in range(1, 8)], geom)
    uv_points = [(.02, .11, 0), (.28, .19, 0), (.15, .79, 0), (.28, .19, 0),
                 (.02, .11, 0), (.15, .79, 0), (.92, .27, 0), (.02, .11, 0)]
    channel(node, 1, uv_points, [[2, 1, 3], [4, 6, 5], [8, 5, 7]])
    maps = {i: map_data(node, i) for i in (0, 1, 17)}
    before = local(node)

    def edge(a, b):
        return next(i for i in range(1, int(ops.getNumEdges(base)) + 1)
                    if set(map(int, ops.getEdgeVerts(base, i))) == {a, b})

    for label, level, setter, sel, vertices, targets, mode in (
            ('point', 1, ops.setVertSelection, [1, 4], [1, 4], [4], 'nearest'),
            ('edge', 2, ops.setEdgeSelection, [edge(1, 2), edge(4, 5)], [1, 2, 4, 5], [4, 5], 'nearest'),
            ('face_topology', 4, ops.setFaceSelection, [1, 2], list(range(1, 7)), [4, 5, 6], 'topology'),
            ('face_uv', 4, ops.setFaceSelection, [1, 2], list(range(1, 7)), [4, 5, 6], 'uv')):
        component(node, level, setter, sel)
        selected = selection(node)
        want = list(before)
        for vertex in targets:
            want[vertex - 1] = _reflect(before[vertex - 4])
        with _exchange() as directory:
            token, capture = snapshot(directory, mode=mode)
            assert len(capture) == 1
            data = capture[0]
            assert sorted(point[0] for point in data['points']) == vertices, data
            if mode in ('topology', 'uv'):
                assert data['faces'] == geom[:2], (data['faces'], geom)
            if mode == 'uv':
                assert len(data['uv']) == len(data['faces']), data
                for captured, ids in zip(data['uv'], maps[1][1][:2]):
                    ids = list(ids)
                    assert [row[0] for row in captured] == ids, captured
                    _approx([row[1:] for row in captured], [uv_points[v - 1][:2] for v in ids])
            apply(directory, token, [[0, v] + list(want[v - 1]) for v in targets], count=len(targets))
        _approx(local(node), want)
        assert all(local(node)[i] == p for i, p in enumerate(before) if i + 1 not in targets)
        assert selection(node) == selected and topology(node) == geom
        assert {i: map_data(node, i) for i in maps} == maps
        rt.execute('max undo')
        assert local(node) == before and selection(node) == selected, label
        rt.execute('max redo')
        _approx(local(node), want)
        assert selection(node) == selected and {i: map_data(node, i) for i in maps} == maps
        rt.execute('max undo')
        assert local(node) == before, label
        cases.append(label + '_local_selection_and_native_undo_redo')

    component(node, 1, ops.setVertSelection, [1, 4])
    with _exchange() as directory:
        stale, _ = snapshot(directory)
        component(node, 1, ops.setVertSelection, [1, 4, 5])
        apply(directory, stale, [[0, 4] + list(_reflect(before[0]))])
        assert local(node) == before
    component(node, 1, ops.setVertSelection, [1, 4])
    row = [0, 4] + list(_reflect(before[0]))
    for invalid in ([], [row, row], [row, [0, 7, -2, 0, 0]], [[0, 1, -2, 0, 0]],
                    [[0, 4, float('nan'), 0, 0]]):
        with _exchange() as directory:
            token, _ = snapshot(directory)
            apply(directory, token, invalid)
            apply(directory, token, [row])
            assert local(node) == before
    with _exchange() as directory:
        token, _ = snapshot(directory)
        rt.units.SystemScale = 2.
        apply(directory, token, [row])
        assert local(node) == before
        rt.units.SystemScale = 1.
    with _exchange() as directory:
        token, _ = snapshot(directory)
        node.pos = rt.Point3(0, 1, 0)
        apply(directory, token, [row])
        assert local(node) == before
        node.pos = rt.Point3(0, 0, 0)
    with _exchange() as directory:
        token, _ = snapshot(directory)
        ops.setVert(node.baseObject, 1, rt.Point3(2, 0, 1))
        drifted = local(node)
        apply(directory, token, [row])
        assert local(node) == drifted and drifted != before
        ops.setVert(node.baseObject, 1, rt.Point3(*before[0]))
    component(node, 4, ops.setFaceSelection, [1, 2])
    with _exchange() as directory:
        token, _ = snapshot(directory, mode='uv')
        rt.polyop.setMapVert(node.baseObject, 1, 2, rt.Point3(.72, .41, 0))
        apply(directory, token, [[0, v] + list(_reflect(before[v - 4])) for v in (4, 5, 6)])
        assert local(node) == before
    cases.append('selection_transform_geometry_units_and_uv_staleness_and_invalid_patch_reject')

    reset()
    node = mesh('CrossPlane', _POSITIVE + _NEGATIVE + [(0, -2, 0), (-6, 3, 1)],
                [(1, 2, 3), (4, 6, 5), (2, 1, 7), (4, 5, 7), (1, 4, 7), (5, 6, 8)])
    component(node, 1, ops.setVertSelection, range(1, 8))
    before = local(node)
    with _exchange() as directory:
        token, capture = snapshot(directory)
        assert sorted(row[0] for row in capture[0]['points']) == list(range(1, 8)), capture
        expected_faces = [face for face in topology(node) if 8 not in face]
        assert len(expected_faces) == 5 and capture[0]['faces'] == expected_faces, capture
        apply(directory, token, [[0, v] + list(_reflect(before[v - 4])) for v in (4, 5, 6)], count=3)
    assert local(node)[6:] == before[6:]
    cases.append('nearest_capture_preserves_complete_crossing_faces_and_unselected_points')

    # Skin remains bound with mixed weights while two whole meshes participate.
    reset()
    source = mesh('Source', _POSITIVE, [(1, 2, 3)])
    target = mesh('SkinnedTarget', _NEGATIVE + [(-2.6, .5, .4)], [(1, 3, 4), (1, 4, 2)])
    skin = rt.Skin()
    rt.addModifier(target, skin)
    _activate(rt, target, skin)
    for i in range(2):
        bone = rt.boneSys.createBone(rt.Point3(i, 0, 0), rt.Point3(i, 0, 4), rt.Point3(1, 0, 0))
        rt.skinOps.addBone(skin, bone, 1)
    rows = {1: {1: 1.}, 2: {1: .25, 2: .75}, 3: {1: .5, 2: .5}, 4: {2: 1.}}
    skin_rows._replace(rt, skin, rows)
    weights = skin_rows._read_rows(rt, skin, rows, node=target)
    assert all(skin_rows.rows_equal(weights[v], row) for v, row in rows.items()), weights
    rt.subObjectLevel = 0
    rt.select(rt.Array(target, source))
    before_source, before_target = local(source), local(target)
    target_geom, selected = topology(target), selection()
    want = [_nearest(p, [_reflect(q) for q in before_source]) for p in before_target]
    with _exchange() as directory:
        token, capture = snapshot(directory)
        assert sorted(len(entry['points']) for entry in capture) == [3, 4], capture
        group = next(i for i, entry in enumerate(capture) if len(entry['points']) == 4)
        _approx([row[1:] for row in sorted(capture[group]['points'])], before_target)
        apply(directory, token, [[group, i] + list(p) for i, p in enumerate(want, 1)], count=4)
    for command, wanted in ((None, want), ('max undo', before_target), ('max redo', want)):
        if command:
            rt.execute(command)
        _approx(local(target), wanted)
        assert local(source) == before_source and topology(target) == target_geom
        assert list(target.modifiers) == [skin] and selection() == selected
        assert skin_rows._read_rows(rt, skin, rows, node=target) == weights
    cases.append('two_objects_nearest_reuse_and_mixed_skin_weights_with_native_undo_redo')

    reset()
    node = mesh('UnsupportedSelection', _POSITIVE + _NEGATIVE, [(1, 2, 3), (4, 6, 5)])
    for modifier in (rt.Edit_Poly(), rt.Unwrap_UVW()):
        rt.addModifier(node, modifier)
        rt.select(node)
        rt.setCommandPanelTaskMode(rt.Name('modify'))
        rt.modPanel.setCurrentObject(modifier, node=node)
        rt.subObjectLevel = 1
        with _exchange() as directory:
            assert snapshot(directory, ok=False)
        rt.deleteModifier(node, modifier)
    cases.append('edit_poly_and_unwrap_selection_do_not_fall_back_to_whole_mesh')
    return {'ok': True, 'action': _ACTION, 'cases': cases}
