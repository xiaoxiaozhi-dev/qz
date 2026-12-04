"""Replace mapped weights on an existing Blender mesh after full validation."""
from array import array
from collections import Counter, OrderedDict, defaultdict
from itertools import product
from math import dist, floor, isfinite
from pathlib import Path
import sys
import time
from uuid import uuid4

from max_bridge.skin_transfer_names import SceneNames


POSITION_TOLERANCE = 1e-5  # meters, in the original world placement
NEIGHBORS = tuple(product((-1, 0, 1), repeat=3))


def _target():
    import bpy

    context = bpy.context
    layer = context.view_layer
    if layer is None or context.mode != 'OBJECT':
        raise ValueError('请切换到 Blender 物体模式')
    obj = layer.objects.active
    if obj is None or obj.type != 'MESH' or not obj.select_get(view_layer=layer):
        raise ValueError('请在 Blender 当前场景中激活并选中原网格')
    if obj.library or obj.data.library or obj.override_library or obj.data.users != 1:
        raise ValueError('Blender 原网格必须是可写的本地单用户网格')
    modifiers = [modifier for modifier in obj.modifiers if modifier.type == 'ARMATURE']
    if len(modifiers) != 1 or not modifiers[0].use_vertex_groups:
        raise ValueError('原网格需要一个使用顶点组的骨架修改器')
    rig = modifiers[0].object
    if rig is None or rig.type != 'ARMATURE' or context.scene.objects.get(rig.name) != rig:
        raise ValueError('原网格必须绑定到当前场景中的骨架')
    identity = dict(scene=context.scene.as_pointer(), mesh=obj.as_pointer(), data=obj.data.as_pointer(),
                    rig=rig.as_pointer(), name=obj.name, armature=rig.name)
    return obj, rig, identity


def target_maya():
    return _target()[2]


def _read(path, count, code):
    values = array(code)
    if path.stat().st_size != count * values.itemsize:
        raise ValueError(f'{path.name} 文件尺寸不匹配')
    with path.open('rb') as stream:
        values.fromfile(stream, count)
    if sys.byteorder != 'little':
        values.byteswap()
    return values


def _face_key(face):
    start = face.index(min(face))
    rotated = tuple(face[start:]) + tuple(face[:start])
    return min(rotated, rotated[:1] + rotated[:0:-1])


def _verify_geometry(obj, path, source):
    import bpy

    vertices = obj.data.vertices
    if not len(vertices) or len(vertices) != source['vertices']:
        raise ValueError('Maya 与 Blender 的顶点数量不一致')
    points = _read(path / 'mesh-0.points', 3 * len(vertices), 'd')
    units = bpy.context.scene.unit_settings
    scale = units.scale_length if units.system != 'NONE' else 1.0
    buckets = defaultdict(list)
    spacing = 2 * POSITION_TOLERANCE
    for index, vertex in enumerate(vertices):
        target = tuple(value * scale for value in (obj.matrix_world @ vertex.co))
        point = points[3 * index:3 * index + 3]
        if not all(map(isfinite, (*point, *target))) or dist(point, target) > POSITION_TOLERANCE:
            raise ValueError(f'顶点 {index} 的同索引世界坐标不一致')
        # A source point within tolerance of its index cannot match a second
        # target if all targets are separated by more than twice the tolerance.
        cell = tuple(floor(value / spacing) for value in target)
        for offset in NEIGHBORS:
            adjacent = tuple(value + step for value, step in zip(cell, offset))
            if any(dist(target, other) <= spacing for other in buckets.get(adjacent, ())):
                raise ValueError(f'顶点 {index} 与其他顶点重合或过近，无法唯一验证编号')
        buckets[cell].append(target)

    polygons = obj.data.polygons
    face_count, corners = source['faces'], source['corners']
    if face_count != len(polygons) or corners != len(obj.data.loops) or not face_count:
        raise ValueError('Maya 与 Blender 的面拓扑数量不一致')
    topology = _read(path / 'mesh-0.faces', face_count + corners, 'I')
    counts, ids = topology[:face_count], topology[face_count:]
    maya_faces = Counter()
    start = 0
    for count in counts:
        face = ids[start:start + count]
        if count < 3 or len(face) != count or len(set(face)) != count or max(face) >= len(vertices):
            raise ValueError('Maya 面拓扑包含无效顶点编号')
        maya_faces[_face_key(face)] += 1
        start += count
    if start != corners or maya_faces != Counter(_face_key(list(poly.vertices)) for poly in polygons):
        raise ValueError('Maya 与 Blender 的同索引面拓扑不一致')


