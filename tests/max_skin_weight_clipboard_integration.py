# -*- coding: utf-8 -*-
"""Run in a disposable Max batch session."""
from __future__ import division, unicode_literals


def run(rt):
    from max_bridge.server import dispatch, reload_actions

    assert rt.maxOps.isInNonInteractiveMode()
    assert 'skin_weight_clipboard_max' in reload_actions()
    # Use the registered module after reload.
    from max_actions import skin_weight_clipboard as clip
    from max_actions.skin_weights import _activate

    def call(op, ok=True, mode='bind'):
        result = dispatch('skin_weight_clipboard_max', op=op, mode=mode)
        if result.get('ok') and result['data'].get('error'):
            result = dict(ok=False, error=result['data']['error'])
        assert result['ok'] == ok, result
        if ok:
            return result['data']
        error = result['error']
        return error.decode('utf-8') if isinstance(error, bytes) else error

    a, b, old = [rt.Dummy(name=name) for name in ('BlendA', 'BlendB', 'Legacy')]

    def strip(name, xs, bones, isolated=False, gap=None, origin=None):
        points = [rt.Point3(x, y, 0) for x in xs for y in (0, 1)]
        faces = []
        for i in range(1, len(points) - 1, 2):
            if (i - 1) // 2 == gap:
                continue
            faces.extend((rt.Point3(i, i+2, i+1), rt.Point3(i+1, i+2, i+3)))
        if isolated:
            points.extend((rt.Point3(0, 3, 0), rt.Point3(0, 4, 0), rt.Point3(1, 5, 0)))
            faces.append(rt.Point3(len(points)-2, len(points)-1, len(points)))
        node = rt.mesh(name=name, vertices=rt.Array(*points), faces=rt.Array(*faces))
        if origin is not None:
            node.pos = origin
        skin = rt.Skin()
        rt.addModifier(node, skin)
        _activate(rt, node, skin)
        for bone in bones:
            rt.skinOps.addBone(skin, bone, 1)
        return node, skin

    def select(node, skin, ids):
        _activate(rt, node, skin)
        rt.subObjectLevel = 1
        bits = rt.execute('#{%s}' % ','.join(str(i) for i in ids))
        rt.skinOps.SelectVertices(skin, bits)
        assert clip._selection(rt)[3] == tuple(ids)

    src, skin = strip('Source', [0, 1], (a, b, old), isolated=True)
    select(src, skin, range(1, 6))
    source_rows = {1:{1:1.}, 2:{1:1.}, 3:{2:1.}, 4:{2:1.}, 5:{2:1.}, 6:{3:1.}, 7:{3:1.}}
    clip._replace(rt, skin, source_rows)
    source_rows = clip._read_rows(rt, skin, source_rows)
    assert call('copy')['count'] == 5
    # Same-mesh paste still uses the frozen source snapshot.
    clip._replace(rt, skin, {i:{3:1.} for i in range(1, 8)})
    assert all(clip.rows_equal(row, {3:1.}) for row in clip._read_rows(rt, skin, range(1, 8)).values()), clip._read_rows(rt, skin, range(1, 8))
    assert call('paste')['count'] == 5
    restored = clip._read_rows(rt, skin, range(1, 6))
    assert all(clip.rows_equal(restored[i], source_rows[i]) for i in restored), restored

    src.pos = rt.Point3(100, 0, 0)
    xs = [i/12 for i in range(13)]
    target, skin = strip('Target', xs, (a, b, old), isolated=True)
    select(target, skin, range(1, 28))
    original = {i:{3:1.} for i in range(1, 30)}
    original[28] = {1:.25, 3:.75}
    clip._replace(rt, skin, original)
    skin.bone_limit = 1
    error = call('paste', ok=False)
    assert '上限为 1' in error and '最多 2 个影响' in error, error
    assert clip._read_rows(rt, skin, original) == original and skin.bone_limit == 1
    skin.bone_limit = 2
    save_selection = clip._selection
    checks = []
    def changed_selection(runtime):
        context = save_selection(runtime)
        checks.append(True)
        if len(checks) == 3:
            return context[:3] + (context[3][:-1],)
        return context
    clip._selection = changed_selection
    try:
        assert '顶点选区已变化' in call('paste', ok=False)
    finally:
        clip._selection = save_selection
    assert len(checks) == 3 and clip._read_rows(rt, skin, original) == original
    saved_replace = clip._replace
    attempts = []
    def fail_once(runtime, modifier, rows):
        attempts.append(True)
        if len(attempts) == 1:
            first = min(rows)
            saved_replace(runtime, modifier, {first:rows[first]})
            raise RuntimeError('injected write failure')
        saved_replace(runtime, modifier, rows)
    clip._replace = fail_once
    try:
        failure = call('paste', ok=False)
        assert 'injected write failure' in failure
    finally:
        clip._replace = saved_replace
    assert clip._read_rows(rt, skin, original) == original
    assert skin.bone_limit == 2
    assert clip._selection(rt)[3] == tuple(range(1, 28))
    assert not any(rt.skinOps.isUnNormalizeVertex(skin, i) for i in original)
    rt.skinOps.WeightTool(skin)
    rt.skinOps.buttonWeightTable(skin)
    assert rt.skinOps.isWeightToolOpen(skin) and rt.skinOps.isWeightTableOpen(skin)
    report = call('paste')
    assert not rt.skinOps.isWeightToolOpen(skin) and not rt.skinOps.isWeightTableOpen(skin)
    actual = clip._read_rows(rt, skin, original)
    for vertex in range(1, 27):
        x = xs[(vertex-1)//2]
        assert clip.rows_equal(actual[vertex], {1:1-x, 2:x}), actual[vertex]
        assert actual[vertex].get(3, 0.) == 0.
    assert actual[27] == {2:1.}
    assert actual[28] == original[28] and actual[29] == original[29]
    assert skin.bone_limit == 2 and clip._selection(rt)[3] == tuple(range(1, 28))
    import math
    before = rt.snapshotAsMesh(target)
    b.rotation = rt.quat(65., rt.Point3(0, 0, 1))
    bent = rt.snapshotAsMesh(target)
    error = 0.
    for vertex in range(1, 27):
        x = xs[(vertex-1)//2]
        pos = rt.getVert(before, vertex)
        angle = math.radians(65.)
        rotated = rt.Point3(pos.x*math.cos(angle)-pos.y*math.sin(angle),
                            pos.x*math.sin(angle)+pos.y*math.cos(angle), pos.z)
        expected = pos*(1-x) + rotated*x
        error = max(error, float(rt.distance(expected, rt.getVert(bent, vertex))))
    assert error < 1e-5, error
    select(target, skin, (13,))
    assert clip.rows_equal(clip._read_rows(rt, skin, (13,))[13], {1:.5, 2:.5}), clip._read_rows(rt, skin, (13,))
    skin.bone_limit = 1
    assert call('copy')['count'] == 1  # Two source influences with bone_limit == 1.
    skin.bone_limit = 2
    select(target, skin, (14,))
    call('paste')
    assert clip.rows_equal(clip._read_rows(rt, skin, (14,))[14], {1:.5, 2:.5})
    assert skin.bone_limit == 2
    select(src, clip._skin(rt, src), range(1, 6))
    src.pos = rt.Point3(0, 0, 0)
    clip._replace(rt, clip._skin(rt, src), {i:source_rows[i] for i in range(1, 6)})
    call('copy')

    a1, b1, b2 = [rt.Dummy() for _ in range(3)]
    a1.name, b1.name, b2.name = a.name, b.name, b.name
    for label, bones, message in (
            ('NearestTie', (a1, old), '最近绑定骨骼无法唯一分辨'),
            ('DuplicateName', (a1, b1, b2, old), '骨骼名称不唯一')):
        node, modifier = strip(label, [0, 1], bones)
        select(node, modifier, range(1, 5))
        before = clip._read_rows(rt, modifier, range(1, 5))
        assert message in call('paste', ok=False)
        assert clip._read_rows(rt, modifier, before) == before

    select(target, skin, (1,))
    assert call('copy')['count'] == 1
    select(target, skin, (2,))
    assert call('paste')['count'] == 1
    assert clip.rows_equal(clip._read_rows(rt, skin, (2,))[2], {1:1.})
    # At x=.5 the selected neighbor at x=1 votes for the larger source key.
    # With that neighbor deselected, the same point uses the smaller key.
    for triangles in (False, True):
        source_x = [0, 0.25, .75, 1] if triangles else [0, 1]
        source, modifier = strip('TieSource', source_x, (a, b, old), gap=1 if triangles else None)
        source_ids = tuple(range(1, 9)) if triangles else (1, 3)
        select(source, modifier, source_ids)
        clip._replace(rt, modifier, {i:{(1 if i <= (4 if triangles else 2) else 2):1.}
                                     for i in source_ids})
        call('copy')
        target_z, target_skin = strip('TieTarget', [.5, 1], (a, b, old))
        select(target_z, target_skin, (1, 3))
        clip._replace(rt, target_skin, {i:{3:1.} for i in range(1, 5)})
        result = call('paste')
        assert result['neighbor_resolved'] == 1 and result['key_resolved'] == 0, result
        assert clip._read_rows(rt, target_skin, range(1, 5)) == {1:{2:1.}, 2:{3:1.}, 3:{2:1.}, 4:{3:1.}}
        select(target_z, target_skin, (1,))
        result = call('paste')
        assert result['neighbor_resolved'] == 0 and result['key_resolved'] == 1, result
        assert clip._read_rows(rt, target_skin, (1,))[1] == {1:1.}

    from collections import OrderedDict
    options = [((1,), {1:1.}), ((2,), {2:1.})]
    vertices = [(1, options), (2, options), (3, [((3,), {1:.5, 2:.5})])]
    first = clip.resolve(OrderedDict(vertices), [0, 1, 2])
    second = clip.resolve(OrderedDict(reversed(vertices)), [2, 1, 0])
    assert first == second and first[1:] == (0, 2) and first[0][1] == first[0][2] == {1:1.}
    points = {1:(0,0,0), 2:(2,0,0), 3:(0,2,0), 4:(.5,.5,2)}
    sampler = clip.Sampler(points, [(1,2,3)], {1:{1:1.}, 2:{1:1.}, 3:{1:1.}, 4:{2:1.}})
    assert sampler.candidates((.5,.5,1)) == [((1,2,3), {1:1.})]
    assert sampler.candidates((.5,.5,1.1)) == [((4,), {2:1.})]
    report['bend_max_error'] = error
    # Time the normal action on a larger dense target with two influences.
    select(src, clip._skin(rt, src), range(1, 5))
    src.pos = rt.Point3(0, 0, 0)
    clip._replace(rt, clip._skin(rt, src), {i:source_rows[i] for i in range(1, 5)})
    call('copy')
    dense, dense_skin = strip('TimingTarget', [i/499 for i in range(500)], (a, b, old))
    select(dense, dense_skin, range(1, 1001))
    clip._replace(rt, dense_skin, {i:{3:1.} for i in range(1, 1001)})
    report['timing_1000'] = call('paste')

    source_bone = rt.Dummy(name='OriginalBone', pos=rt.Point3(10, 0, 0))
    src, src_skin = strip('ReferenceSource', [0, 1], (source_bone,))
    select(src, src_skin, (1,))
    clip._replace(rt, src_skin, {1:{1:1.}})
    call('copy')
    source_bone.name = 'RenamedAfterCopy'
    source_bone.pos = rt.Point3(30, 0, 0)
    near = rt.Dummy(name='NearestReference', pos=rt.Point3(10, 0, 0))
    far = rt.Dummy(name='NearCurrentPose', pos=rt.Point3(30, 0, 0))
    node, modifier = strip('ReferenceTarget', [0, 1], (near, far))
    select(node, modifier, (1,))
    clip._replace(rt, modifier, {1:{2:1.}})
    near.pos = rt.Point3(50, 0, 0)
    call('paste')
    assert clip._read_rows(rt, modifier, (1,)) == {1:{1:1.}}

    # Both source bones rotate together, preserving a straight strip. The
    # target x=.5 projects to .5*cos(30 degrees) on its posed bottom edge.
    origin = rt.Point3(0, 0, 0)
    left, right = [rt.Dummy(name=name, pos=origin) for name in ('PoseLeft', 'PoseRight')]
    source, src_skin = strip('PoseSource', [0, 1], (left, right), origin=origin)
    fleft, fright = [rt.Dummy() for _ in range(2)]
    fleft.name, fright.name = left.name, right.name
    target, dst_skin = strip('PoseTarget', [.5, .75], (fleft, fright, old), origin=origin)
    select(source, src_skin, range(1, 5))
    clip._replace(rt, src_skin, {1:{1:1.}, 2:{1:1.}, 3:{2:1.}, 4:{2:1.}})
    turn = rt.quat(30., rt.Point3(0, 0, 1))
    left.rotation = right.rotation = turn
    rt.sliderTime = 10
    source_points, _ = clip._current_points(rt, *clip._selection(rt))
    assert rt.distance(rt.Point3(*source_points[3]), rt.Point3(.8660254, .5, 0)) < 1e-5, source_points
    assert call('copy', mode='current')['clipboard_mode'] == 'current'
    assert int(rt.sliderTime.ticks) == 10 * int(rt.ticksPerFrame)
    rt.sliderTime = 20
    left.rotation = right.rotation = rt.quat(0., rt.Point3(0, 0, 1))
    select(target, dst_skin, (1,))
    original = {i:{3:1.} for i in range(1, 5)}
    clip._replace(rt, dst_skin, original)
    assert '重新复制' in call('paste', ok=False)
    call('paste', mode='current')
    posed = clip._read_rows(rt, dst_skin, original)
    assert abs(posed[1][2] - .5 * math.cos(math.radians(30))) < 1e-5, posed
    assert all(posed[i] == original[i] for i in (2, 3, 4))
    assert int(rt.sliderTime.ticks) == 20 * int(rt.ticksPerFrame) and clip._selection(rt)[3] == (1,)
    assert list(target.modifiers) == [dst_skin] and dst_skin.enabled
    select(source, src_skin, range(1, 5))
    call('copy')
    select(target, dst_skin, (1,))
    assert '重新复制' in call('paste', mode='current', ok=False)
    call('paste')
    assert abs(clip._read_rows(rt, dst_skin, (1,))[1][2] - .5) < 1e-5
    select(source, src_skin, range(1, 5))
    call('copy', mode='current')
    select(target, dst_skin, (1,))
    for extra in (rt.Tessellate(), rt.Turn_to_Poly()):
        rt.addModifier(target, extra)
        select(target, dst_skin, (1,))
        evaluated_count = int(rt.getNumVerts(rt.snapshotAsMesh(target)))
        assert (evaluated_count == 4) == (rt.classOf(extra) == rt.Turn_to_Poly)
        before = clip._read_rows(rt, dst_skin, original)
        assert '修改器栈' in call('paste', mode='current', ok=False)
        assert clip._read_rows(rt, dst_skin, original) == before
        assert list(target.modifiers) == [extra, dst_skin]
        rt.deleteModifier(target, extra)
    select(target, dst_skin, (1,))
    close_windows = clip._close_weight_windows
    before = clip._read_rows(rt, dst_skin, original)
    for change, reset in (
            (lambda: setattr(rt, 'sliderTime', 21), lambda: setattr(rt, 'sliderTime', 20)),
            (lambda: setattr(target, 'pos', rt.Point3(1, 0, 0)),
             lambda: setattr(target, 'pos', origin))):
        def change_at_write(runtime, modifier):
            close_windows(runtime, modifier)
            change()
        clip._close_weight_windows = change_at_write
        try:
            assert '已变化' in call('paste', mode='current', ok=False)
            assert clip._read_rows(rt, dst_skin, original) == before
        finally:
            clip._close_weight_windows = close_windows
            reset()
    report['bind_pose_weight'] = .5
    report['current_pose_weight'] = posed[1][2]
    return report
