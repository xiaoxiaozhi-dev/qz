# -*- coding: utf-8 -*-
"""Run the direct and TCP Max mirror suites against a disposable Max 2020 profile."""
from __future__ import unicode_literals

import io
import json
import os
import sys
import traceback


def _write(path, value):
    with io.open(path, 'w', encoding='utf-8') as stream:
        stream.write(type(u'')(json.dumps(value, ensure_ascii=True, indent=2)))


def begin():
    from pymxs import runtime as rt
    from max_bridge import server, start_max
    from max_actions.vertex_color import _ids
    from max_local_mirror_integration import run

    out = os.environ['QZ_MAX_MIRROR_OUTPUT']
    assert rt.maxOps.isInNonInteractiveMode() and sys.version_info[:2] == (2, 7)
    # 3dsmaxbatch executes its startup script in an enclosing native hold.
    # Finish that test-only hold before measuring the action's own transaction.
    startup_hold = [rt.theHold.Holding(), rt.theHold.IsSuspended()]
    if startup_hold[0]:
        rt.theHold.Accept('Isolated batch startup')
    direct = {}
    for label in ('baseline', 'partition', 'rollback'):
        try:
            direct[label] = run(rt) if label == 'baseline' else run(rt, case=label)
        except Exception:
            direct[label] = dict(ok=False, error=traceback.format_exc())
    _write(os.path.join(out, 'native.json'), dict(python=sys.version, cases=direct, startup_hold=startup_hold))
    server.WORKER_FAILURE_PATH = os.path.join(out, 'worker.error')
    assert start_max.start(port=0)

    def make_poly(points, faces, uv):
        node = rt.mesh(vertices=rt.Array(*(rt.Point3(*row) for row in points)), faces=rt.Array())
        rt.convertToPoly(node)
        base, ops = node.baseObject, rt.polyop
        for face in faces:
            assert ops.createPolygon(base, rt.Array(*face))
        if uv:
            ops.setMapSupport(base, 1, True)
            ops.setNumMapVerts(base, 1, len(uv), keep=False)
            for index, row in enumerate(uv, 1):
                ops.setMapVert(base, 1, index, rt.Point3(row[0], row[1], 0))
            for index, face in enumerate(faces, 1):
                ops.setMapFace(base, 1, index, rt.Array(*face))
        return node

    def reset():
        rt.resetMaxFile(rt.Name('noPrompt'))
        rt.units.SystemType = rt.Name('Centimeters')
        rt.units.SystemScale = 1.

    def setup(points, faces, uv, selected=None, level=1):
        reset()
        node = make_poly(points, faces, uv)
        base, ops = node.baseObject, rt.polyop
        rt.select(node)
        if selected is not None:
            rt.setCommandPanelTaskMode(rt.Name('modify'))
            rt.modPanel.setCurrentObject(base, node=node)
            rt.subObjectLevel = level
            if level == 2:
                edges = {frozenset(map(int, ops.getEdgeVerts(base, index))): index
                         for index in range(1, int(ops.getNumEdges(base)) + 1)}
                ops.setEdgeSelection(base, rt.Array(*(edges[frozenset(pair)] for pair in selected)))
            else:
                setter = ops.setVertSelection if level == 1 else ops.setFaceSelection
                setter(base, rt.Array(*selected))
        if rt.theHold.Holding():
            rt.theHold.Accept('Isolated fixture setup')
        return positions()

    def positions(undo=None):
        if undo:
            rt.execute('max undo' if undo == 'undo' else 'max redo')
        ops, base = rt.polyop, rt.selection[0].baseObject
        uv = None
        if ops.getMapSupport(base, 1):
            uv = dict(points=[list(map(float, ops.getMapVert(base, 1, i)))
                              for i in range(1, int(ops.getNumMapVerts(base, 1)) + 1)],
                      faces=[list(map(int, ops.getMapFace(base, 1, i)))
                             for i in range(1, int(ops.getNumFaces(base)) + 1)])
        return dict(points=[list(map(float, point)) for point in ops.getVerts(base, rt.Name('all'))], uv=uv)

    def reload_fixture():
        from max_actions import local_mirror as old
        assert old._PLAN['SNAPSHOT_VERSION'] == 4
        old._PLAN['SNAPSHOT_VERSION'] = -1
        assert 'local_mirror_max' in server.reload_actions()
        from max_actions import local_mirror as current
        assert old is not current and 'maya_actions' not in sys.modules
        return dict(reloaded=True)

    def selection():
        node = rt.selection[0]
        base, ops = node.baseObject, rt.polyop
        return dict(handles=[int(rt.getHandleByAnim(item)) for item in rt.selection],
                    level=int(rt.subObjectLevel or 0),
                    vertices=_ids(rt, ops.getVertSelection(base)),
                    edges=_ids(rt, ops.getEdgeSelection(base)),
                    faces=_ids(rt, ops.getFaceSelection(base)))

    rollback_nodes, writes = [], []

    def rollback_state(undo=None):
        if undo:
            rt.execute('max undo' if undo == 'undo' else 'max redo')
        selected = sorted(int(rt.getHandleByAnim(node)) for node in rt.selection)
        assert all(rt.isValidNode(node) for node in rollback_nodes)
        return dict(points=[[list(map(float, point)) for point in
                             rt.polyop.getVerts(node.baseObject, rt.Name('all'))] for node in rollback_nodes],
                    selected=selected, levels=int(rt.theHold.getCurrentUndoLevels()), writes=list(writes))

    def rollback_setup():
        reset()
        points = [(2, 0, 0), (3, 5, .5), (2, 1, 3), (-2.5, .1, .2), (-3.4, 5.1, .4), (-2.2, 1.2, 3.1)]
        rollback_nodes[:] = [make_poly(points, [(1, 2, 3), (4, 6, 5)], []) for _ in range(2)]
        rollback_nodes[1].pos = rt.Point3(0, 10, 0)
        rollback_nodes.sort(key=lambda node: int(rt.getHandleByAnim(node)))
        rt.select(rt.Array(*rollback_nodes))
        if rt.theHold.Holding():
            rt.theHold.Accept('Isolated rollback setup')
        rt.clearUndoBuffer()
        return rollback_state()

    def rollback_arm():
        from max_actions import local_mirror as mirror
        write = mirror._write_points
        writes[:] = []

        def fail_after_second_write(runtime, node, base, operations, ids, points):
            write(runtime, node, base, operations, ids, points)
            writes.append(int(rt.getHandleByAnim(node)))
            if len(writes) == 2:
                mirror._write_points = write
                raise RuntimeError('TCP injected failure after two native writes')

        mirror._write_points = fail_after_second_write
        return dict(armed=True)

    server.ACTIONS.update(qz_mirror_fixture_setup=setup, qz_mirror_fixture_positions=positions,
                          qz_mirror_fixture_reload=reload_fixture,
                          qz_mirror_fixture_selection=selection,
                          qz_mirror_fixture_history=lambda: dict(levels=int(rt.theHold.getCurrentUndoLevels())),
                          qz_mirror_rollback_setup=rollback_setup, qz_mirror_rollback_state=rollback_state,
                          qz_mirror_rollback_arm=rollback_arm)
    _write(os.path.join(out, 'ready.json'), dict(port=server._server_sock.getsockname()[1]))


