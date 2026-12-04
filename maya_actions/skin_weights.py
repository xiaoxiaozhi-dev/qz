"""Maya 主线程蒙皮读写。不依赖 NumPy，不解除绑定，不改 blendWeights。"""

from array import array
from contextlib import contextmanager, nullcontext
import math
from pathlib import Path
import struct
import sys
import time
import uuid

from maya_bridge import register_action

BLOCK_VALUES = 262144
VERIFY_AFTER_WRITE = False  # 仅开发调试时开启；正常成功写入不重复读取权重。
_JOBS = {}


@contextmanager
def _stage(timings, key):
    started = time.perf_counter()
    try:
        yield
    finally:
        timings[key] = timings.get(key, 0.0) + time.perf_counter() - started


def _timed(timings, key, function, *args, **kwargs):
    with _stage(timings, key):
        return function(*args, **kwargs)


def _write_snapshot(file, weights, timings):
    payload = _timed(timings, "maya_encode", _bytes, weights)
    _timed(timings, "maya_file_write", file.write, payload)


def _bytes(values, code="d"):
    # Maya 2024 实测批量打包更快；保持 little-endian float64，不改权重精度。
    # 调用方已按 BLOCK_VALUES 分块，临时参数序列不会随整个模型增长。
    return struct.pack(f"<{len(values)}{code}", *values)


def _read(file, count, code="d"):
    data = array(code)
    data.fromfile(file, count)
    if sys.byteorder != "little":
        data.byteswap()
    return data


def _selected_meshes(cmds):
    meshes, errors = [], []
    for node in cmds.ls(selection=True, long=True, objectsOnly=True) or []:
        shapes = ([node] if cmds.nodeType(node) == "mesh" else
                  cmds.listRelatives(node, shapes=True, noIntermediate=True, fullPath=True) or [])
        shapes = [s for s in shapes if cmds.nodeType(s) == "mesh"
                  and not cmds.getAttr(s + ".intermediateObject")]
        if not shapes:
            errors.append({"mesh": node, "error": "不是多边形网格"})
        for shape in shapes:
            if shape not in meshes:
                meshes.append(shape)
    return meshes, errors


