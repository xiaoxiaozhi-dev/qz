# -*- coding: utf-8 -*-
"""Disposable Max 2020 direct-transfer contract fixture."""
from __future__ import unicode_literals

import os
import tempfile
import json
import socket
import threading
import time


def run(rt):
    from max_bridge.server import reload_actions
    assert rt.maxOps.isInNonInteractiveMode()
    reload_actions()
    from max_actions import skin_transfer_in as receiver, skin_weight_clipboard as clip
    from max_actions.skin_transfer_out import export_direct
    from max_actions.skin_weights import _activate
    from max_actions.rigging_toolbox import _bones

    directory = tempfile.mkdtemp(prefix='qz-skin-transfer-')
    names = ['Upper Arm', 'Joint.End', '骨骼']
    encoded = ['UpperFBXASC032Arm', 'JointFBXASC046End', 'FBXASC233FBXASC170FBXASC168FBXASC233FBXASC170FBXASC188']
    vertices = [(0, 0, 0), (13, 4, 2), (1, 19, 5), (2, 3, 27)]
    r = rt.Array
    p = rt.Point3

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
    metadata = export_direct(directory)
    assert metadata['bone_names'] == names, metadata
    assert set(os.listdir(directory)) == {'mesh-0.weights'}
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

    from max_bridge import server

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
                rollback_after_bone_add=True)
