# -*- coding: utf-8 -*-
"""Session-local Skin vertex clipboard for Max 2020 and newer."""
from __future__ import unicode_literals

import sys
import time

from max_actions._skin_clipboard_sampling import Sampler, resolve, rows_equal
from max_actions.rigging_toolbox import _batch_redraw, _bones, _skin
from max_actions.skin_weight_geometry import _finite, _xyz, input_geometry
from max_actions.skin_transfer import _close_weight_windows
from max_actions.skin_weights import _activate
from max_bridge.server import register_action

try:
    text_type = unicode
except NameError:
    text_type = str

_CLIPBOARD = '_qz_max_skin_selection_clipboard_v3'


def _selection(rt):
    selected = list(rt.selection)
    if (len(selected) != 1 or rt.getCommandPanelTaskMode() != rt.Name('modify')
            or int(rt.subObjectLevel or 0) != 1):
        raise ValueError('请选择一个模型，并进入活动 Skin 修改器的顶点层级')
    node = selected[0]
    skin = _skin(rt, node)
    if rt.modPanel.getCurrentObject() != skin:
        raise ValueError('请激活模型的 Skin 修改器')
    count = int(rt.skinOps.GetNumberVertices(skin))
    is_selected = rt.skinOps.IsVertexSelected
    ids = tuple(i for i in range(1, count + 1) if is_selected(skin, i))
    if not ids:
        raise ValueError('Skin 没有选中顶点')
    return node, skin, count, ids


def _points(rt, node, skin, count, ids):
    points, faces = input_geometry(rt, node, skin, count)
    transform = node.objectTransform
    selected = {i: _xyz(rt.Point3(*points[i - 1]) * transform) for i in ids}
    if not all(_finite(v) for point in selected.values() for v in point):
        raise ValueError('顶点坐标包含非有限数')
    return selected, faces


def _current_points(rt, node, skin, count, ids):
    # Skin alone preserves incoming vertex indices. Comparing face arrays
    # cannot establish this for arbitrary modifiers (e.g. isolated vertices).
    base = node.baseObject
    if (list(node.modifiers) != [skin] or not skin.enabled or
            rt.classOf(base) not in (rt.Editable_mesh, rt.Editable_Poly)):
        raise ValueError('当前姿势要求可编辑网格或多边形，且修改器栈仅有一个已启用的 Skin')
    original = base.mesh
    evaluated = rt.snapshotAsMesh(node)
    if int(rt.getNumVerts(original)) != count or int(rt.getNumVerts(evaluated)) != count:
        raise ValueError('当前姿势网格与 Skin 顶点编号不一致')
    face_count = int(rt.getNumFaces(original))
    if face_count != int(rt.getNumFaces(evaluated)):
        raise ValueError('当前姿势网格与 Skin 输入拓扑不一致')
    faces = []
    for i in range(1, face_count + 1):
        face = _xyz(rt.getFace(original, i))
        if face != _xyz(rt.getFace(evaluated, i)):
            raise ValueError('当前姿势网格与 Skin 输入拓扑或顶点编号不一致')
        faces.extend(int(v) - 1 for v in face)
    points = {i: _xyz(rt.getVert(evaluated, i)) for i in ids}
    if not all(_finite(v) for point in points.values() for v in point):
        raise ValueError('当前姿势顶点坐标包含非有限数')
    return points, faces


def _read_rows(rt, skin, ids, **context):
    ops = rt.skinOps
    count, get_id, weight = ops.GetVertexWeightCount, ops.GetVertexWeightBoneID, ops.GetVertexWeight
    return {i: {int(get_id(skin, i, j, **context)): float(weight(skin, i, j, **context))
                for j in range(1, int(count(skin, i, **context)) + 1)} for i in ids}


def _replace(rt, skin, rows):
    ops = rt.skinOps
    replace, normalize = ops.ReplaceVertexWeights, ops.unNormalizeVertex
    for vertex, row in sorted(rows.items()):
        pairs = sorted(row.items())
        normalize(skin, vertex, True)
        try:
            replace(skin, vertex, rt.Array(*(bone for bone, _ in pairs)),
                    rt.Array(*(weight for _, weight in pairs)))
        finally:
            normalize(skin, vertex, False)


