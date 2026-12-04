"""Receive ordinary weights by vertex ID into a named Maya scene mesh."""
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


def _target(cmds, source):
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
    if skin and cmds.getAttr(skin + ".skinningMethod") != 0:
        raise ValueError("Maya 目标必须使用线性蒙皮")
    bones = (cmds.skinCluster(skin, q=True, influence=True) or []) if skin else []
    identity = dict(name=shape.rsplit("|", 2)[-2], scene=cmds.file(q=True, sceneName=True),
                    shape=shape, shape_uuid=cmds.ls(shape, uuid=True)[0], vertices=count,
                    skin=cmds.ls(skin, uuid=True)[0] if skin else None,
                    bones=bones)
    return shape, skin, identity, om.MObjectHandle(path.node())


@register_action("skin_weights_target_transfer")
def target_transfer(source):
    from maya import cmds

    _, _, identity, handle = _target(cmds, source)
    identity["token"] = uuid4().hex
    _TARGETS[identity["token"]] = (time.monotonic(), deepcopy(identity), handle, source["name"])
    if len(_TARGETS) > 8:
        _TARGETS.popitem(last=False)
    return identity


def _stage(directory, source, validated):
    path = Path(directory).resolve()
    if not path.is_dir() or not path.name.startswith("qz-skin-transfer-"):
        raise ValueError("无效的权重交换目录")
    names = source.get("bone_names")
    if (not isinstance(names, list) or not names or any(type(name) is not str or not name for name in names)
            or len(set(names)) != len(names)):
        raise ValueError("源骨骼名称缺失、无效或重复")
    if type(source.get("skinning_method", 0)) is not int or source.get("skinning_method", 0) != 0:
        raise ValueError("Maya 直发接收只支持普通线性蒙皮")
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
    return names, sorted(used), maximum


def _batches(mesh, source_width):
    end = mesh.vertices
    size = min(mesh.batch_size, max(1, 262144 // source_width))
    for start in range(0, end, size):
        yield list(range(start, min(end, start + size)))


def _write_verified(mesh, ids, values):
    mesh.write(ids, values)
    if array("d", mesh.read(ids)) != values:
        raise RuntimeError("Maya 写入后的权重与交换数据不一致")


def _incoming(mesh, columns, width, stream):
    stream.seek(0)
    for ids in _batches(mesh, width):
        source = _read(stream, len(ids) * width)
        values = array("d", [0.]) * (len(ids) * mesh.width)
        for src, dst in columns.items():
            values[dst::mesh.width] = source[src::width]
        yield ids, values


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


def _apply(cmds, shape, skin, matches, width, maximum, validated, backup):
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
    if old_mesh:
        for ids in _batches(old_mesh, len(previous)):
            backup.write(_bytes(old_mesh.read(ids)))

    created = None
    added = []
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
        for ids, values in _incoming(mesh, columns, width, validated):
            _write_verified(mesh, ids, values)
        mesh.set_settings(settings, restore=True)
        for ids, values in _incoming(mesh, columns, width, validated):
            if array("d", mesh.read(ids)) != values:
                raise RuntimeError("恢复原蒙皮设置后权重无法原样保留")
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
                    for ids, values in _incoming(restored, columns, len(previous), backup):
                        _write_verified(restored, ids, values)
                finally:
                    old_mesh.set_settings(settings, restore=True)
        except Exception as restore:
            raise RuntimeError(f"Maya 写入失败：{exc}；恢复失败：{restore}") from exc
        raise RuntimeError(f"Maya 写入失败，已恢复原绑定和权重：{exc}") from exc
    return len(missing), bool(created)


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
    shape, skin, identity, handle = _target(cmds, source)
    if (not captured[2].isValid() or captured[2].object() != handle.object()
            or identity != {key: value for key, value in target.items() if key != "token"}):
        raise ValueError("Maya 目标网格或绑定身份已变化")
    with TemporaryFile() as validated, TemporaryFile() as backup:
        names, used, maximum = _stage(directory, source, validated)
        model = shape.rsplit("|", 1)[0]
        bones = cmds.ls(type=("joint", "transform"), long=True) or []
        matched = SceneNames((bone, bone) for bone in dict.fromkeys(bones) if bone != model).bones(
            [names[column] for column in used])
        previous = om.MGlobal.getActiveSelectionList()
        try:
            added, created = _apply(cmds, shape, skin, dict(zip(used, matched)), len(names), maximum,
                                    validated, backup)
        finally:
            om.MGlobal.setActiveSelectionList(previous)
    return dict(name=identity["name"], vertices=identity["vertices"], added_bones=added, created_skin=created)
