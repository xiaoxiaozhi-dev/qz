# -*- coding: utf-8 -*-
"""Receive ordinary weights by vertex ID into a named Max scene mesh."""
from __future__ import unicode_literals

from array import array
from collections import OrderedDict
import math
import os
import struct
import sys
import time
from uuid import uuid4

from max_actions.rigging_toolbox import (
    _activate, _atomic, _batch_redraw, _bones, _handle, _matches, _skin, _skin_modifiers,
    _snapshot, _write_weights,
)
from max_actions.skin_transfer import _close_weight_windows
from max_actions.skin_transfer_out import _MAX_WEIGHT_BYTES, text_type
from max_actions.skin_weights import _directory, _integer
from max_bridge.server import register_action
from max_bridge.skin_transfer_names import SceneNames


_TARGETS = OrderedDict()


def _target(rt, source):
    if (not isinstance(source, dict) or not isinstance(source.get('name'), text_type)
            or not source['name'] or not _integer(source.get('vertices'), 1)):
        raise ValueError('源模型名称或顶点数无效')
    node = SceneNames((text_type(node.name), node) for node in rt.geometry).require(source['name'], '模型')
    skins = _skin_modifiers(rt, node)
    skin = _skin(rt, node) if skins else None
    count = int(rt.getNumVerts(node))
    if source['vertices'] != count:
        raise ValueError('模型 %s 顶点数不一致：源 %d，Max %d' % (text_type(node.name), source['vertices'], count))
    bones = _bones(rt, skin) if skin is not None else []
    if bones and int(rt.skinOps.GetNumberVertices(skin, node=node)) != count:
        raise ValueError('Max 模型顶点数与 Skin 的权重行数不一致')
    identity = dict(name=text_type(node.name), scene=[text_type(rt.maxFilePath), text_type(rt.maxFileName)],
                    node=_handle(rt, node), base=_handle(rt, node.baseObject), vertices=count,
                    skin=_handle(rt, skin) if skin is not None else None,
                    bones=[[index, _handle(rt, bone), text_type(bone.name)] for index, bone in bones])
    return node, skin, identity


@register_action('skin_weights_target_transfer')
def target_transfer(source):
    from pymxs import runtime as rt

    identity = _target(rt, source)[2]
    identity['token'] = text_type(uuid4().hex)
    _TARGETS[identity['token']] = (time.time(), dict(identity), source['name'])
    if len(_TARGETS) > 8:
        _TARGETS.popitem(last=False)
    return identity


