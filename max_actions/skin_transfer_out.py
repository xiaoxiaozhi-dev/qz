# -*- coding: utf-8 -*-
"""Read indexed weight rows from the selected Max Skin for direct send."""
from __future__ import unicode_literals

from array import array
import math
import os

from max_actions.rigging_toolbox import _skin, _bones
from max_actions.skin_weights import _array_file, _capture, _directory, _public
from max_bridge.server import register_action

try:
    text_type = unicode
except NameError:
    text_type = str

# Existing receivers expand dense rows. Bound the exchange before capture.
_MAX_WEIGHT_BYTES = 128 * 1024 * 1024
_NORMALIZATION_TOLERANCE = 1e-6


def _reject_explicit_unnormalized(vertex):
    raise ValueError('Max 顶点 %d 已标记为未归一化，无法无损发送' % vertex)


def _validate_weight_row(vertex, row):
    for value in row:
        if 0 <= value <= 1:
            continue
        if math.isnan(value) or math.isinf(value):
            reason = '包含非有限数'
        elif value < 0:
            reason = '包含负权重'
        else:
            reason = '包含大于 1 的权重'
        raise ValueError('Max 顶点 %d 的普通权重%s（%.17g），无法无损发送' % (vertex, reason, value))
    total = sum(row)
    if total == 0:
        raise ValueError('Max 顶点 %d 的普通权重全部为 0，无法无损发送' % vertex)
    if abs(total - 1.) > _NORMALIZATION_TOLERANCE:
        raise ValueError('Max 顶点 %d 的普通权重和为 %.17g，偏离 1 超过允许误差 %.1g，无法无损发送'
                         % (vertex, total, _NORMALIZATION_TOLERANCE))


def check_linear(rt, node, skin, count, require_zero_dq=True):
    ops = rt.skinOps
    for i in range(1, count + 1):
        if require_zero_dq and ops.getVertexDQWeight(skin, i, node=node) != 0:
            raise ValueError('Max 顶点 %d 包含 DQ 权重，不能无损发送或接收普通线性权重' % i)
        if ops.isUnNormalizeVertex(skin, i, node=node):
            _reject_explicit_unnormalized(i)


@register_action('skin_weights_export_direct_max')
def export_direct(directory, destination=None):
    from pymxs import runtime as rt

    if destination not in (None, 'maya'):
        raise ValueError('无效的 Max 权重发送目标')
    directory = _directory(directory, 'qz-skin-transfer-')
    selected = list(rt.selection)
    if len(selected) != 1:
        raise ValueError('请在 Max 中只选择一张蒙皮网格')
    node = selected[0]
    skin = _skin(rt, node, exclusive=False)
    count = int(rt.skinOps.GetNumberVertices(skin, node=node))
    if count < 1 or count != int(rt.getNumVerts(node)):
        raise ValueError('Max 模型顶点数与 Skin 的权重行数不一致')
    bones = dict(_bones(rt, skin))
    if not bones or count * len(bones) * 8 > _MAX_WEIGHT_BYTES:
        raise ValueError('没有绑定骨骼，或权重矩阵超过直接发送的 128 MiB 上限')
    to_maya = destination == 'maya'
    method = 2 if to_maya and bool(skin.enableDQ) else 0
    if method == 0:
        check_linear(rt, node, skin, count, require_zero_dq=not to_maya)
    entry = dict(index=0, mesh=text_type(node.name), name=text_type(node.name), vertices=count,
                 node=node, skin=skin)
    previous = rt.modPanel.getCurrentObject()
    panel = rt.getCommandPanelTaskMode()
    level = rt.subObjectLevel
    try:
        _capture(rt, directory, entry, method == 2)
    finally:
        if previous is not None and rt.modPanel.getCurrentObject() != previous:
            rt.modPanel.setCurrentObject(previous, node=node)
        if rt.getCommandPanelTaskMode() != panel:
            rt.setCommandPanelTaskMode(panel)
        if level is not None and rt.subObjectLevel != level:
            rt.subObjectLevel = level
    if method == 2:
        if entry['max_unnormalized_vertices']:
            _reject_explicit_unnormalized(entry['max_unnormalized_vertices'][0] + 1)
        dq = _array_file(os.path.join(directory, 'mesh-0.dq'), count, 'd')
        for vertex, value in enumerate(dq, 1):
            if not 0 <= value <= 1:
                raise ValueError('Max 顶点 %d 的 DQ 权重为 %.17g，必须在 0 到 1 之间' % (vertex, value))
    entry['skinning_method'] = method
    entry['bone_names'] = [text_type(bones[index].name) for index in entry['bone_ids']]
    width = entry['influences']
    with open(os.path.join(directory, 'mesh-0.weights'), 'rb') as stream:
        for vertex in range(1, count + 1):
            row = array('d')
            row.fromfile(stream, width)
            _validate_weight_row(vertex, row)
    return _public(entry)
