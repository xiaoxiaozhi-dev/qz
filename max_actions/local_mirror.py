# -*- coding: utf-8 -*-
"""Capture and apply an existing Max base mesh's mirror patch (Max 2020/Py2.7)."""
from __future__ import unicode_literals

from collections import OrderedDict, defaultdict
import io
import json
import os
import uuid

from max_actions.rigging_toolbox import _batch_redraw
from max_actions.vertex_color import _ids
from max_actions.vertex_positions import _finite, _local_points, _operations, integer_types, text_type
from max_bridge.server import _exception_text, register_action


_PLAN_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                         'maya_actions', '_local_mirror_plan.py')
_PLAN = None
_TOKENS = OrderedDict()


def _directory(path):
    path = os.path.normcase(os.path.realpath(path))
    if not os.path.isdir(path) or not os.path.basename(path).startswith('qz-local-mirror-'):
        raise ValueError('无效的顶点镜像交换目录')
    return path


def _point(value):
    return tuple(float(component) for component in value)


def _mesh_faces(rt, base, ops, poly):
    if not poly:
        # Get indexed triangles from the base, without evaluating the modifier stack.
        return tuple((index, tuple(int(i) for i in corners))
                     for index, corners in enumerate(ops.getFaces(base, rt.Name('all')), 1))
    dead = set(_ids(rt, ops.getDeadFaces(base)))
    faces = []
    for index in range(1, int(ops.getNumFaces(base)) + 1):
        if index not in dead:
            corners = ops.getFaceVerts(base, index)
            faces.append((index, tuple(int(corner) for corner in corners)))
    return tuple(faces)


def _edge_pair(a, b):
    return (a, b) if a < b else (b, a)


def _ring_edges(ring):
    return (_edge_pair(ring[i - 1], vertex) for i, vertex in enumerate(ring))


def _selected_edges(base, ops, poly, indices, faces):
    if poly:
        return {_edge_pair(*map(int, ops.getEdgeVerts(base, i))) for i in indices}
    # Editable Mesh numbers three face-relative edges per triangle.
    rings = dict(faces)
    edges = set()
    for index in indices:
        face, corner = divmod(index - 1, 3)
        if face + 1 not in rings:
            raise ValueError('所选三角网格边的编号已失效')
        ring = rings[face + 1]
        edges.add(_edge_pair(ring[corner], ring[(corner + 1) % 3]))
    return edges


def _edge_regions(edges):
    neighbors = defaultdict(set)
    for a, b in edges:
        neighbors[a].add(b)
        neighbors[b].add(a)
    regions = {}
    for vertex in neighbors:
        if vertex in regions:
            continue
        regions[vertex] = vertex
        pending = [vertex]
        while pending:
            for other in neighbors[pending.pop()]:
                if other not in regions:
                    regions[other] = vertex
                    pending.append(other)
    return regions


def _selection(rt, node, base, ops, poly, level, live, faces):
    if level == 0:
        return live, faces, (), ()
    if rt.modPanel.getCurrentObject() != base:
        raise ValueError('请在修改面板的基础 Editable Poly 或 Editable Mesh 上选择点、边或面；'
                         '暂不支持 Edit Poly、Unwrap UVW 或 Skin 修改器内的子对象选择')
    selection_mesh = base if poly else base.mesh
    if level == 1:
        selection = ops.getVertSelection(selection_mesh) if poly else rt.getVertSelection(selection_mesh)
        raw = tuple(_ids(rt, selection))
        selected = set(raw)
        edges = {edge for _, ring in faces for edge in _ring_edges(ring) if selected.issuperset(edge)}
    elif level == 2 or (poly and level == 3):
        selection = ops.getEdgeSelection(selection_mesh) if poly else rt.getEdgeSelection(selection_mesh)
        raw = tuple(_ids(rt, selection))
        edges = _selected_edges(base, ops, poly, raw, faces)
        selected = {vertex for edge in edges for vertex in edge}
    elif level in ((4, 5) if poly else (3, 4, 5)):
        selection = ops.getFaceSelection(selection_mesh) if poly else rt.getFaceSelection(selection_mesh)
        raw = tuple(_ids(rt, selection))
        picked = set(raw)
        captured = tuple((index, ring) for index, ring in faces if index in picked)
        return {v for _, ring in captured for v in ring}, captured, (), raw
    else:
        raise ValueError('当前 Max 子对象选择类型不受支持：%s' % text_type(node.name))
    regions = _edge_regions(edges)
    # Disconnected selected edges cannot supply a face just by covering all corners.
    captured = tuple((index, ring) for index, ring in faces if selected.issuperset(ring)
                     and len({regions.get(vertex, vertex) for vertex in ring}) == 1)
    return selected, captured, tuple(sorted(edges)), raw


