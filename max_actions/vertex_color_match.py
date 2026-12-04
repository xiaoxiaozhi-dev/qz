# -*- coding: utf-8 -*-
"""Max-side snapshot and guarded vertex channel write for topology paste (Python 2.7)."""
from __future__ import unicode_literals

import hashlib
import math
import uuid

from max_bridge.server import register_action
from max_actions import vertex_color as color

# Keep one short-lived target record. Only apply consumes it. A fresh snapshot
# replaces it; reload/disconnect clears action state along with other clipboard data.
_TARGET = None
_UV_CHANNELS = (1, 2, 3, 4, 5)


def _context(rt):
    objects = list(rt.selection)
    if len(objects) != 1:
        raise ValueError('请只选择一个 Editable Poly 模型')
    node = objects[0]
    if rt.classOf(node) != rt.Editable_Poly or rt.modPanel.getCurrentObject() != node.baseObject:
        raise ValueError('请在修改面板激活 Editable Poly 基础对象')
    level = int(rt.subObjectLevel)
    if level not in (1, 2, 3, 4, 5):
        raise ValueError('请进入子对象层级并选择要复制或粘贴的区域')
    selected = sorted(color._selection(rt, node, level))
    if not selected:
        raise ValueError('当前子对象选区为空，未修改颜色')
    return node, selected


def _map_uv(ops, obj, faces, channel):
    if not ops.getMapSupport(obj, channel):
        return None
    count = int(ops.getNumMapVerts(obj, channel))
    if not count:
        return None
    coordinates, uv = {}, []
    for fid, face in faces:
        mids = [int(m) for m in ops.getMapFace(obj, channel, fid)]
        if len(face) != len(mids) or any(not 1 <= m <= count for m in mids):
            return None
        row = []
        for m in mids:
            if m not in coordinates:
                p = ops.getMapVert(obj, channel, m)
                xy = float(p.x), float(p.y)
                if any(math.isnan(v) or math.isinf(v) for v in xy):
                    return None
                coordinates[m] = xy
            row.append(coordinates[m])
        uv.append(row)
    return uv


def _geometry(rt, node, selected, scope='full', extra_maps=True):
    obj = node.baseObject
    ops = rt.polyop
    if scope == 'selection':
        neighbors = ops.getFacesUsingVert(obj, rt.Array(*selected))
        dead = set(color._ids(rt, ops.getDeadFaces(obj)))
        incident = [(fid, tuple(int(v) for v in ops.getFaceVerts(obj, fid)))
                    for fid in sorted(color._ids(rt, neighbors)) if fid not in dead]
        ids = {v: i + 1 for i, v in enumerate(selected)}
        faces = [(fid, face) for fid, face in incident if all(v in ids for v in face)]
        edges = {}
        for _, face in incident:
            for v, w in zip(face, face[1:] + face[:1]):
                if v in ids and w in ids:
                    edge = tuple(sorted((ids[v], ids[w])))
                    edges[edge] = edges.get(edge, 0) + 1
        point_ids = selected
    else:
        faces, _ = color._topology_snapshot(rt, obj)
        point_ids = range(1, int(ops.getNumVerts(obj)) + 1)
    points = []
    for i in point_ids:
        p = ops.getVert(obj, i)
        points.append(color.validate_gradient_point([float(p.x), float(p.y), float(p.z)]))
    maps = []
    for channel in (_UV_CHANNELS if extra_maps else (1,)):
        try:
            uv = _map_uv(ops, obj, faces, channel)
        except (AttributeError, RuntimeError, TypeError, ValueError):
            # A missing or unreadable auxiliary map is not required for topology.
            continue
        if uv is not None:
            maps.append((channel, uv))
    topology = (incident, sorted(edges.items())) if scope == 'selection' else faces
    stamp = hashlib.sha256(repr((selected, topology, points, maps)).encode('ascii')).hexdigest()
    uv = maps[0][1] if maps and maps[0][0] == 1 else None
    data = dict(points=points, faces=[face for _, face in faces], uv=uv,
                uv_channels={str(ch): rows for ch, rows in maps if ch != 1}, selected=selected)
    if scope == 'selection':
        data.update(scope=scope, faces=[[ids[v] for v in face] for _, face in faces],
                    edge_incidence=[[v, w, n] for (v, w), n in sorted(edges.items())])
    return data, stamp