class _Mesh:
    def __init__(self, shape):
        from maya import cmds
        import maya.api.OpenMaya as om
        import maya.api.OpenMayaAnim as oma
        self.cmds, self.om = cmds, om
        self.shape = shape
        skins = list(dict.fromkeys(n for n in (cmds.listHistory(shape, pruneDagObjects=True) or [])
                                   if cmds.nodeType(n) == "skinCluster"))
        if len(skins) != 1:
            raise ValueError("需要恰好一个 skinCluster（无蒙皮或多层蒙皮暂不支持）")
        self.skin = skins[0]
        selection = om.MSelectionList()
        selection.add(shape)
        self.path = selection.getDagPath(0)
        selection = om.MSelectionList()
        selection.add(self.skin)
        self.fn = oma.MFnSkinCluster(selection.getDependNode(0))
        mesh_fn = om.MFnMesh(self.path)
        self.vertices = mesh_fn.numVertices
        self.influences = self.fn.influenceObjects()
        self.width = len(self.influences)
        if not self.vertices or not self.width:
            raise ValueError("网格没有顶点或 influence")
        self.batch_size = max(1, min(2048, BLOCK_VALUES // self.width))

    def component(self, ids):
        fn = self.om.MFnSingleIndexedComponent()
        obj = fn.create(self.om.MFn.kMeshVertComponent)
        fn.addElements(ids)
        return obj

    def read(self, ids):
        weights, width = self.fn.getWeights(self.path, self.component(ids))
        if width != self.width or len(weights) != len(ids) * width:
            raise ValueError("Maya 返回的权重矩阵尺寸不匹配")
        return weights

    def write(self, ids, values):
        self.fn.setWeights(self.path, self.component(ids), self.om.MIntArray(range(self.width)),
                           self.om.MDoubleArray(values), normalize=False, returnOldWeights=False)

    def settings(self):
        plugs = [self.skin + ".normalizeWeights", self.skin + ".maintainMaxInfluences"]
        plugs.extend(p.fullPathName() + ".liw" for p in self.influences
                     if self.cmds.objExists(p.fullPathName() + ".liw"))
        return [(p, self.cmds.getAttr(p), self.cmds.getAttr(p, lock=True)) for p in plugs]

    def set_settings(self, settings, restore=False):
        errors = []
        for plug, value, locked in (reversed(settings) if restore else settings):
            try:
                if self.cmds.getAttr(plug, lock=True):
                    self.cmds.setAttr(plug, lock=False)
                self.cmds.setAttr(plug, value if restore else 0)
                if restore and locked:
                    self.cmds.setAttr(plug, lock=True)
            except Exception as exc:
                errors.append(f"{plug}: {exc}")
        if errors:
            raise RuntimeError("临时写入设置处理失败：" + "; ".join(errors))


def _patch_files(directory, patch, mesh, limit):
    index, count, width = patch["index"], patch["count"], patch["width"]
    if type(count) is not int or count < 0 or width != limit:
        raise ValueError("权重补丁参数错误")
    paths = [directory / f"mesh-{index}.{suffix}" for suffix in ("ids", "cols", "values")]
    for path, length in zip(paths, (count * 4, count * width * 4, count * width * 8)):
        if path.stat().st_size != length:
            raise ValueError("权重补丁文件长度错误")
    return paths


def _patch_batches(directory, patch, mesh, limit, paths=None):
    paths = _patch_files(directory, patch, mesh, limit) if paths is None else paths
    count, width = patch["count"], patch["width"]
    previous = -1
    with paths[0].open("rb") as ids_file, paths[1].open("rb") as cols_file, paths[2].open("rb") as val_file:
        for start in range(0, count, mesh.batch_size):
            size = min(mesh.batch_size, count - start)
            ids = list(_read(ids_file, size, "I"))
            cols = _read(cols_file, size * width, "I")
            values = _read(val_file, size * width)
            dense = array("d", [0.0]) * (size * mesh.width)
            for row, vertex in enumerate(ids):
                if not previous < vertex < mesh.vertices:
                    raise ValueError("补丁顶点编号越界、重复或顺序错误")
                previous = vertex
                columns = cols[row * width:(row + 1) * width]
                weights = values[row * width:(row + 1) * width]
                if any(c >= mesh.width for c in columns):
                    raise ValueError("补丁 influence 编号越界")
                for column, weight in zip(columns, weights):
                    dense[row * mesh.width + column] = weight
            yield ids, dense


def _original_rows(source, ids, width):
    result = array("d")
    with source.open("rb") as file:
        for vertex in ids:
            file.seek(vertex * width * 8)
            result.extend(_read(file, width))
    return result


def _verify(mesh, ids, expected):
    actual = mesh.read(ids)
    if len(actual) != len(expected) or any(not math.isfinite(a) or abs(a - b) > 1e-10
                                         for a, b in zip(actual, expected)):
        raise RuntimeError("Maya 写回后的权重与计算结果不一致")


def _apply_patch(mesh, entry, directory, patch, threshold, timings):
    source = directory / f'mesh-{entry["index"]}.weights'
    # 只确认接口所需的文件尺寸，不重新读取场景或预扫描整份补丁。
    with _stage(timings, "maya_match"):
        paths = _patch_files(directory, patch, mesh, threshold)
    if not patch["count"]:
        return 0
    settings, attempted = _timed(timings, "maya_write", mesh.settings), []
    try:
        with _stage(timings, "maya_write"):
            mesh.set_settings(settings)
            for ids, dense in _patch_batches(directory, patch, mesh, threshold, paths):
                attempted.append(ids)  # 当前批次部分写入后抛异常，也必须恢复。
                mesh.write(ids, dense)
            mesh.set_settings(settings, restore=True)
        if VERIFY_AFTER_WRITE:
            with _stage(timings, "maya_verify"):
                for ids, dense in _patch_batches(directory, patch, mesh, threshold, paths):
                    _verify(mesh, ids, dense)
    except Exception as exc:
        recovery_started = time.perf_counter()
        recovery_errors = []
        try:
            mesh.set_settings(settings)
        except Exception as recovery:
            recovery_errors.append(str(recovery))
        for ids in reversed(attempted):
            try:
                mesh.write(ids, _original_rows(source, ids, mesh.width))
            except Exception as recovery:
                recovery_errors.append(str(recovery))
        try:
            mesh.set_settings(settings, restore=True)
        except Exception as recovery:
            recovery_errors.append(str(recovery))
        for ids in attempted:
            try:
                _verify(mesh, ids, _original_rows(source, ids, mesh.width))
            except Exception as recovery:
                recovery_errors.append(str(recovery))
        timings["recovery"] = timings.get("recovery", 0.0) + time.perf_counter() - recovery_started
        if recovery_errors:
            raise RuntimeError(f"{exc}；恢复未能完成，请检查场景：{'；'.join(recovery_errors)}") from exc
        raise RuntimeError(f"{exc}；当前物体已恢复原权重和设置") from exc
    return patch["count"]


def _ranges(shape, ids):
    if not ids:
        return []
    result, start, end = [], ids[0], ids[0]
    for vertex in ids[1:]:
        if vertex == end + 1:
            end = vertex
        else:
            result.append(f"{shape}.vtx[{start}:{end}]" if end != start else f"{shape}.vtx[{start}]")
            start = end = vertex
    result.append(f"{shape}.vtx[{start}:{end}]" if end != start else f"{shape}.vtx[{start}]")
    return result


@contextmanager
def _cleanup_undo(cmds):
    cmds.undoInfo(openChunk=True, chunkName="QzCleanAndNormalizeSkinWeights")
    try:
        yield
    finally:
        cmds.undoInfo(closeChunk=True)


@register_action("skin_weights")
def skin_weights(op="snapshot", directory=None, token=None, patches=None, threshold=4):
    started, timings = time.perf_counter(), {}
    result = _skin_weights(op, directory, token, patches, threshold, timings)
    elapsed = time.perf_counter() - started
    timings["maya_other"] = max(0.0, elapsed - sum(timings.values()))
    result["action_seconds"] = elapsed
    result["timings_seconds"] = timings
    return result


def _skin_weights(op, directory, token, patches, threshold, timings):
    from maya import cmds
    # reload 或异常断连之后，旧任务不无限保留；数值文件由中台临时目录管理。
    for old in list(_JOBS):
        if time.monotonic() - _JOBS[old]["created"] > 1800:
            del _JOBS[old]
    if op in ("snapshot", "clean_snapshot"):
        path = Path(directory).resolve()
        if not path.is_dir() or not path.name.startswith("qz-skin-"):
            raise ValueError("无效的蒙皮任务临时目录")
        shapes, errors = _selected_meshes(cmds)
        entries, public = [], []
        clean = op == "clean_snapshot"
        with _cleanup_undo(cmds) if clean else nullcontext():
            for shape in shapes:
                try:
                    mesh = _timed(timings, "maya_read", _Mesh, shape)
                    if clean:
                        with _stage(timings, "maya_cleanup"):
                            cmds.skinPercent(mesh.skin, shape + ".vtx[*]", pruneWeights=0., normalize=False)
                            cmds.skinCluster(mesh.skin, edit=True, forceNormalizeWeights=True)
                    index = len(entries)
                    file = _timed(timings, "maya_file_write", (path / f"mesh-{index}.weights").open, "wb")
                    try:
                        for start in range(0, mesh.vertices, mesh.batch_size):
                            ids = list(range(start, min(mesh.vertices, start + mesh.batch_size)))
                            weights = _timed(timings, "maya_read", mesh.read, ids)
                            _write_snapshot(file, weights, timings)
                    finally:
                        _timed(timings, "maya_file_write", file.close)
                    # 固定操作开始时的 Maya 目标，不随当前选择变化重新解析。
                    entry = {"index": index, "mesh": shape, "handle": mesh}
                    entries.append(entry)
                    public.append({"index": index, "mesh": shape, "vertices": mesh.vertices,
                                   "influences": mesh.width})
                except Exception as exc:
                    errors.append({"mesh": shape, "error": str(exc)})
        if not entries:
            return {"count": 0, "meshes": [], "errors": errors,
                    "warning": "未选中可处理的蒙皮网格"}
        token = uuid.uuid4().hex
        _JOBS[token] = {"created": time.monotonic(), "directory": path, "meshes": entries}
        return {"token": token, "meshes": public, "errors": errors}
    if op == "release":
        _JOBS.pop(token, None)
        return {"count": 0}
    if op not in ("limit", "select_excess") or token not in _JOBS:
        raise ValueError("蒙皮任务不存在或已过期，请重新检测")
    if type(threshold) is not int or threshold < 1:
        raise ValueError("最大影响数必须为正整数")
    job = _JOBS[token]
    entries = {entry["index"]: entry for entry in job["meshes"]}
    indices = [patch["index"] for patch in (patches or [])]
    if len(indices) != len(entries) or set(indices) != set(entries):
        raise ValueError("补丁对象集合不完整、重复或未知，未开始修改")
    _JOBS.pop(token)  # 一次性任务，禁止重复应用旧补丁。
    seen, errors, selection, count = set(), [], [], 0
    for patch in patches or []:
        index = patch["index"]
        if index in seen or index not in entries:
            raise ValueError("重复或未知的蒙皮补丁")
        seen.add(index)
        entry = entries[index]
        try:
            mesh = entry["handle"]
            if op == "limit":
                count += _apply_patch(mesh, entry, job["directory"], patch, threshold, timings)
            else:
                with _stage(timings, "maya_match"):
                    file_path = job["directory"] / f"mesh-{index}.ids"
                    if type(patch["count"]) is not int or patch["count"] < 0 or file_path.stat().st_size != patch["count"] * 4:
                        raise ValueError("顶点选择文件长度错误")
                    with file_path.open("rb") as file:
                        ids = list(_read(file, patch["count"], "I"))
                    if any(v >= mesh.vertices for v in ids) or ids != sorted(set(ids)):
                        raise ValueError("顶点选择编号错误")
                    selection.extend(_ranges(mesh.shape, ids))
                    count += len(ids)
        except Exception as exc:
            errors.append({"mesh": entry["mesh"], "error": str(exc)})
    if selection:
        _timed(timings, "maya_select", cmds.select, selection, replace=True)
    return {"count": count, "errors": errors}
