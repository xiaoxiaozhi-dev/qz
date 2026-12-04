# -*- coding: utf-8 -*-
"""Read indexed weight rows from the selected Max Skin for direct send."""
from __future__ import unicode_literals

import os
from array import array

from max_actions.rigging_toolbox import _skin, _bones
from max_actions.skin_weights import _directory, _capture, _public
from max_bridge.server import register_action

try:
    text_type = unicode
except NameError:
    text_type = str

# Existing receivers expand dense rows. Bound the exchange before capture.
_MAX_WEIGHT_BYTES = 128 * 1024 * 1024


def check_linear(rt, node, skin, count):
    ops = rt.skinOps
    for i in range(1, count + 1):
        if ops.getVertexDQWeight(skin, i, node=node) != 0:
            raise ValueError('包含 DQ 权重，不能无损发送或接收普通线性权重')
        if ops.isUnNormalizeVertex(skin, i, node=node):
            raise ValueError('存在未归一化的顶点，不能无损传输')


@register_action('skin_weights_export_direct_max')
def export_direct(directory):
    from pymxs import runtime as rt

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
    check_linear(rt, node, skin, count)
    entry = dict(index=0, mesh=text_type(node.name), name=text_type(node.name), vertices=count,
                 node=node, skin=skin)
    previous = rt.modPanel.getCurrentObject()
    panel = rt.getCommandPanelTaskMode()
    level = rt.subObjectLevel
    try:
        _capture(rt, directory, entry, False)
    finally:
        if previous is not None and rt.modPanel.getCurrentObject() != previous:
            rt.modPanel.setCurrentObject(previous, node=node)
        if rt.getCommandPanelTaskMode() != panel:
            rt.setCommandPanelTaskMode(panel)
        if level is not None and rt.subObjectLevel != level:
            rt.subObjectLevel = level
    entry['skinning_method'] = 0
    entry['bone_names'] = [text_type(bones[index].name) for index in entry['bone_ids']]
    width = entry['influences']
    with open(os.path.join(directory, 'mesh-0.weights'), 'rb') as stream:
        for vertex in range(count):
            row = array('d')
            row.fromfile(stream, width)
            if any(not 0 <= value <= 1 for value in row) or abs(sum(row) - 1.) > 1e-6:
                raise ValueError('顶点 %d 权重无效或未归一化，无法无损发送' % (vertex + 1))
    return _public(entry)