def _source_colors(rt, node, selected, channel):
    ops, obj = rt.polyop, node.baseObject
    count = int(ops.getNumMapVerts(obj, channel)) if ops.getMapSupport(obj, channel) else 0
    if not count:
        raise ValueError('源模型没有 %s 通道的数据' % color.CHANNELS[channel][0])
    selected_set = set(selected)
    dead = set(color._ids(rt, ops.getDeadFaces(obj)))
    faces = color._ids(rt, ops.getFacesUsingVert(obj, rt.Array(*selected)))
    samples, values = {}, {}
    for fid in faces:
        if fid in dead:
            continue
        face = list(ops.getFaceVerts(obj, fid))
        mids = list(ops.getMapFace(obj, channel, fid))
        if len(mids) != len(face) or any(not 1 <= int(m) <= count for m in mids):
            raise ValueError('源颜色通道的面映射无效，未复制')
        for v, m in zip(face, mids):
            v, m = int(v), int(m)
            if v not in selected_set:
                continue
            if m not in samples:
                p = ops.getMapVert(obj, channel, m)
                samples[m] = color.validate_gradient_point([float(p.x), float(p.y), float(p.z)])
            if values.setdefault(v, samples[m]) != samples[m]:
                raise ValueError('选区有顶点在不同面上使用不同颜色，拓扑复制暂不支持颜色接缝')
    if not values:
        raise ValueError('选区没有带颜色的面顶点')
    return values


@register_action('vertex_color_match_snapshot')
def vertex_color_match_snapshot(source=False, channel=0, scope='full', extra_maps=False, previous_token=None):
    if type(source) is not bool:
        raise ValueError('无效的拓扑复制操作')
    if scope not in ('full', 'selection') or type(extra_maps) is not bool:
        raise ValueError('无效的拓扑采集范围')
    channel = color.validate_channel(channel)
    channel_name = color.CHANNELS[channel][0]
    from pymxs import runtime as rt
    global _TARGET
    previous = _TARGET
    if not source:
        _TARGET = None
    try:
        node, selected = _context(rt)
        if previous_token is not None:
            if (source or previous is None or previous[0] != previous_token or previous[1] != node
                    or previous[3] != channel or
                    _geometry(rt, node, selected, previous[4], previous[5])[1] != previous[2]):
                raise ValueError('计算期间目标模型或选区已变化，未粘贴')
        result = dict(object=node.name, channel=channel, channel_name=channel_name)
        if source:
            values = _source_colors(rt, node, selected, channel)
            result.update(colors=sorted(values.items()), count=len(values), skipped=len(selected) - len(values))
        extra_maps = extra_maps or scope == 'full'
        mesh, stamp = _geometry(rt, node, selected, scope, extra_maps)
    except ValueError as exc:
        return dict(warning=color.text_type(exc))
    result.update(mesh)
    if not source:
        token = uuid.uuid4().hex
        _TARGET = token, node, stamp, channel, scope, extra_maps
        result['token'] = token
    return result


@register_action('vertex_color_match_apply')
def vertex_color_match_apply(token=None, patch=None, mask=None):
    from pymxs import runtime as rt
    global _TARGET
    if _TARGET is None or token != _TARGET[0]:
        return dict(warning='目标模型的拓扑快照已失效，请重新粘贴')
    _, saved_node, stamp, channel, scope, extra_maps = _TARGET
    _TARGET = None
    mask = (True, True, True) if channel == -2 else color.validate_mask(mask)
    if not any(mask) or not isinstance(patch, list) or not patch:
        raise ValueError('没有有效的拓扑颜色写入')
    try:
        node, selected = _context(rt)
        if (not rt.isValidNode(saved_node) or node != saved_node or
                _geometry(rt, node, selected, scope, extra_maps)[1] != stamp):
            raise ValueError('计算期间目标模型或选区已变化，未粘贴')
    except ValueError as exc:
        return dict(warning=color.text_type(exc))
    selected = set(selected)
    values = {}
    for row in patch:
        if not isinstance(row, (list, tuple)) or len(row) != 2:
            raise ValueError('拓扑颜色数据无效，未粘贴')
        v, rgb = row
        if (isinstance(v, bool) or not isinstance(v, color.integer_types)
                or v not in selected or v in values):
            raise ValueError('拓扑颜色超出目标选区或有重复，未粘贴')
        values[v] = color.validate_gradient_point(rgb)
    plan = color._plan(rt, node, set(values), channel)
    if plan['geo_vertices'] != len(values):
        return dict(warning='目标选区有无法写入的面顶点，未粘贴')
    color._plan_corner_colors(plan, values, mask, quantize=False)
    color._commit_plan(rt, node, plan, '按拓扑粘贴')
    return dict(object=node.name, vertices=len(values), skipped=len(selected) - len(values),
                channel=channel, channel_name=color.CHANNELS[channel][0])
