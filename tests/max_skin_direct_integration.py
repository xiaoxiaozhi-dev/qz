# -*- coding: utf-8 -*-
"""Disposable Max 2020 direct-transfer contract fixture."""
from __future__ import unicode_literals

import os
import shutil
import tempfile
import json
import socket
import struct
import threading
import time


def run(rt):
    from max_bridge import server
    assert rt.maxOps.isInNonInteractiveMode()
    server.reload_actions()
    from max_actions import skin_transfer_in as receiver, skin_transfer_out as exporter, skin_weight_clipboard as clip
    from max_actions.skin_weights import _activate
    from max_actions.rigging_toolbox import _bones

    directory = tempfile.mkdtemp(prefix='qz-skin-transfer-')
    names = ['Upper Arm', 'Joint.End', '骨骼']
    encoded = ['UpperFBXASC032Arm', 'JointFBXASC046End', 'FBXASC233FBXASC170FBXASC168FBXASC233FBXASC170FBXASC188']
    vertices = [(0, 0, 0), (13, 4, 2), (1, 19, 5), (2, 3, 27)]
    r = rt.Array
    p = rt.Point3

    def request(action, **params):
        listener = socket.socket()
        listener.bind(('127.0.0.1', 0))
        listener.listen(1)
        peer = socket.create_connection(listener.getsockname(), 5)
        conn, _ = listener.accept()
        listener.close()
        worker = threading.Thread(target=server.handle_client, args=(conn,))
        worker.daemon = True
        worker.start()
        try:
            peer.sendall(json.dumps(dict(action=action, params=params)).encode('utf-8') + b'\n')
            deadline = time.time() + 5
            while worker.is_alive() and time.time() < deadline:
                server.drain()
                worker.join(.005)
            assert not worker.is_alive(), action
            return json.loads(peer.makefile('rb').readline().decode('utf-8'))
        finally:
            peer.close()

    def mesh(label, bone_names, position):
        node = rt.mesh(name=label, vertices=r(*(p(*v) for v in vertices)),
                       faces=r(p(1, 2, 3), p(2, 4, 3)))
        node.pos = position
        skin = rt.Skin()
        rt.addModifier(node, skin)
        _activate(rt, node, skin)
        for name in bone_names:
            rt.skinOps.addBone(skin, rt.Dummy(name=name), 1)
        return node, skin

    src, skin = mesh('Source', names, p(2, 3, 4))
    expected = {1:{1:1.}, 2:{1:.25, 2:.75}, 3:{2:.4, 3:.6}, 4:{1:.2, 2:.3, 3:.5}}
    clip._replace(rt, skin, expected)
    skin.enableDQ = False
    metadata = exporter.export_direct(directory)
    assert metadata['bone_names'] == names, metadata
    assert set(os.listdir(directory)) == {'mesh-0.weights'}
    with open(os.path.join(directory, 'mesh-0.weights'), 'rb') as stream:
        original_weights = stream.read()

    def maya_export(method, expected_dq=None, failure=None, destination='maya'):
        exchange = tempfile.mkdtemp(prefix='qz-skin-transfer-')
        try:
            options = {'destination': destination} if destination is not None else {}
            response = request('skin_weights_export_direct_max', directory=exchange, **options)
            if failure is not None:
                assert not response['ok'] and failure in response['error'], response
                return
            assert response['ok'], response
            data = response['data']
            assert data['skinning_method'] == method and data['bone_names'] == names, data
            assert set(os.listdir(exchange)) == ({'mesh-0.weights'} if expected_dq is None else
                                                 {'mesh-0.weights', 'mesh-0.dq'})
            with open(os.path.join(exchange, 'mesh-0.weights'), 'rb') as stream:
                assert stream.read() == original_weights
            if expected_dq is not None:
                with open(os.path.join(exchange, 'mesh-0.dq'), 'rb') as stream:
                    assert struct.unpack('<4d', stream.read()) == expected_dq
            return data['skinning_method']
        finally:
            shutil.rmtree(exchange)

    skin.enableDQ = True
    for vertex in range(1, 5):
        rt.skinOps.setVertexDQWeight(skin, vertex, 0.)
    zero_blend = maya_export(2, (0., 0., 0., 0.))
    dq = (0., .25, .75, 1.)
    for vertex, value in enumerate(dq, 1):
        rt.skinOps.setVertexDQWeight(skin, vertex, value)
    mixed = maya_export(2, dq)
    skin.enableDQ = False
    assert tuple(rt.skinOps.getVertexDQWeight(skin, vertex, node=src) for vertex in range(1, 5)) == dq
    linear = maya_export(0)
    maya_export(None, failure='包含 DQ 权重', destination=None)
    for enable_dq in (False, True):
        skin.enableDQ = enable_dq
        rt.skinOps.unNormalizeVertex(skin, 1, True)
        maya_export(None, failure='Max 顶点 1 已标记为未归一化')
        rt.skinOps.unNormalizeVertex(skin, 1, False)
    assert tuple(rt.skinOps.getVertexDQWeight(skin, vertex, node=src) for vertex in range(1, 5)) == dq

    native_capture = exporter._capture

    def capture_bad_row(runtime, folder, entry, include_dq):
        native_capture(runtime, folder, entry, include_dq)
        with open(os.path.join(folder, 'mesh-0.weights'), 'r+b') as stream:
            stream.seek(24)  # Vertex 2, three doubles per row.
            stream.write(struct.pack('<3d', *bad_row))

    bad_rows = [((float('nan'), 1., 0.), '的普通权重包含非有限数'),
                ((float('inf'), 1., 0.), '的普通权重包含非有限数'),
                ((-.125, 1., .125), '的普通权重包含负权重'),
                ((1.125, 0., 0.), '的普通权重包含大于 1 的权重'),
                ((0., 0., 0.), '的普通权重全部为 0'),
                ((.375, .5, 0.), '的普通权重和为 0.875')]
    exporter._capture = capture_bad_row
    try:
        for bad_row, reason in bad_rows:
            maya_export(None, failure='Max 顶点 2 ' + reason)
    finally:
        exporter._capture = native_capture
    rt.delete(src)
    for name in names:
        rt.delete(rt.getNodeByName(name))

    node, skin = mesh('Target', [encoded[0], 'Extra'], p(27, 3, 11))
    for name in encoded[1:]:
        rt.Dummy(name=name)
    original = {i:{2:1.} for i in range(1, 5)}
    clip._replace(rt, skin, original)
    skin.bone_limit = 1
    source = dict(metadata, name='Target')
    other = rt.Dummy(name='Other')
    rt.select(other)

    def send(payload=source, target=None):
        return request('skin_weights_receive_transfer', directory=directory,
                       source=payload, target=target or receiver.target_transfer(source))

    def read():
        current = list(node.modifiers)[0]
        return current, clip._read_rows(rt, current, original, node=node)

    rejected = send(dict(source, bone_names=[names[0], 'Unavailable', names[2]]))
    assert rejected['ok'] is False and '场景缺少骨骼' in rejected['error'], rejected
    assert 'ascii' not in rejected['error'] and read()[1] == original

    rejected = send(target=dict(receiver.target_transfer(source), node=0))
    assert rejected['ok'] is False and '预检已失效' in rejected['error'], rejected
    assert read()[1] == original

    write = receiver._write_weights
    calls = []
    def fail_first(runtime, obj, modifier, rows, force=False):
        calls.append(True)
        write(runtime, obj, modifier, rows, force=force)
        if len(calls) == 1:
            raise RuntimeError('injected failure after add and write')
    receiver._write_weights = fail_first
    try:
        rejected = send()
        assert rejected['ok'] is False and 'injected failure' in rejected['error'], rejected
    finally:
        receiver._write_weights = write
    skin, weights = read()
    assert weights == original and skin.bone_limit == 1
    assert [unicode(bone.name) for _, bone in _bones(rt, skin)] == [encoded[0], 'Extra']

    _activate(rt, node, skin)
    rt.skinOps.WeightTool(skin)
    rt.skinOps.buttonWeightTable(skin)
    assert rt.skinOps.isWeightToolOpen(skin) and rt.skinOps.isWeightTableOpen(skin)
    result = send()
    assert result['ok'] and result['data']['name'] == 'Target' and result['data']['vertices'] == 4, result
    assert result['data']['added_bones'] == 2 and result['data']['bone_limit'] >= 3
    assert not rt.skinOps.isWeightToolOpen(skin) and not rt.skinOps.isWeightTableOpen(skin)
    rt.select(other)
    rt.snapshotAsMesh(node)
    _, weights = read()
    actual_names = dict((i, unicode(bone.name)) for i, bone in _bones(rt, skin))
    actual = dict((v, {actual_names[k]: w for k, w in row.items() if w}) for v,row in weights.items())
    assert all(clip.rows_equal(actual[v], {encoded[i - 1]: w for i, w in row.items()})
               for v, row in expected.items()), actual
    assert 'Extra' in actual_names.values()
    return dict(directory=directory, source=metadata, expected=expected, tcp=True,
                maya_export=dict(linear_with_dormant_dq=linear, mixed=mixed, zero_blend=zero_blend,
                                 dq=dq, unnormalized_rejected=True, legacy_dq_rejected=True,
                                 ordinary_row_diagnostics=len(bad_rows)),
                rollback_after_bone_add=True)