def _uv_corners(ops, base, faces):
    if not faces:
        return ()
    if not ops.getMapSupport(base, 1):
        raise ValueError('所选面缺少 UV 通道 1')
    count = int(ops.getNumMapVerts(base, 1))
    values, result = {}, []
    for face, ring in faces:
        uv_ids = tuple(int(i) for i in ops.getMapFace(base, 1, face))
        if len(uv_ids) != len(ring) or any(i < 1 or i > count for i in uv_ids):
            raise ValueError('UV 通道 1 的面角与选区面不对应')
        for uv_id in uv_ids:
            if uv_id not in values:
                values[uv_id] = _point(ops.getMapVert(base, 1, uv_id))[:2]
                if not all(_finite(value) for value in values[uv_id]):
                    raise ValueError('UV 通道 1 存在无效坐标')
        result.append(tuple((i,) + values[i] for i in uv_ids))
    return tuple(result)


def _capture(rt, mode):
    level = int(rt.subObjectLevel or 0)
    nodes = sorted(rt.selection, key=lambda node: int(rt.getHandleByAnim(node)))
    if not 1 <= len(nodes) <= 2 or (level and len(nodes) != 1):
        raise ValueError('请选择一张或两张网格，或在单张网格上选择局部点、边或面')
    scale = float(rt.units.decodeValue('1cm'))
    if not _finite(scale) or scale <= 0:
        raise ValueError('无法读取 Max 系统单位与厘米的转换')
    state = [(rt.rootNode, text_type(rt.maxFilePath), text_type(rt.maxFileName),
              text_type(rt.units.SystemType), float(rt.units.SystemScale), scale, level)]
    meshes, models = [], []
    for node in nodes:
        if not rt.isValidNode(node):
            raise ValueError('所选模型已失效')
        modifiers = tuple(node.modifiers)
        if modifiers and (len(modifiers) != 1 or not rt.isKindOf(modifiers[0], rt.Skin)):
            raise ValueError('仅支持基础 Editable Poly／Editable Mesh 或其上的单个 Skin；'
                             '不支持 Edit Poly、Unwrap UVW 或其他修改器栈')
        base = node.baseObject
        ops = _operations(rt, base)
        poly = rt.isKindOf(base, rt.Editable_Poly)
        count = int(ops.getNumVerts(base))
        dead = set(_ids(rt, ops.getDeadVerts(base))) if poly else set()
        live = set(range(1, count + 1)).difference(dead)
        faces = _mesh_faces(rt, base, ops, poly)
        selected, captured_faces, edges, raw_selection = _selection(rt, node, base, ops, poly, level, live, faces)
        if not selected or not selected.issubset(live):
            raise ValueError('请选择有效的网格顶点、边或面')
        if level and mode != 'nearest' and selected.difference(v for _, ring in captured_faces for v in ring):
            raise ValueError('按拓扑或按 UV 匹配需要完整的面，请补齐选区或改用按最近顶点')
        if any(len(ring) < 3 or len(set(ring)) != len(ring) for _, ring in captured_faces):
            raise ValueError('选区含退化面，无法验证镜像面环')
        uv = _uv_corners(ops, base, captured_faces) if mode == 'uv' else ()
        matrix = node.objectTransform
        transform = tuple(_point(getattr(matrix, 'row%d' % i)) for i in range(1, 5))
        positions = tuple(_point(point) for point in ops.getVerts(base, rt.Name('all')))
        if len(positions) != count:
            raise ValueError('读取基础网格时顶点编号发生变化')
        points = []
        for vertex in sorted(selected):
            world = tuple(value / scale for value in rt.Point3(*positions[vertex - 1]) * matrix)
            if not all(_finite(value) for value in world):
                raise ValueError('选区包含无效的世界顶点坐标')
            points.append((vertex,) + world)
        meshes.append(dict(points=points, faces=[ring for _, ring in captured_faces], edges=edges, uv=uv))
        state.append((node, int(rt.getHandleByAnim(node)), base, modifiers, raw_selection,
                      tuple(sorted(selected)), transform, positions, faces, captured_faces, edges, uv))
        models.append((node, base, ops, positions))
    return dict(meshes=meshes), state, models, scale