def _tc_sample(path):
    """Rebuild the read-only, de-identified geometry with its original point and face IDs."""
    import math

    sample = json.loads(path.read_text(encoding='utf-8'))
    assert len(sample['points']) == 80 and len(sample['faces']) == 60
    ordered = sorted(sample['points'], key=lambda row: row[1])
    assert [(group, vertex) for group, vertex, _, _, _ in ordered] == [(0, i) for i in range(80)]
    points = [row[2:] for row in ordered]
    assert all(group == 0 and len(ring) == 4 and all(g == 0 for g, _ in ring)
               for group, _, ring in sample['faces'])
    faces = [[vertex + 1 for _, vertex in ring] for _, _, ring in sample['faces']]
    # Use a Map 1 with matching face corners on the two sides of every original ring.
    partners, uv = {}, []
    for vertex in range(80):
        row, col = divmod(vertex, 20)
        opposite = (8 - col) % 20
        partners[vertex + 1] = 20 * row + opposite + 1
        angle = (min(col, opposite) + 1) * 2. * math.pi / 20.
        uv.append((.5 + .45 * math.sin(angle), .1 + row * .25))
    return points, faces, uv, partners


def _tcp(port, cases, sample=None):
    from pathlib import Path
    import tempfile

    from dcc_bridge import DccClient
    from ui.local_mirror import run_mirror

    class RecordingClient(DccClient):
        def call(self, action, **kwargs):
            if action != 'local_mirror_max':
                return super(RecordingClient, self).call(action, **kwargs)
            op = kwargs['op']
            self.mirror_calls.append(op)
            if op == 'apply':
                patch = Path(kwargs['directory']) / 'patch.json'
                payload = json.loads(patch.read_text(encoding='utf-8'))
                if self.tamper:
                    self.tamper(payload['points'])
                    patch.write_text(json.dumps(payload), encoding='utf-8')
                self.patch = payload['points']
            response = super(RecordingClient, self).call(action, **kwargs)
            if op == 'snapshot' and response['ok']:
                snapshot = Path(kwargs['directory']) / 'snapshot.json'
                self.snapshot = json.loads(snapshot.read_text(encoding='utf-8'))
                if self.legacy:
                    stale = dict(self.snapshot, partition_version=3)
                    snapshot.write_text(json.dumps(stale), encoding='utf-8')
            return response

    client = RecordingClient.for_dcc('max', port=port)
    client.mirror_calls = []
    client.tamper = None
    client.legacy = False
    client.patch = client.snapshot = None
    client.connected = True

    def call(action, **params):
        response = client.call(action, **params)
        assert response['ok'], response
        return response['data']

    assert call('bridge_connect', client_id='isolated-max-local-mirror')['connected']

    def verify(name, points, faces, uv, pairs, mode, direction, selected=None, level=1,
               center=True, projected=(), rejected=None, tamper=None, repeat_noop=False,
               legacy=False, center_count=None, source_count=None, sample_geometry=False):
        before = call('qz_mirror_fixture_setup', points=points, faces=faces, uv=uv, selected=selected, level=level)
        selection = call('qz_mirror_fixture_selection')
        history = call('qz_mirror_fixture_history')
        expected = [list(row) for row in before['points']]
        for target, source in pairs:
            x, y, z = before['points'][source - 1]
            expected[target - 1] = [-x, y, z]
        for vertex in projected:
            expected[vertex - 1][0] = 0.
        client.mirror_calls[:] = []
        client.tamper, client.legacy = tamper, legacy
        client.patch = client.snapshot = None
        try:
            report = run_mirror(client, 'max', axis='X', direction=direction, mode=mode, center=center)
        finally:
            client.tamper = None
            client.legacy = False
        requests = list(client.mirror_calls)
        snapshot = client.snapshot
        after = call('qz_mirror_fixture_positions')
        assert call('qz_mirror_fixture_selection') == selection, name
        max_error_cm = 0.
        if snapshot is not None:
            assert snapshot['partition_version'] == 4, snapshot.get('partition_version')
        if sample_geometry:
            mesh, = snapshot['meshes']
            assert [[i] + p for i, p in enumerate(points, 1)] == mesh['points'], name
            assert [tuple(sorted(ring)) for ring in faces] == [tuple(sorted(ring)) for ring in mesh['faces']], name
            assert len(mesh['uv']) == (len(faces) if mode == 'uv' else 0), name
        if rejected:
            assert not report['ok'] and rejected in report['error'], (name, report)
            assert requests == (['snapshot', 'apply'] if tamper else ['snapshot']), requests
            assert after == before, name
            assert call('qz_mirror_fixture_history') == history, name
        else:
            moved = sum(a != b for a, b in zip(after['points'], before['points']))
            assert report['ok'] and report['data']['changed_vertices'] == moved, (name, report)
            assert moved == sum(a != b for a, b in zip(expected, before['points'])), (name, moved)
            assert report['data']['target_vertices'] == len(pairs), (name, report)
            assert report['data']['centered_vertices'] == len(projected) and requests == ['snapshot', 'apply'], report
            if center_count is not None:
                assert report['data']['center_vertices'] == center_count, (name, report)
            if source_count is not None:
                assert report['data']['source_vertices'] == source_count, (name, report)
            patch_ids = sorted({target for target, _ in pairs}.union(projected))
            assert client.patch == [[0, i] + expected[i - 1] for i in patch_ids], (name, client.patch)
            assert after['uv'] == before['uv'], name
            for vertex, (actual, wanted, original) in enumerate(zip(after['points'], expected, before['points']), 1):
                for found, goal, start in zip(actual, wanted, original):
                    error = abs(found - goal)
                    max_error_cm = max(max_error_cm, error)
                    if goal == start or vertex in projected:
                        assert found == goal, (name, vertex, actual, wanted)
                    else:
                        assert error <= max(2.0 ** -149, 2.0 ** -23 *
                                            max(abs(start), abs(goal), abs(goal - start))), (name, vertex, error)
            if repeat_noop:
                latest = call('qz_mirror_fixture_history')
                repeated = run_mirror(client, 'max', mode=mode, direction=direction, center=center)
                assert repeated['ok'] and repeated['data']['changed_vertices'] == 0, repeated
                assert repeated['data']['centered_vertices'] == 0 and call('qz_mirror_fixture_history') == latest
                cases.append(dict(name='already_symmetric_no_undo_entry', report=repeated, history=latest))
            assert call('qz_mirror_fixture_history')['levels'] == history['levels'] + bool(moved)
            if moved:
                assert call('qz_mirror_fixture_positions', undo='undo') == before, name
                assert call('qz_mirror_fixture_selection') == selection, name
                assert call('qz_mirror_fixture_positions', undo='redo') == after, name
                assert call('qz_mirror_fixture_selection') == selection, name
        cases.append(dict(name=name, report=report, requests=requests, before=before['points'],
                          after=after['points'], max_error_cm=max_error_cm,
                          snapshot_version=snapshot['partition_version'] if snapshot else None,
                          selection_preserved=True, old_snapshot=3 if legacy else None))

    strip = [(0.8, 0, 0), (-2e-5, 0, .14), (-1.1, .05, 0),
             (0.8, 2, .22), (3e-5, 2., .29), (-1.1, 2.05, .22)]
    strip_faces = [(1, 2, 5, 4), (2, 3, 6, 5)]
    strip_uv = [(u, v) for v in (.15, .85) for u in (0., .5, 1.)]
    subdivided_strip = strip + [(.45, .75, .1)]
    subdivided_faces = [(1, 2, 7), (2, 5, 7), (5, 4, 7), (4, 1, 7), strip_faces[1]]
    quad = [(2e-5, 0, 0), (-3e-5, 0, 0), (-3e-5, 2, 0), (2e-5, 2, 0)]
    quad_uv = [(.9, .15), (.1, .15), (.1, .85), (.9, .85)]
    forward, reverse = 'positive_to_negative', 'negative_to_positive'
    if sample is not None:
        points, faces, uv, partners = _tc_sample(sample)
        seam = [v for v, other in partners.items() if v == other]
        assert seam == [5, 15, 25, 35, 45, 55, 65, 75]
        for direction, sign in ((forward, -1), (reverse, 1)):
            pairs = [(v, partners[v]) for v, point in enumerate(points, 1) if v not in seam and sign * point[0] > 0.]
            assert len(pairs) == 36
            for mode in ('nearest', 'topology', 'uv'):
                for center in (False, True):
                    projected = [v for v in seam if center and points[v - 1][0] != 0.]
                    assert projected == ([35] if center else [])
                    verify('maya_sample_{}_{}_center_{}'.format(mode, direction, center),
                           points, faces, uv, pairs, mode, direction, center=center, projected=projected,
                           source_count=36, center_count=8, sample_geometry=True)

    verify('soft_center_extra_subdivision_reverse', subdivided_strip, subdivided_faces, [],
           [(1, 3), (4, 6), (7, 3)], 'nearest', reverse, projected=(2, 5))
    picks = [('object', None, 1), ('vertices', list(range(1, 7)), 1),
             ('edges', [(1, 2), (2, 3), (2, 5), (4, 5), (5, 6)], 2), ('faces', [1, 2], 4)]
    for selection_kind, selection, level in picks:
        for mode in ('nearest', 'topology', 'uv'):
            for center in (True, False):
                verify('strip_{}_{}_center_{}'.format(selection_kind, mode, center), strip, strip_faces, strip_uv,
                       [(3, 1), (6, 4)], mode, forward, selected=selection, level=level, center=center,
                       projected=(2, 5) if center else (),
                       repeat_noop=selection is None and mode == 'nearest' and center)
    assert call('qz_mirror_fixture_reload')['reloaded']
    verify('soft_center_reverse_after_reload', strip, strip_faces, strip_uv,
           [(1, 3), (4, 6)], 'nearest', reverse, projected=(2, 5))
    verify('soft_center_extra_subdivision_forward', subdivided_strip, subdivided_faces, [],
           [(3, 1), (6, 4)], 'nearest', forward, projected=(2, 5))
    verify('narrow_real_points_positive_side', quad, [(1, 2, 3, 4)], quad_uv, [(1, 2), (4, 3)], 'nearest', reverse)
    verify('off_axis_self_hit_without_complete_face', quad, [(1, 2, 3, 4)], quad_uv,
           [(2, 1)], 'nearest', forward, selected=[1, 2, 3], projected=(3,), center_count=1)
    reuse = [(2., 0., 0.), (-2.2, .02, .05), (-2.3, 1., .1), (2., 1., 0.)]
    verify('no_complete_face_reuses_source', reuse, [(1, 2, 3, 4)], quad_uv,
           [(2, 1), (3, 1)], 'nearest', forward, selected=[1, 2, 3], center_count=0)
    verify('no_complete_face_reverse', quad, [(1, 2, 3, 4)], quad_uv,
           [(1, 2)], 'nearest', reverse, selected=[1, 2])
    islands = [(2., 0, 0), (2.3, 3, 0), (1.5, 1., .5),
               (-2.5, .05, 0), (-2.7, 3.1, 0), (-2., 1.1, .5)]
    verify('two_disconnected_selected_shells', islands, [(1, 2, 3), (4, 6, 5)], [],
           [(4, 1), (5, 2), (6, 3)], 'nearest', forward)
    for mode in ('topology', 'uv'):
        verify('reject_narrow_true_crossing_' + mode, quad, [(1, 2, 3, 4)], quad_uv, [],
               mode, forward, rejected='选区仍有面横跨中线')
        verify('reject_uncovered_selected_point_' + mode, strip, strip_faces, strip_uv, [],
               mode, forward, selected=[1, 2, 3, 4, 5], rejected='需要完整的面')
        verify('reject_uncovered_selected_edges_' + mode, strip, strip_faces, strip_uv, [],
               mode, forward, selected=[(1, 4), (3, 6)], level=2, rejected='需要完整的面')
    for direction in (forward, reverse):
        for center in (True, False):
            verify('all_self_hits_{}_center_{}'.format(direction, center),
                   [(.02, 0., 0.), (-.02, 2., 0.), (0., 4., 0.)], [], [], [], 'nearest', direction,
                   center=center, projected=(1, 2) if center else (), source_count=0, center_count=3)
    verify('reject_old_v3_snapshot', strip, strip_faces, strip_uv, [], 'nearest', forward,
           rejected='宿主镜像分侧协议版本不一致', legacy=True)

    def tamper_center(rows):
        next(row for row in rows if row[:2] == [0, 5])[4] += 1

    verify('reject_tampered_center', strip, strip_faces, strip_uv, [], 'nearest', forward,
           rejected='中线补丁只能', tamper=tamper_center)
    verify('reject_omitted_center', strip, strip_faces, strip_uv, [], 'nearest', forward,
           rejected='恰好覆盖', tamper=lambda rows: rows.pop())

    initial = call('qz_mirror_rollback_setup')
    states = []
    for i, sources in enumerate(((1, 2, 3), (2, 3, 1), (3, 1, 2))):
        if i == 2:
            prior = call('qz_mirror_rollback_state', undo='undo')
            assert prior['points'] == states[0]['points'] and prior['points'] != states[1]['points'], prior
        with tempfile.TemporaryDirectory(prefix='qz-local-mirror-') as directory:
            response = call('local_mirror_max', op='snapshot', directory=directory,
                            axis='X', direction=forward, mode='nearest')
            snapshot = json.loads((Path(directory) / 'snapshot.json').read_text(encoding='utf-8'))
            rows = []
            for group, mesh in enumerate(snapshot['meshes']):
                by_id = {row[0]: row[1:] for row in mesh['points']}
                for target, source in enumerate(sources, 4):
                    x, y, z = by_id[source]
                    rows.append([group, target, -x, y, z])
            (Path(directory) / 'patch.json').write_text(json.dumps(dict(points=rows)), encoding='utf-8')
            apply_args = dict(op='apply', directory=directory, token=response['token'])
            if i < 2:
                assert call('local_mirror_max', **apply_args)['changed_vertices'] == 6
                states.append(call('qz_mirror_rollback_state'))
                continue
            assert call('qz_mirror_rollback_arm')['armed']
            failure = client.call('local_mirror_max', **apply_args)
            assert not failure['ok'] and 'TCP injected failure' in failure['error']
            assert '已恢复并读回核对' in failure['error'], failure
            after = call('qz_mirror_rollback_state')
            assert after['points'] == prior['points'] and after['levels'] == prior['levels']
            assert sorted(after['writes']) == after['selected'] == prior['selected']
            replay = client.call('local_mirror_max', **apply_args)
            assert not replay['ok'] and '顶点镜像快照已失效' in replay['error'], replay
    for command, state in [('undo', initial), ('undo', initial), ('redo', states[0]),
                           ('redo', states[1]), ('redo', states[1])]:
        actual = call('qz_mirror_rollback_state', undo=command)
        assert actual['points'] == state['points'] and actual['selected'] == state['selected'], (command, actual)
    cases.append(dict(name='rollback_on_socket_worker', writes=after['writes'], levels=after['levels'],
                      geometry_restored=True, prior_undo_redo_preserved=True, token_replay_rejected=True))