def _fbx_name(name):
    return ''.join(f'FBXASC{byte:03d}' if byte in (32, 46) or byte >= 128 else chr(byte)
                   for byte in name.encode('utf-8'))


def _match_bones(bones, influences):
    candidates = defaultdict(set)
    for bone in bones:
        candidates[bone.name].add(bone.name)
        candidates[_fbx_name(bone.name)].add(bone.name)
    matched = {}
    for influence in influences:
        short = influence.rsplit('|', 1)[-1]
        names = candidates.get(short, set()) | candidates.get(short.rsplit(':', 1)[-1], set())
        if len(names) != 1:
            detail = '、'.join(sorted(names)) if names else '无'
            raise ValueError(f'Maya influence {influence} 无法唯一匹配绑定骨架中的骨骼（候选：{detail}）')
        name = next(iter(names))
        if name in matched:
            raise ValueError(f'Maya influence {matched[name]} 和 {influence} 均匹配骨骼 {name}')
        matched[name] = influence
    if not matched:
        raise ValueError('Maya 没有可发送的 influence')
    return list(matched)


def _weight_rows(path, vertices, names):
    values = _read(path / 'mesh-0.weights', vertices * len(names), 'd')
    groups = {name: defaultdict(list) for name in names}
    for vertex in range(vertices):
        start = vertex * len(names)
        row = values[start:start + len(names)]
        if not any(row) or any(not isfinite(value) or not 0 <= value <= 1 for value in row):
            raise ValueError(f'顶点 {vertex} 包含全零、非有限或超出 0～1 范围的权重')
        for name, weight in zip(names, row):
            if weight:
                groups[name][weight].append(vertex)
    return groups


def _write_groups(obj, new_weights, *, verify=False):
    groups = obj.vertex_groups
    existing = {groups[name].index: name for name in new_weights if name in groups}
    if any(groups[name].lock_weight for name in existing.values()):
        raise ValueError('目标骨骼顶点组已锁定')
    previous = {name: defaultdict(list) for name in existing.values()}
    for vertex in obj.data.vertices:
        for item in vertex.groups:
            if item.group in existing:
                previous[existing[item.group]][item.weight].append(vertex.index)
    active = groups.active_index
    created = []
    touched = []
    all_ids = list(range(len(obj.data.vertices)))
    try:
        for name, weights in new_weights.items():
            group = groups.get(name)
            if group is None:
                group = groups.new(name=name)
                created.append(group)
                if group.name != name:
                    raise RuntimeError(f'无法按骨骼名称创建顶点组 {name}')
            else:
                touched.append(name)
                group.remove(all_ids)
            for weight, ids in weights.items():
                group.add(ids, weight, 'REPLACE')
        if verify:
            pending = {groups[name].index: iter(zip(weights.vertices, weights.weights))
                       for name, weights in new_weights.items()}
            for vertex in obj.data.vertices:
                for item in vertex.groups:
                    if item.group in pending and next(pending[item.group], None) != (vertex.index, item.weight):
                        raise RuntimeError(f'顶点 {vertex.index} 的权重读回与发送端不一致')
            if any(next(rows, None) is not None for rows in pending.values()):
                raise RuntimeError('Blender 权重读回缺少源影响')
    except Exception as exc:
        try:
            for group in reversed(created):
                groups.remove(group)
            for name in touched:
                group = groups[name]
                group.remove(all_ids)
                for weight, ids in previous[name].items():
                    group.add(ids, weight, 'REPLACE')
        except Exception as rollback:
            raise RuntimeError(f'写入失败且恢复失败：{exc}；{rollback}') from exc
        raise RuntimeError(f'写入失败，已恢复原权重：{exc}') from exc
    finally:
        if groups:
            groups.active_index = active