def _selection_plan(payload, axis, direction, center):
    global _PLAN
    if _PLAN is None:
        if not os.path.isfile(_PLAN_FILE):
            raise RuntimeError('缺少共用镜像计划模块，请更新 Qz 后重载 Max 插件')
        # Python 2 runpy clears the globals of functions from its temporary module.
        namespace = {'__file__': _PLAN_FILE, '__name__': '_qz_max_local_mirror_plan'}
        with io.open(_PLAN_FILE, 'rb') as stream:
            eval(compile(stream.read(), _PLAN_FILE, 'exec', 0, True), namespace)
        if namespace['SNAPSHOT_VERSION'] != 4:
            raise RuntimeError('镜像快照版本不匹配，请同步更新 Qz 后执行 Max Reload Plug')
        _PLAN = namespace
    points, rings, edges = {}, [], []
    for group, mesh in enumerate(payload['meshes']):
        points.update(((group, row[0]), row[1:]) for row in mesh['points'])
        rings.extend(tuple((group, vertex) for vertex in ring) for ring in mesh['faces'])
        edges.extend(((group, a), (group, b)) for a, b in mesh['edges'])
    return _PLAN['plan_selection'](points, rings, edges, axis, direction, center=center)


def _snapshot(rt, directory, axis, direction, mode, center):
    if (axis not in ('X', 'Y', 'Z') or direction not in ('positive_to_negative', 'negative_to_positive')
            or mode not in ('nearest', 'topology', 'uv') or type(center) is not bool):
        raise ValueError('无效的顶点镜像方向、匹配模式或中线归零开关')
    payload, state, _, _ = _capture(rt, mode)
    plan = _selection_plan(payload, axis, direction, center)
    payload['partition_version'] = _PLAN['SNAPSHOT_VERSION']
    token = uuid.uuid4().hex
    with io.open(os.path.join(directory, 'snapshot.json'), 'w', encoding='utf-8') as stream:
        stream.write(text_type(json.dumps(payload, allow_nan=False, separators=(',', ':'))))
    _TOKENS[token] = directory, state, plan.write_ids, plan.center_updates, mode, axis, direction, center
    if len(_TOKENS) > 16:
        _TOKENS.popitem(last=False)
    return dict(token=token)


def _read_patch(directory, targets, centers):
    with io.open(os.path.join(directory, 'patch.json'), encoding='utf-8') as stream:
        payload = json.load(stream)
    rows = payload.get('points') if isinstance(payload, dict) else None
    if not isinstance(rows, list) or len(rows) != len(targets):
        raise ValueError('镜像补丁必须恰好覆盖计划中的目标和归零中线顶点')
    points = {}
    for row in rows:
        if (not isinstance(row, list) or len(row) != 5
                or any(isinstance(i, bool) or not isinstance(i, integer_types) for i in row[:2])):
            raise ValueError('镜像补丁包含无效的网格或顶点编号')
        key = tuple(row[:2])
        if key not in targets or key in points:
            raise ValueError('镜像补丁包含不在计划中的顶点或重复顶点')
        try:
            valid = all(not isinstance(v, bool) and isinstance(v, integer_types + (float,))
                        and _finite(float(v)) for v in row[2:])
        except OverflowError:
            valid = False
        if not valid:
            raise ValueError('镜像补丁包含无效的世界坐标')
        if key in centers and tuple(row[2:]) != centers[key]:
            raise ValueError('中线补丁只能将镜像轴坐标归零，其他坐标必须保持原值')
        points[key] = row[2:]
    return points