def main():
    import argparse
    import ctypes
    import hashlib
    from pathlib import Path
    import subprocess
    import time
    import uuid

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sample', type=Path, help='Read-only Maya selection export for the 80-point V4 case.')
    sample = parser.parse_args().sample
    if sample is not None and not sample.is_file():
        parser.error('--sample must be an existing selection export')
    root = Path(__file__).resolve().parents[1]
    out = root / 'build' / 'max-local-mirror' / uuid.uuid4().hex[:8]
    out.mkdir(parents=True)
    maxroot = Path(r'C:\Program Files\Autodesk\3ds Max 2020')
    env = {key: value for key, value in os.environ.items() if not key.startswith(
           ('PYTHON', 'QT_', 'PYSIDE', 'SHIBOKEN', 'ADSK_3DSMAX_'))}
    directories = {'Additional Macros': 'macros', 'Additional Scripts': 'scripts',
                   'Additional Startup Scripts': 'startup', 'MaxData': 'appdata',
                   'PlugCFG': 'plugcfg', 'PlugCFG_ln': 'plugcfg_ln', 'Additional Icons': 'icons',
                   'ProjectFolder': 'project', 'User Settings': 'settings'}
    for location in directories.values():
        (out / location).mkdir()
    env.update(ADSK_3DSMAX_APPDATA_DIR=str(out / 'appdata'),
               ADSK_3DSMAX_USERSETTINGS_DIR=str(out / 'settings'), QZ_MAX_MIRROR_OUTPUT=str(out))
    (out / '3dsmax.ini').write_text('[Directories]\n' + '\n'.join(
        key + '=' + str(out / location) for key, location in directories.items()) + '\n', encoding='ascii')
    (out / 'plugins.ini').write_text('[Directories]\nStandard MAX plug-ins=' + str(maxroot / 'stdplugs') + '\n',
                                     encoding='ascii')
    (out / 'run.py').write_text(
        'import sys\nsys.path[:0] = [' + ascii(str(root)) + ', ' + ascii(str(root / 'tests')) +
        ']\nfrom run_max_local_mirror import begin\nbegin()\n', encoding='ascii')
    prefix = out.as_posix()
    (out / 'run.ms').write_text(
        'global qzBridgeRollout\n(\npython.ExecuteFile @"' + prefix + '/run.py"\n'
        'local deadline = timeStamp() + 100000\n'
        'while not doesFileExist @"' + prefix + '/done" and timeStamp() < deadline do '
        '(windows.processPostedMessages(); python.ExecuteFile @"' + (root / 'max_bridge' / 'worker.py').as_posix() +
        '"; sleep 0.02)\n'
        'try (destroyDialog qzBridgeRollout) catch ()\nquitMAX quiet:true exitCode:0\n)\n', encoding='ascii')

    command = [str(maxroot / '3dsmaxbatch.exe'), str(out / 'run.ms'), '-i', str(out / '3dsmax.ini'),
               '-p', str(out / 'plugins.ini'), '-dm', 'on', '-log', str(out / 'system.log'),
               '-listenerlog', str(out / 'listener.log')]
    ctypes.windll.kernel32.SetErrorMode(0x8003)
    sys.stdout.write(str(out) + '\n')
    sys.stdout.flush()
    tcp_cases = []
    with (out / 'console.log').open('wb') as log:
        process = subprocess.Popen(command, env=env, cwd=maxroot, stdout=log, stderr=subprocess.STDOUT,
                                   creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            deadline = time.monotonic() + 40
            while not (out / 'ready.json').exists():
                if process.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError('isolated Max did not start the bridge')
                time.sleep(.1)
            ready = json.loads((out / 'ready.json').read_text(encoding='utf-8'))
            _tcp(ready['port'], tcp_cases, sample)
            report = dict(ok=True)
        except Exception:
            report = dict(ok=False, error=traceback.format_exc())
        finally:
            (out / 'done').touch()
            try:
                process.wait(timeout=12)
            except subprocess.TimeoutExpired:
                subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'], capture_output=True)
                process.wait(timeout=10)
    native_path = out / 'native.json'
    report['tcp'] = tcp_cases
    if sample is not None:
        report['sample'] = dict(path=str(sample.resolve()), sha256=hashlib.sha256(sample.read_bytes()).hexdigest(),
                                vertices=80, faces=60, uv='synthetic side-aligned Map 1')
    if native_path.exists():
        report['native'] = json.loads(native_path.read_text(encoding='utf-8'))
    report['returncode'] = process.returncode
    report['ok'] = (report['ok'] and process.returncode == 0 and native_path.exists() and
                    all(case['ok'] for case in report['native']['cases'].values()))
    _write(str(out / 'result.json'), report)
    sys.stdout.write(json.dumps(report, indent=2) + '\n')
    return 0 if report['ok'] else 1


if __name__ == '__main__':
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    sys.exit(main())