def receive_maya(directory, source, target):
    path = Path(directory).resolve()
    if not path.is_dir() or not path.name.startswith('qz-skin-transfer-'):
        raise ValueError('无效的权重发送临时目录')
    obj, rig, identity = _target()
    if identity != target:
        raise ValueError(f'Blender 活动目标已变化（预检目标：{target["name"]}）')
    _verify_geometry(obj, path, source)
    names = _match_bones(rig.data.bones, source['bone_names'])
    weights = _weight_rows(path, source['vertices'], names)
    _write_groups(obj, weights)
    return dict(name=obj.name, armature=rig.name, vertices=source['vertices'], groups=len(names))


def _transfer_target(source):
    import bpy
    from blender_actions._skin_weight_ops import _binding, _check_mesh, _linear

    scene = bpy.context.scene
    if (not isinstance(source, dict) or not isinstance(source.get("name"), str) or not source["name"]
            or type(source.get("vertices")) is not int or source["vertices"] < 1):
        raise ValueError("源模型名称或顶点数无效")
    obj = SceneNames((obj.name, obj) for obj in scene.objects if obj.type == "MESH").require(
        source["name"], "模型")
    if obj.mode != "OBJECT":
        raise ValueError(f"请将 Blender 目标模型 {obj.name} 切换到物体模式")
    _check_mesh(obj)
    if len(obj.data.vertices) != source["vertices"]:
        raise ValueError(f"模型 {obj.name} 顶点数不一致：源 {source['vertices']}，Blender {len(obj.data.vertices)}")
    modifiers = [modifier for modifier in obj.modifiers if modifier.type == "ARMATURE"]
    if len(modifiers) == 1 and modifiers[0].object is None:
        skin, rig = modifiers[0], None
        if not skin.use_vertex_groups or skin.use_bone_envelopes or skin.vertex_group or skin.use_multi_modifier:
            raise ValueError("未绑定的骨架修改器需要使用单层骨骼顶点组")
    else:
        skin, rig = _binding(scene, obj, required=False)
    _linear(skin)
    if skin is not None and not skin.show_viewport:
        raise ValueError("目标骨架修改器未启用")
    identity = dict(name=obj.name, scene=scene.session_uid, mesh=obj.session_uid, data=obj.data.session_uid,
                    vertices=len(obj.data.vertices), modifier=skin.as_pointer() if skin else None,
                    rig=rig.session_uid if rig else None, rig_data=rig.data.session_uid if rig else None)
    return obj, skin, rig, identity


_TRANSFER_TARGETS = OrderedDict()


def target_transfer(source):
    identity = _transfer_target(source)[3]
    identity["token"] = uuid4().hex
    _TRANSFER_TARGETS[identity["token"]] = (time.monotonic(), identity.copy(), source["name"])
    if len(_TRANSFER_TARGETS) > 8:
        _TRANSFER_TARGETS.popitem(last=False)
    return identity


def _transfer_bones(bones, names):
    return SceneNames((bone.name, bone.name) for bone in bones).bones(names)


def _transfer_rig(scene, rig, names):
    from blender_actions._skin_weight_ops import _deform_bones

    if rig is not None:
        return rig, _transfer_bones(_deform_bones(rig), names)
    matches, errors = [], []
    for candidate in scene.objects:
        if candidate.type == "ARMATURE":
            try:
                matches.append((candidate, _transfer_bones(_deform_bones(candidate), names)))
            except ValueError as exc:
                errors.append(f"{candidate.name}：{exc}")
    if not matches:
        detail = "；".join(errors) if errors else "场景没有骨架"
        raise ValueError(f"找不到可绑定的 Blender 骨架（所需骨骼 {'、'.join(names)}）：{detail}")
    if len(matches) != 1:
        raise ValueError("多个 Blender 骨架包含所需骨骼：" + "、".join(rig.name for rig, _ in matches))
    return matches[0]


class _TransferGroup:
    def __init__(self):
        self.vertices = array('I')
        self.weights = array('f')

    def add(self, vertex, weight):
        self.vertices.append(vertex)
        self.weights.append(weight)

    def items(self):
        for start in range(0, len(self.vertices), 4096):
            grouped = defaultdict(list)
            for vertex, weight in zip(self.vertices[start:start + 4096], self.weights[start:start + 4096]):
                grouped[weight].append(vertex)
            yield from grouped.items()