def _weights(directory, count, names):
    width = len(names)
    path = os.path.join(directory, 'mesh-0.weights')
    size = count * width * 8
    if size > _MAX_WEIGHT_BYTES or os.path.getsize(path) != size:
        raise ValueError('权重矩阵尺寸错误或超过 128 MiB')
    sparse, used = [], set()
    batch = max(1, 65536 // width)
    with open(path, 'rb') as stream:
        for start in range(0, count, batch):
            values = array('d')
            rows = min(batch, count - start)
            values.fromfile(stream, rows * width)
            if sys.byteorder != 'little':
                values.byteswap()
            for i in range(rows):
                row = values[i * width:(i + 1) * width]
                if any(not 0 <= w <= 1 for w in row) or abs(math.fsum(row) - 1.) > 1e-6:
                    raise ValueError('源顶点 %d 权重无效或未归一化' % (start + i + 1))
                nonzero = {j: w for j, w in enumerate(row) if w > 0}
                if any(struct.unpack('f', struct.pack('f', w))[0] == 0. for w in nonzero.values()):
                    raise ValueError('源权重低于 Max 可表示精度')
                used.update(nonzero)
                sparse.append(nonzero)
    return sparse, sorted(used)


def _apply(rt, node, skin, bones, rows):
    before = _snapshot(rt, node, skin) if skin is not None and _bones(rt, skin) else None
    if before and (any(before['dq']) or any(before['flags'])):
        raise ValueError('目标含 DQ 或未归一化权重，无法接收普通线性权重')
    initial_limit = int(skin.bone_limit) if skin is not None else 0
    needed = max(map(len, rows))
    existing = before['bones'] if before else {}
    missing = [bone for handle, bone in bones.items() if handle not in existing]
    backup = rt.copy(skin) if skin is not None else None
    position = ([_handle(rt, m) for m in node.modifiers].index(_handle(rt, skin))
                if skin is not None else None)
    ops = rt.skinOps

    def restore():
        skins = _skin_modifiers(rt, node)
        if skin is None:
            for modifier in skins:
                rt.deleteModifier(node, modifier)
            return not _skin_modifiers(rt, node)
        current = skins[0] if skins else None
        if before is None:
            if current is not None and not _bones(rt, current) and int(current.bone_limit) == initial_limit:
                return True
            if current is not None:
                rt.deleteModifier(node, current)
            rt.addModifier(node, backup, before=position)
            return not _bones(rt, backup) and int(backup.bone_limit) == initial_limit
        try:
            if current is not None and int(current.bone_limit) == initial_limit and _matches(rt, node, current, before):
                return True
        except Exception:
            pass
        with _batch_redraw(rt):
            if current is not None:
                rt.deleteModifier(node, current)
            rt.addModifier(node, backup, before=position)
            backup.bone_limit = initial_limit
            rt.skinUtils.SetMeshBindTM(node, before['mesh_bind'])
            for handle, matrix in before['bind'].items():
                rt.skinUtils.SetBoneBindTM(node, existing[handle], matrix)
            _write_weights(rt, node, backup, before, force=True)
        return _matches(rt, node, backup, before)

    def change():
        modifier = skin
        if modifier is None:
            _activate(rt, node)
            modifier = rt.Skin()
            rt.addModifier(node, modifier)
        _activate(rt, node, modifier)
        _close_weight_windows(rt, modifier)
        if ops.isWeightToolOpen(modifier) or ops.isWeightTableOpen(modifier):
            raise RuntimeError('无法关闭 Skin 权重工具或权重表')
        with _batch_redraw(rt):
            modifier.bone_limit = max(int(modifier.bone_limit), needed)
            if int(modifier.bone_limit) < needed:
                raise ValueError('当前 Max 无法保存源模型所需的 %d 个影响' % needed)
            for index, bone in enumerate(missing, 1):
                ops.addBone(modifier, bone, 1 if index == len(missing) else 0, node=node)
            actual_bones = dict((_handle(rt, bone), bone) for _, bone in _bones(rt, modifier))
            if set(actual_bones) != set(existing) | set(bones):
                raise RuntimeError('Max 未能建立预期的影响骨骼列表')
            expected = dict(rows=rows, flags=[False] * len(rows), dq=[0.] * len(rows),
                            bones=actual_bones,
                            bind={handle: rt.copy(rt.skinUtils.GetBoneBindTM(node, bone))
                                  for handle, bone in actual_bones.items()},
                            mesh_bind=rt.copy(rt.skinUtils.GetMeshBindTM(node)))
            if before is not None:
                expected['bind'].update(before['bind'])
                expected['mesh_bind'] = before['mesh_bind']
            _write_weights(rt, node, modifier, expected, force=True)
        if int(modifier.bone_limit) < needed or not _matches(rt, node, modifier, expected):
            raise RuntimeError('Max 权重或绑定读回与预期不符')
        return int(modifier.bone_limit)

    return _atomic('Qz Receive Skin Weights', change, restore), len(missing)


@register_action('skin_weights_receive_transfer')
def receive_transfer(directory, source, target):
    from pymxs import runtime as rt

    directory = _directory(directory, 'qz-skin-transfer-')
    if not isinstance(target, dict) or not isinstance(target.get('token'), text_type):
        raise ValueError('缺少 Max 目标预检身份')
    captured = _TARGETS.pop(target['token'], None)
    if captured is None or time.time() - captured[0] > 1800 or target != captured[1]:
        raise ValueError('Max 目标预检已失效或身份已变化')
    if not isinstance(source, dict) or source.get('name') != captured[2]:
        raise ValueError('源模型名称与 Max 目标预检不符')
    node, skin, identity = _target(rt, source)
    if identity != {key: value for key, value in target.items() if key != 'token'}:
        raise ValueError('Max 目标网格或绑定已变化')
    names = source.get('bone_names')
    if (not isinstance(names, list) or not names
            or any(not isinstance(name, text_type) or not name for name in names)
            or len(set(names)) != len(names) or source.get('skinning_method', 0) != 0):
        raise ValueError('源骨骼描述无效或不是普通线性权重')
    count = identity['vertices']
    sparse, used = _weights(directory, count, names)
    scene = {_handle(rt, item): item for item in rt.objects if item != node}
    handles = SceneNames((text_type(item.name), handle) for handle, item in scene.items()).bones(
        [names[column] for column in used])
    columns = dict(zip(used, handles))
    rows = [{columns[column]: weight for column, weight in row.items()} for row in sparse]
    previous = list(rt.selection)
    active = rt.modPanel.getCurrentObject()
    active_handle = _handle(rt, active) if active is not None else None
    panel, level = rt.getCommandPanelTaskMode(), rt.subObjectLevel
    try:
        limit, added = _apply(rt, node, skin, {handle: scene[handle] for handle in handles}, rows)
    finally:
        if list(rt.selection) != previous:
            rt.select(rt.Array(*previous)) if previous else rt.clearSelection()
        if rt.getCommandPanelTaskMode() != panel:
            rt.setCommandPanelTaskMode(panel)
        if active_handle is not None and panel == rt.Name('modify') and len(previous) == 1:
            owner = previous[0]
            active = next((item for item in [owner.baseObject] + list(owner.modifiers)
                           if _handle(rt, item) == active_handle), None)
            current = rt.modPanel.getCurrentObject()
            if active is not None and (current is None or _handle(rt, current) != active_handle):
                rt.modPanel.setCurrentObject(active, node=owner)
        if level is not None and rt.subObjectLevel != level:
            rt.subObjectLevel = level
    return dict(name=identity['name'], vertices=count, added_bones=added,
                created_skin=skin is None, bone_limit=limit)