def _verify_positions(base, ops, ids, expected, original=None):
    actual = tuple(_point(point) for point in ops.getVerts(base, ids))
    if len(actual) != len(expected):
        raise RuntimeError('基础网格顶点读回数量不一致')
    for index, (vertex, found, wanted) in enumerate(zip(ids, actual, expected)):
        if found == wanted:
            continue
        if original is not None and all(
                _finite(value) and abs(value - goal) <= max(2.0 ** -149, 2.0 ** -23 *
                    max(abs(start), abs(goal), abs(goal - start)))
                for value, goal, start in zip(found, wanted, original[index])):
            # Editable Poly may apply a float32 displacement, rounding the delta and result.
            continue
        raise RuntimeError('基础网格顶点 %d 位置读回不一致（%r / %r）' % (vertex, found, wanted))
    return actual


def _write_points(rt, node, base, ops, ids, points):
    ops.setVert(base, ids, points)
    rt.update(node)


def _commit(rt, writes):
    hold = rt.theHold
    if hold.IsSuspended():
        raise RuntimeError('Max 正在执行另一项编辑，请结束当前操作后再镜像顶点')
    hold.Begin()
    changed = 0
    try:
        for node, base, ops, ids, local, original in writes:
            _write_points(rt, node, base, ops, ids, local)
            actual = _verify_positions(base, ops, ids, tuple(_point(point) for point in local), original)
            changed += sum(before != after for before, after in zip(original, actual))
    except Exception as exc:
        message = _exception_text(exc)
        try:
            hold.Cancel()
            for node, base, ops, ids, _, original in writes:
                rt.update(node)
                _verify_positions(base, ops, ids, original)
        except Exception as recovery:
            raise RuntimeError('%s；恢复未能验证，场景可能部分更新：%s' %
                               (message, _exception_text(recovery)))
        raise RuntimeError('%s；已恢复并读回核对' % message)
    hold.Accept('模型顶点镜像')
    return changed


def _apply(rt, directory, token):
    import pymxs

    if not isinstance(token, (text_type, str)):
        raise ValueError('无效的顶点镜像快照令牌')
    saved = _TOKENS.pop(token, None)
    if not saved or saved[0] != directory:
        raise ValueError('顶点镜像快照已失效，请重试')
    _, captured, targets, centers, mode, axis, direction, center = saved
    payload, current, models, scale = _capture(rt, mode)
    if captured != current:
        raise ValueError('快照之后场景、选区、几何、UV、变换或单位已改变，请重试')
    plan = _selection_plan(payload, axis, direction, center)
    if plan.write_ids != targets or plan.center_updates != centers:
        raise ValueError('快照之后镜像写入计划已改变，请重试')
    points = _read_patch(directory, targets, centers)
    writes = []
    for group, (node, base, ops, positions) in enumerate(models):
        vertices = sorted(vertex for mesh_index, vertex in targets if mesh_index == group)
        if not vertices:
            continue
        values = [coordinate * scale for vertex in vertices for coordinate in points[group, vertex]]
        local = _local_points(rt, node, values)
        moved = [(vertex, point, positions[vertex - 1]) for vertex, point in zip(vertices, local)
                 if _point(point) != positions[vertex - 1]]
        if not moved:
            continue
        if sum(1 for other in rt.objects if other.baseObject == base) != 1:
            raise ValueError('目标基础网格被其他实例共用，无法仅修改当前对象')
        ids, local, original = zip(*moved)
        writes.append((node, base, ops, rt.Array(*ids), rt.Array(*local), original))

    changed = 0
    if writes:
        with _batch_redraw(rt), pymxs.animate(False):
            changed = _commit(rt, writes)
    return dict(changed_vertices=changed)


@register_action('local_mirror_max')
def local_mirror(op, directory, axis=None, direction=None, mode=None, token=None, center=True):
    from pymxs import runtime as rt

    try:
        directory = _directory(directory)
        if op == 'snapshot':
            return _snapshot(rt, directory, axis, direction, mode, center)
        if op == 'apply':
            return _apply(rt, directory, token)
        raise ValueError('未知的顶点镜像操作')
    except (ValueError, RuntimeError) as exc:
        if text_type is not str:
            # Max's Python 2 traceback escapes Unicode exception args. The bridge decodes UTF-8.
            exc.args = (_exception_text(exc).encode('utf-8'),)
        raise