def _identity(rt, node, bone):
    position = _xyz(rt.skinUtils.GetBoneBindTM(node, bone).translationPart)
    if not all(_finite(value) for value in position):
        raise ValueError('骨骼绑定参考位置无效：' + text_type(bone.name))
    return int(rt.getHandleByAnim(bone)), text_type(bone.name).lower(), position


def _normalized(row):
    total = sum(row.values())
    if not row or not _finite(total) or any(not _finite(w) or w < 0 for w in row.values()):
        raise ValueError('顶点权重包含无效值')
    if abs(total - 1.) > 1e-5:
        raise ValueError('仅支持已归一化的普通骨骼权重')
    return {bone: weight / total for bone, weight in row.items() if weight > 0.}


def _capture(rt, node, skin, ids, points, faces):
    weights = {i: _normalized(row) for i, row in _read_rows(rt, skin, ids).items()}
    used = {bone for row in weights.values() for bone in row}
    bones = {i: _identity(rt, node, bone) for i, bone in _bones(rt, skin) if i in used}
    rows = {i: {bones[bone]: w for bone, w in row.items()}
            for i, row in weights.items()}
    triangles = []
    for offset in range(0, len(faces), 3):
        face = tuple(v + 1 for v in faces[offset:offset + 3])
        if all(v in points for v in face):
            triangles.append(face)
    return Sampler(points, triangles, rows)


def _map_bones(rt, node, skin, sources):
    by_name = {}
    bones = _bones(rt, skin)
    for index, bone in bones:
        name = text_type(bone.name).lower()
        by_name.setdefault(name, []).append(index)
    mapping = {}
    positions = None
    for source in sorted(sources):
        _, name, point = source
        named = by_name.get(name, ())
        if len(named) > 1:
            raise ValueError('目标 Skin 骨骼名称不唯一：' + name)
        if named:
            mapping[source] = named[0]
            continue
        if not bones:
            raise ValueError('目标 Skin 没有已绑定骨骼')
        if positions is None:
            positions = [(index, _identity(rt, node, bone)[2]) for index, bone in bones]
        distances = sorted((sum((a - b)**2 for a, b in zip(point, pos)), index)
                           for index, pos in positions)
        distance, index = distances[0]
        if len(distances) > 1 and abs(distances[1][0] - distance) <= max(1e-12, distance * 1e-7):
            raise ValueError('最近绑定骨骼无法唯一分辨：' + name)
        mapping[source] = index
    if len(set(mapping.values())) != len(mapping):
        raise ValueError('多个源骨骼匹配到同一目标骨骼')
    return mapping


def _apply(rt, node, skin, rows, original):
    import pymxs

    def matches(expected):
        actual = _read_rows(rt, skin, expected)
        return all(not any(w > 0 for bone, w in actual[i].items() if bone not in row)
                   and rows_equal(actual[i], row) and not rt.skinOps.isUnNormalizeVertex(skin, i)
                   for i, row in expected.items())

    failure = None
    limit = int(skin.bone_limit)
    def write(weights):
        with _batch_redraw(rt):
            _replace(rt, skin, weights)

    with pymxs.undo(True, 'Qz Paste Skin Selection'):
        try:
            write(rows)
            if int(skin.bone_limit) != limit or not matches(rows):
                raise RuntimeError('写回的权重或影响骨骼与预期不符')
        except Exception as exc:
            # Restore explicitly before leaving the undo block. Max 2020 can
            # invalidate modifier references when undo handles an exception.
            failure = text_type(exc)
            try:
                _activate(rt, node, skin)
                write(original)
                restored = int(skin.bone_limit) == limit and matches(original)
            except Exception:
                restored = False
            failure += '；已恢复并读回核验' if restored else '；恢复未能验证，请检查目标选区'
    if failure is not None:
        raise RuntimeError(failure)


