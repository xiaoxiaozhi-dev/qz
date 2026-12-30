"""Receive indexed skin weights and optional DQ blend values into a named Maya mesh."""
from array import array
from collections import OrderedDict
from copy import deepcopy
from math import isfinite
from pathlib import Path
from tempfile import TemporaryFile
import time
from uuid import uuid4

from maya_actions.skin_weights import _Mesh, _bytes, _read
from maya_bridge import register_action
from max_bridge.skin_transfer_names import SceneNames


MAX_VALUES = 16_777_216
_TARGETS = OrderedDict()


def _target(cmds, source, follow_source_skinning):
    from maya.api import OpenMaya as om

    if (not isinstance(source, dict) or type(source.get("name")) is not str or not source["name"]
            or type(source.get("vertices")) is not int or source["vertices"] < 1):
        raise ValueError("源模型名称或顶点数无效")
    shapes = cmds.ls(type="mesh", long=True, noIntermediate=True) or []
    shape = SceneNames((path.rsplit("|", 1)[0], path) for path in shapes).require(source["name"], "模型")
    selection = om.MSelectionList()
    selection.add(shape)
    path = selection.getDagPath(0)
    if path.isInstanced():
        raise ValueError("Maya 目标必须是独立网格实例")
    count = om.MFnMesh(path).numVertices
    if count != source["vertices"]:
        raise ValueError(f"模型 {source['name']} 顶点数不一致：源 {source['vertices']}，Maya {count}")
    skins = list(dict.fromkeys(n for n in cmds.listHistory(shape, pruneDagObjects=True) or []
                               if cmds.nodeType(n) == "skinCluster"))
    if len(skins) > 1:
        raise ValueError("目标有多个 skinCluster")
    skin = skins[0] if skins else None
    method = cmds.getAttr(skin + ".skinningMethod") if skin else None
    if method not in (None, 0) and not follow_source_skinning:
        raise ValueError("普通权重直传的 Maya 目标必须使用线性蒙皮")
    bones = (cmds.skinCluster(skin, q=True, influence=True) or []) if skin else []
    identity = dict(name=shape.rsplit("|", 2)[-2], scene=cmds.file(q=True, sceneName=True),
                    shape=shape, shape_uuid=cmds.ls(shape, uuid=True)[0], vertices=count,
                    skin=cmds.ls(skin, uuid=True)[0] if skin else None,
                    skinning_method=method, follow_source_skinning=follow_source_skinning,
                    bones=bones)
    return shape, skin, identity, om.MObjectHandle(path.node())


@register_action("skin_weights_target_transfer")
def target_transfer(source, follow_source_skinning=False):
    from maya import cmds

    if type(follow_source_skinning) is not bool:
        raise ValueError("源蒙皮方式同步参数无效")
    _, _, identity, handle = _target(cmds, source, follow_source_skinning)
    identity["token"] = uuid4().hex
    _TARGETS[identity["token"]] = (time.monotonic(), deepcopy(identity), handle, source["name"])
    if len(_TARGETS) > 8:
        _TARGETS.popitem(last=False)
    return identity