def _transfer_rows(path, vertices, names):
    width = len(names)
    row_bytes = width * 8
    if path.stat().st_size != vertices * row_bytes:
        raise ValueError('密集权重文件尺寸不匹配')
    groups = {name: _TransferGroup() for name in names}
    batch = max(1, 65536 // width)
    with path.open('rb') as stream:
        for start in range(0, vertices, batch):
            count = min(batch, vertices - start)
            values = array('d')
            values.fromfile(stream, count * width)
            if sys.byteorder != 'little':
                values.byteswap()
            for row_index in range(count):
                vertex = start + row_index
                row = values[row_index * width:(row_index + 1) * width]
                if not any(row) or any(not isfinite(value) or not 0. <= value <= 1. for value in row):
                    raise ValueError(f'顶点 {vertex} 包含全零、非有限或超出 0～1 范围的权重')
                for name, value, rounded in zip(names, row, array('f', row)):
                    if value:
                        if not rounded:
                            raise ValueError(f'顶点 {vertex} 的骨骼 {name} 权重低于 Blender 可表示精度')
                        groups[name].add(vertex, rounded)
    return groups


def receive_transfer(directory, source, target):
    import bpy
    from blender_actions._skin_weight_ops import TRANSFER_MAX_VALUES, _deform_bones

    path = Path(directory).resolve()
    if not path.is_dir() or not path.name.startswith('qz-skin-transfer-'):
        raise ValueError('无效的权重发送临时目录')
    if not isinstance(target, dict) or not isinstance(target.get('token'), str):
        raise ValueError('缺少 Blender 目标预检身份')
    captured = _TRANSFER_TARGETS.pop(target['token'], None)
    if captured is None or time.monotonic() - captured[0] > 1800 or target != captured[1]:
        raise ValueError('Blender 目标预检已失效或身份已变化')
    if not isinstance(source, dict) or source.get('name') != captured[2]:
        raise ValueError('源模型名称与 Blender 目标预检不符')
    vertices = source.get('vertices')
    names = source.get('bone_names')
    if (not isinstance(names, list) or not names or any(not isinstance(name, str) or not name for name in names)
            or len(set(names)) != len(names)):
        raise ValueError('源骨骼名称缺失、无效或重复')
    if type(vertices) is not int or vertices < 1:
        raise ValueError('源顶点数量无效')
    if vertices * len(names) > TRANSFER_MAX_VALUES:
        raise ValueError('源密集权重超过 128 MiB 直传上限')
    method = source.get('skinning_method', 0)
    if type(method) is not int or method != 0:
        raise ValueError('Blender 直发接收只支持普通线性蒙皮')
    obj, skin, rig, identity = _transfer_target(source)
    if identity != {key: value for key, value in target.items() if key != 'token'}:
        raise ValueError('Blender 目标网格或绑定已变化，请重新发送')
    incoming = _transfer_rows(path / 'mesh-0.weights', vertices, names)
    used = [name for name in names if incoming[name].vertices]
    previous_rig = rig
    rig, matched = _transfer_rig(bpy.context.scene, previous_rig, used)
    weights = {name: incoming[source_name] for source_name, name in zip(used, matched)}
    for bone in _deform_bones(rig):
        if bone.name in obj.vertex_groups:
            weights.setdefault(bone.name, _TransferGroup())

    added = sum(obj.vertex_groups.get(name) is None for name in matched)
    created = None
    try:
        if skin is None:
            created = obj.modifiers.new(name='Armature', type='ARMATURE')
            created.object = rig
        elif previous_rig is None:
            skin.object = rig
        _write_groups(obj, weights, verify=True)
    except Exception:
        if created is not None:
            obj.modifiers.remove(created)
        elif skin is not None and previous_rig is None:
            skin.object = None
        raise
    return dict(name=obj.name, armature=rig.name, vertices=vertices, groups=len(matched),
                added_bones=added, created_skin=created is not None)


ACTIONS = {'skin_weights_target_maya': target_maya, 'skin_weights_receive_maya': receive_maya,
           'skin_weights_target_transfer': target_transfer, 'skin_weights_receive_transfer': receive_transfer}