@register_action('skin_weight_clipboard_max')
def skin_weight_clipboard(op, mode='bind'):
    try:
        return _clipboard_operation(op, mode)
    except (ValueError, RuntimeError) as exc:
        message = exc.args[0] if exc.args else text_type(exc)
        if isinstance(message, bytes):
            message = message.decode('utf-8', 'replace')
        return dict(error=text_type(message))


def _clipboard_operation(op, mode):
    from pymxs import runtime as rt

    if op not in ('copy', 'paste'):
        raise ValueError('未知的蒙皮剪贴板操作')
    if mode not in ('bind', 'current'):
        raise ValueError('未知的匹配位置')
    start = time.time()
    context = _selection(rt)
    node, skin, count, ids = context
    if bool(skin.enableDQ) and any(rt.skinOps.getVertexDQWeight(skin, i) != 0 for i in ids):
        raise ValueError('首版仅支持普通骨骼权重，选区包含有效 DQ 权重')
    if any(rt.skinOps.isUnNormalizeVertex(skin, i) for i in ids):
        raise ValueError('选区包含取消归一化的顶点')
    cached = getattr(sys, _CLIPBOARD, None)
    if op == 'paste':
        if cached is None:
            raise ValueError('请先复制 Skin 顶点选区')
        if cached[0] != mode:
            raise ValueError('匹配位置与复制时不同，请按当前模式重新复制')
        clip = cached[1]
    current = mode == 'current'
    frame = int(rt.sliderTime.ticks) if current else None
    geometry = _current_points if current else _points
    points, faces = geometry(rt, node, skin, count, ids)
    if _selection(rt) != context:
        raise ValueError('Skin 顶点选区已变化，请重试')
    report = dict(operation='clipboard_' + op, mesh=text_type(node.name), count=len(ids),
                  clipboard_mode=mode)
    if op == 'copy':
        snapshot = _capture(rt, node, skin, ids, points, faces)
        if current and (int(rt.sliderTime.ticks) != frame or _selection(rt) != context):
            raise ValueError('复制期间当前帧或选区已变化，请重试')
        setattr(sys, _CLIPBOARD, (mode, snapshot))
    else:
        candidates = {i: [(key, _normalized(row)) for key, row in clip.candidates(points[i])]
                      for i in ids}
        mapping = _map_bones(rt, node, skin,
                             {bone for options in candidates.values() for _, row in options for bone in row})
        mapped = {i: [(key, {mapping[bone]: w for bone, w in row.items()}) for key, row in options]
                  for i, options in candidates.items()}
        rows, by_neighbors, by_key = resolve(mapped, faces)
        report.update(neighbor_resolved=by_neighbors, key_resolved=by_key)
        limit = int(skin.bone_limit)
        needed = max(len(row) for row in rows.values())
        if needed > limit:
            raise ValueError('当前 Skin 骨骼影响上限为 %d，本次粘贴需要最多 %d 个影响。请手动提高上限后重试。'
                             % (limit, needed))
        original = _read_rows(rt, skin, ids)
        for row in original.values():
            if len(_normalized(row)) > limit:
                raise ValueError('目标已有权重超过当前 Skin 上限，无法保证失败时完整恢复。请手动提高上限后重试。')
        if _selection(rt) != context:
            raise ValueError('Skin 顶点选区已变化，请重试')
        _close_weight_windows(rt, skin)
        if rt.skinOps.isWeightToolOpen(skin) or rt.skinOps.isWeightTableOpen(skin):
            raise RuntimeError('无法关闭 Skin 权重工具或权重表')
        if current and (int(rt.sliderTime.ticks) != frame or
                        geometry(rt, node, skin, count, ids) != (points, faces) or
                        int(rt.sliderTime.ticks) != frame):
            raise ValueError('当前帧、顶点位置或拓扑已变化，请重新粘贴')
        if _selection(rt) != context or int(skin.bone_limit) != limit:
            raise ValueError('Skin 顶点选区或骨骼影响上限已变化，请重试')
        write_start = time.time()
        _apply(rt, node, skin, rows, original)
        report['write_seconds'] = time.time() - write_start
    report['elapsed_seconds'] = time.time() - start
    return report
