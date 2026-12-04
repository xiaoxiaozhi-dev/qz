# -*- coding: utf-8 -*-
"""Max 2020/Python 2.7 destination for the Blender direct-send integration."""
from __future__ import unicode_literals

import io
import json
import os
import sys
import traceback


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
OUTPUT = os.environ['QZ_BLENDER_SKIN_SEND_OUTPUT']


def begin():
    from pymxs import runtime as rt
    from max_bridge import server, start_max

    assert start_max.start(port=0)
    from max_actions.rigging_toolbox import _bones
    from max_actions.skin_weight_clipboard import _read_rows
    from max_actions.skin_weights import _activate

    assert rt.maxOps.isInNonInteractiveMode()
    assert int(rt.maxVersion()[0]) == 22000 and sys.version_info[:2] == (2, 7)
    python_version = sys.version.split()[0]
    with io.open(os.path.join(OUTPUT, 'max-fixture.json'), encoding='utf-8') as stream:
        sample = json.load(stream)
    rt.resetMaxFile(rt.Name('noPrompt'))
    rt.units.SystemType = rt.Name('Inches')
    rt.units.SystemScale = 1.
    names, stale = sample['bones'], sample['extra']
    joints = [rt.Point(name=name, pos=rt.Point3(index, 0, 0)) for index, name in enumerate(names + [stale])]
    other = rt.Dummy(name='UnrelatedSelection')
    current = [None, None]
    vertices = range(1, len(sample['points']) + 1)

    def state():
        node, skin = current
        bones = dict((index, unicode(bone.name)) for index, bone in _bones(rt, skin)) if skin is not None else {}
        rows = _read_rows(rt, skin, vertices, node=node) if bones else {}
        selected = list(rt.selection)
        return dict(rows=[{bones[i]: w for i, w in rows.get(v, {}).items() if w} for v in vertices],
                    selected=node in selected, selection=[unicode(item.name) for item in selected],
                    marker=int(rt.getUserProp(node, 'fixtureMarker')),
                    bones=bones.values(), skin=skin is not None, limit=int(skin.bone_limit) if skin is not None else None)

    def refresh():
        node = current[0]
        rt.snapshotAsMesh(node)
        current[1] = next((modifier for modifier in node.modifiers if rt.isKindOf(modifier, rt.Skin)), None)
        return state()

    def configure(kind, selected=False):
        if current[0] is not None:
            rt.delete(current[0])
        points = [rt.Point3(p[0] * 15, p[1] * 2, p[2] * -40) for p in sample['points']]
        if kind == 'wrong_count':
            points.append(rt.Point3(7, 8, 9))
        faces = rt.Array(rt.Point3(1, 2, 5), rt.Point3(2, 3, 5), rt.Point3(3, 4, 5))
        node = rt.mesh(name=sample['model'], vertices=rt.Array(*points), faces=faces)
        node.position = rt.Point3(14, 8, 90)
        rt.setUserProp(node, 'fixtureMarker', 7)
        skin = None
        if kind in ('partial', 'source'):
            skin = rt.Skin()
            rt.addModifier(node, skin)
            _activate(rt, node, skin)
            active_bones = joints[:3] if kind == 'source' else (joints[0], joints[3])
            for joint in active_bones:
                rt.skinOps.addBone(skin, joint, 1)
            rows = sample['rows'] if kind == 'source' else ((0., 1.),) * len(vertices)
            for vertex, row in zip(vertices, rows):
                pairs = [(i, value) for i, value in enumerate(row, 1) if value]
                rt.skinOps.ReplaceVertexWeights(skin, vertex, rt.Array(*(i for i, _ in pairs)),
                                                 rt.Array(*(w for _, w in pairs)))
            if kind == 'partial':
                skin.bone_limit = 1
        elif kind == 'empty_skin':
            skin = rt.Skin()
            rt.addModifier(node, skin)
        current[:] = node, skin
        if selected is None:
            rt.clearSelection()
        else:
            rt.select(node if selected else other)
        return state()

    def change(kind, enable):
        if kind == 'missing':
            joints[1].name = 'Unavailable' if enable else names[1]
        elif kind == 'ambiguity':
            joints[3].name = names[0] if enable else stale
        elif kind == 'geometry':
            current[0].position = rt.Point3(14, 8, 150 if enable else 90)
        return dict(done=True)

    configure('source', True)
    server.ACTIONS.update(test_transfer_state=refresh, test_transfer_configure=configure, test_transfer_change=change)
    port = server._server_sock.getsockname()[1]
    with io.open(os.path.join(OUTPUT, 'max.port'), 'w', encoding='ascii') as stream:
        stream.write(unicode(port))


try:
    begin()
except BaseException:
    with io.open(os.path.join(OUTPUT, 'max-error.txt'), 'w', encoding='utf-8') as stream:
        stream.write(traceback.format_exc().decode('utf-8', 'replace'))
    raise