def _stage(directory, source, follow_source_skinning, validated, blend):
    path = Path(directory).resolve()
    if not path.is_dir() or not path.name.startswith("qz-skin-transfer-"):
        raise ValueError("无效的权重交换目录")
    names = source.get("bone_names")
    if (not isinstance(names, list) or not names or any(type(name) is not str or not name for name in names)
            or len(set(names)) != len(names)):
        raise ValueError("源骨骼名称缺失、无效或重复")
    method = source.get("skinning_method", None if follow_source_skinning else 0)
    if type(method) is not int or method not in (0, 2) or (method == 2 and not follow_source_skinning):
        raise ValueError("源蒙皮方式无效，应为线性或融合权重")
    vertices, width = source["vertices"], len(names)
    if vertices * width > MAX_VALUES:
        raise ValueError("源权重矩阵超过 128 MiB 直传上限")
    file = path / "mesh-0.weights"
    if file.stat().st_size != vertices * width * 8:
        raise ValueError("源权重文件尺寸不匹配")
    used = set()
    maximum = 0
    batch = max(1, min(2048, 262144 // width))
    with file.open("rb") as stream:
        for first in range(0, vertices, batch):
            count = min(batch, vertices - first)
            values = _read(stream, count * width)
            for row in range(count):
                weights = values[row * width:(row + 1) * width]
                if not all(isfinite(w) and w >= 0 for w in weights) or not any(weights):
                    raise ValueError(f"源顶点 {first + row} 含负值、非有限值或全零权重")
                positive = [column for column, weight in enumerate(weights) if weight > 0]
                used.update(positive)
                maximum = max(maximum, len(positive))
            validated.write(_bytes(values))
        if stream.read(1):
            raise ValueError("源权重文件大小发生变化")
    if method == 2:
        dq_file = path / "mesh-0.dq"
        if not dq_file.is_file() or dq_file.stat().st_size != vertices * 8:
            raise ValueError("源 DQ 权重文件缺失或尺寸不匹配，请重载 Max 动作库后重试")
        with dq_file.open("rb") as stream:
            for first in range(0, vertices, 2048):
                values = _read(stream, min(2048, vertices - first))
                if any(not 0. <= value <= 1. for value in values):
                    raise ValueError("源 DQ 权重含非有限值或超出 0～1")
                blend.write(_bytes(values))
            if stream.read(1):
                raise ValueError("源 DQ 权重文件大小发生变化")
    return names, sorted(used), maximum, method


def _batches(mesh, source_width):
    end = mesh.vertices
    size = min(mesh.batch_size, max(1, 262144 // source_width))
    for start in range(0, end, size):
        yield list(range(start, min(end, start + size)))


def _write_verified(mesh, ids, values):
    mesh.write(ids, values)
    if array("d", mesh.read(ids)) != values:
        raise RuntimeError("Maya 写入后的权重与交换数据不一致")


def _read_blend(mesh, ids):
    values = mesh.fn.getBlendWeights(mesh.path, mesh.component(ids))
    if len(values) != len(ids):
        raise RuntimeError("Maya 返回的 DQ 权重数量不匹配")
    return array("d", values)


def _write_blend(mesh, ids, values):
    mesh.fn.setBlendWeights(mesh.path, mesh.component(ids), mesh.om.MDoubleArray(values))
    if _read_blend(mesh, ids) != values:
        raise RuntimeError("Maya 写入后的 DQ 权重与交换数据不一致")


def _remap_rows(source, columns, width, count, target_width):
    values = array("d", [0.]) * (count * target_width)
    for src, dst in columns.items():
        values[dst::target_width] = source[src::width]
    return values


def _incoming(mesh, columns, width, stream):
    stream.seek(0)
    for ids in _batches(mesh, width):
        source = _read(stream, len(ids) * width)
        yield ids, _remap_rows(source, columns, width, len(ids), mesh.width)


def _indices(mesh, columns):
    influence_order = {bone.fullPathName(): index for index, bone in enumerate(mesh.influences)}
    return {column: influence_order[bone] for column, bone in columns.items()}


def _set_locked_value(cmds, plug, value):
    locked = cmds.getAttr(plug, lock=True)
    if locked:
        cmds.setAttr(plug, lock=False)
    try:
        cmds.setAttr(plug, value)
    finally:
        if locked:
            cmds.setAttr(plug, lock=True)


def _apply(cmds, shape, skin, matches, width, maximum, method, validated, backup, blend, blend_backup):
    old_mesh = _Mesh(shape) if skin else None
    previous = [bone.fullPathName() for bone in old_mesh.influences] if old_mesh else []
    missing = [bone for bone in matches.values() if bone not in previous]
    settings = old_mesh.settings() if old_mesh else []
    known = {plug for plug, _, _ in settings}
    for bone in missing:
        plug = bone + ".liw"
        if plug not in known and cmds.objExists(plug):
            settings.append((plug, cmds.getAttr(plug), cmds.getAttr(plug, lock=True)))
    old_limit = cmds.getAttr(skin + ".maxInfluences") if skin else None
    old_method = cmds.getAttr(skin + ".skinningMethod") if skin else None
    write_dq = method == 2
    if old_mesh:
        for ids in _batches(old_mesh, len(previous)):
            backup.write(_bytes(old_mesh.read(ids)))
            if write_dq:
                blend_backup.write(_bytes(_read_blend(old_mesh, ids)))

    created = None
    added = []
    changed_weights = changed_dq = 0
    try:
        if old_mesh:
            old_mesh.set_settings(settings)
            for bone in missing:
                added.append(bone)
                cmds.skinCluster(skin, edit=True, addInfluence=bone, weight=0., lockWeights=False)
        else:
            for plug, _, locked in settings:
                if locked:
                    cmds.setAttr(plug, lock=False)
                cmds.setAttr(plug, 0)
            created = cmds.skinCluster(list(matches.values()), shape, toSelectedBones=True,
                                       maximumInfluences=maximum, obeyMaxInfluences=False)[0]
            skin = created
        mesh = _Mesh(shape)
        known = {plug for plug, _, _ in settings}
        settings.extend(item for item in mesh.settings() if item[0] not in known)
        mesh.set_settings(settings)
        limit = cmds.getAttr(skin + ".maxInfluences")
        if limit < maximum:
            _set_locked_value(cmds, skin + ".maxInfluences", maximum)
        columns = _indices(mesh, matches)
        backup.seek(0)
        blend.seek(0)
        blend_backup.seek(0)
        old_columns = _indices(mesh, dict(enumerate(previous)))
        for ids, values in _incoming(mesh, columns, width, validated):
            if old_mesh:
                saved = _read(backup, len(ids) * len(previous))
                saved = _remap_rows(saved, old_columns, len(previous), len(ids), mesh.width)
                if saved != values:
                    changed_weights += sum(saved[i:i + mesh.width] != values[i:i + mesh.width]
                                           for i in range(0, len(values), mesh.width))
            else:
                changed_weights += len(ids)
            if array("d", mesh.read(ids)) != values:
                _write_verified(mesh, ids, values)
            if write_dq:
                values_dq = _read(blend, len(ids))
                saved_dq = _read(blend_backup, len(ids)) if old_mesh else _read_blend(mesh, ids)
                changed_dq += sum(before != after for before, after in zip(saved_dq, values_dq))
                if _read_blend(mesh, ids) != values_dq:
                    _write_blend(mesh, ids, values_dq)
        method_plug = skin + ".skinningMethod"
        if cmds.getAttr(method_plug) != method:
            _set_locked_value(cmds, method_plug, method)
        mesh.set_settings(settings, restore=True)
        if cmds.getAttr(method_plug) != method:
            raise RuntimeError("Maya 未切换到要求的蒙皮方式")
        blend.seek(0)
        for ids, values in _incoming(mesh, columns, width, validated):
            if array("d", mesh.read(ids)) != values:
                raise RuntimeError("恢复原蒙皮设置后权重无法原样保留")
            if write_dq and _read_blend(mesh, ids) != _read(blend, len(ids)):
                raise RuntimeError("恢复原蒙皮设置后 DQ 权重无法原样保留")
    except Exception as exc:
        try:
            if old_mesh is None:
                if created:
                    cmds.delete(created)
                for plug, value, locked in settings:
                    if cmds.objExists(plug):
                        _set_locked_value(cmds, plug, value)
                        cmds.setAttr(plug, lock=locked)
            else:
                influences = set(cmds.ls(cmds.skinCluster(skin, q=True, influence=True), long=True) or [])
                try:
                    old_mesh.set_settings(settings)
                    for bone in reversed(added):
                        if bone in influences:
                            cmds.skinCluster(skin, edit=True, removeInfluence=bone)
                    restored = _Mesh(shape)
                    _set_locked_value(cmds, skin + ".maxInfluences", old_limit)
                    columns = _indices(restored, dict(enumerate(previous)))
                    blend_backup.seek(0)
                    for ids, values in _incoming(restored, columns, len(previous), backup):
                        _write_verified(restored, ids, values)
                        if write_dq:
                            _write_blend(restored, ids, _read(blend_backup, len(ids)))
                    if cmds.getAttr(skin + ".skinningMethod") != old_method:
                        _set_locked_value(cmds, skin + ".skinningMethod", old_method)
                finally:
                    old_mesh.set_settings(settings, restore=True)
        except Exception as restore:
            raise RuntimeError(f"Maya 写入失败：{exc}；恢复失败：{restore}") from exc
        raise RuntimeError(f"Maya 写入失败，已恢复原绑定和权重：{exc}") from exc
    return dict(added_bones=len(missing), created_skin=bool(created), skinning_method=method,
                method_changed=old_method is not None and old_method != method,
                changed_weight_vertices=changed_weights, changed_dq_vertices=changed_dq)


@register_action("skin_weights_receive_transfer")
def receive_transfer(directory, source, target):
    from maya import cmds
    from maya.api import OpenMaya as om

    if not isinstance(target, dict) or type(target.get("token")) is not str:
        raise ValueError("缺少 Maya 目标预检身份")
    captured = _TARGETS.pop(target["token"], None)
    if captured is None or time.monotonic() - captured[0] > 1800 or target != captured[1]:
        raise ValueError("Maya 目标预检已失效或身份不一致")
    if not isinstance(source, dict) or source.get("name") != captured[3]:
        raise ValueError("源模型名称与 Maya 目标预检不符")
    follow_source_skinning = captured[1]["follow_source_skinning"]
    shape, skin, identity, handle = _target(cmds, source, follow_source_skinning)
    if (not captured[2].isValid() or captured[2].object() != handle.object()
            or identity != {key: value for key, value in target.items() if key != "token"}):
        raise ValueError("Maya 目标网格或绑定身份已变化")
    with (TemporaryFile() as validated, TemporaryFile() as backup,
          TemporaryFile() as blend, TemporaryFile() as blend_backup):
        names, used, maximum, method = _stage(directory, source, follow_source_skinning, validated, blend)
        model = shape.rsplit("|", 1)[0]
        bones = cmds.ls(type=("joint", "transform"), long=True) or []
        matched = SceneNames((bone, bone) for bone in dict.fromkeys(bones) if bone != model).bones(
            [names[column] for column in used])
        previous = om.MGlobal.getActiveSelectionList()
        try:
            result = _apply(cmds, shape, skin, dict(zip(used, matched)), len(names), maximum, method,
                            validated, backup, blend, blend_backup)
        finally:
            om.MGlobal.setActiveSelectionList(previous)
    return dict(result, name=identity["name"], target_shape=shape, vertices=identity["vertices"])
