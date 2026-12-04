"""Coordinate Blender and Max mesh mirrors through snapshot and patch files."""
from collections import Counter
from functools import lru_cache
from importlib.util import module_from_spec, spec_from_file_location
import json
from math import isfinite
from pathlib import Path
import shutil
import tempfile
from time import perf_counter

from PySide6 import QtCore, QtWidgets

from dcc_bridge import BridgeUnavailable, dcc_label
import paths
from ui.plugin_widget import BasePluginWidget


_HOSTS = {"blender", "max"}
_DIRECTIONS = {"positive_to_negative", "negative_to_positive"}
_MODES = {"nearest", "topology", "uv"}
_EXCHANGE_PREFIX = "qz-local-mirror-"


@lru_cache(maxsize=2)
def _solver_module(project, name):
    # Load only the pure modules, including from the external resources of a frozen app.
    path = Path(project) / "maya_actions" / (name + ".py")
    if not path.is_file():
        raise RuntimeError(f"缺少顶点镜像计算模块：{path}")
    spec = spec_from_file_location("_qz" + name, path)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _valid_id(value):
    return type(value) is int and value >= 0


def _finite(values):
    try:
        return all(type(value) in (int, float) and isfinite(value) for value in values)
    except OverflowError:
        return False


def _read_snapshot(path, mode, snapshot_version):
    with path.open(encoding="utf-8") as stream:
        snapshot = json.load(stream)
    version = snapshot.get("partition_version") if isinstance(snapshot, dict) else None
    if type(version) is not int or version != snapshot_version:
        raise ValueError("宿主镜像分侧协议版本不一致，请更新并重载宿主镜像动作")
    meshes = snapshot.get("meshes")
    if not isinstance(meshes, list) or not 1 <= len(meshes) <= 2:
        raise ValueError("镜像快照必须包含一张或两张已选多边形网格")
    points, faces, edges = {}, [], []
    for group, mesh in enumerate(meshes):
        if not isinstance(mesh, dict):
            raise ValueError("镜像快照含无效网格")
        point_rows, face_rows, edge_rows, uv_rows = (
            mesh.get(key) for key in ("points", "faces", "edges", "uv"))
        if not all(isinstance(rows, list) for rows in (point_rows, face_rows, edge_rows, uv_rows)) or not point_rows:
            raise ValueError("镜像快照缺少有效顶点、边、面或 UV 数据")
        vertices = set()
        for point in point_rows:
            if (not isinstance(point, list) or len(point) != 4 or not _valid_id(point[0])
                    or point[0] in vertices or not _finite(point[1:])):
                raise ValueError("镜像快照存在重复顶点、无效编号或非有限世界坐标")
            vertices.add(point[0])
            points[group, point[0]] = tuple(point[1:])
        for edge in edge_rows:
            if (not isinstance(edge, list) or len(edge) != 2
                    or any(not _valid_id(vertex) or vertex not in vertices for vertex in edge)
                    or edge[0] == edge[1]):
                raise ValueError("镜像快照包含无效边或选区外的边顶点")
            edges.append(((group, edge[0]), (group, edge[1])))
        if mode == "uv" and len(uv_rows) != len(face_rows):
            raise ValueError("镜像快照的 UV 数据与选区面不对应")
        uv_values = {}
        for index, face in enumerate(face_rows):
            if (not isinstance(face, list) or len(face) < 3
                    or any(not _valid_id(vertex) or vertex not in vertices for vertex in face)
                    or len(set(face)) != len(face)):
                raise ValueError("镜像快照包含退化面或选区外的面角")
            corners = None
            if mode == "uv":
                row = uv_rows[index]
                if not isinstance(row, list) or len(row) != len(face):
                    raise ValueError("镜像快照的 UV 面角与网格面不对应")
                corners = []
                for corner in row:
                    if (not isinstance(corner, list) or len(corner) != 3 or not _valid_id(corner[0])
                            or not _finite(corner[1:])):
                        raise ValueError("选区有缺失或无效 UV 的面角")
                    uv_id, u, v = corner
                    value = complex(u, v)
                    if uv_values.setdefault(uv_id, value) != value:
                        raise ValueError("同一 UV 编号有多个坐标，无法验证面角对应")
                    corners.append(((group, uv_id), value))
            faces.append((tuple((group, vertex) for vertex in face), corners))
    return points, faces, edges


def _region(matcher, points, plane, faces, mode):
    active = set(points)
    allowed = active | plane.keys()
    edges = Counter()
    kept = []
    uv = [] if mode == "uv" else None
    for ring, corners in faces:
        if not active.intersection(ring):
            continue
        for i, vertex in enumerate(ring):
            previous = ring[i - 1]
            if vertex in allowed and previous in allowed:
                edges[tuple(sorted((vertex, previous)))] += 1
        if allowed.issuperset(ring):
            kept.append(ring)
            if uv is not None:
                uv.append(corners)
    anchors = {vertex: plane[vertex] for edge in edges for vertex in edge if vertex in plane}
    return matcher.Region({**points, **anchors}, active, kept, edges, uv)


def _side_mapping(matcher, source, target, plane, faces, mode):
    a = _region(matcher, source, plane, faces, mode)
    b = _region(matcher, target, plane, faces, mode)
    mapping = {w: v for v, w in matcher.connected_match(a, b, mode).items() if w in target}
    if mapping.keys() != target.keys() or set(mapping.values()) != source.keys():
        raise ValueError("无法一一覆盖两侧顶点，未镜像")
    return mapping


def _require_side_faces(faces, region):
    incidents = Counter()
    for ring, _ in faces:
        left, right = not region.source.isdisjoint(ring), not region.target.isdisjoint(ring)
        if left and right:
            raise ValueError("选区仍有面横跨中线，无法匹配两侧完整面，请用最近点")
        incidents.update(tuple(sorted((ring[i - 1], v))) for i, v in enumerate(ring))
    if max(incidents.values(), default=0) > 2:
        raise ValueError("连续选区含非流形边，无法唯一验证两侧对应")


def _solve(directory, axis, direction, mode, center):
    project = paths.project_dir()
    planner = _solver_module(project, "_local_mirror_plan")
    points, faces, edges = _read_snapshot(directory / "snapshot.json", mode, planner.SNAPSHOT_VERSION)
    plan = planner.plan_selection(points, [ring for ring, _ in faces], edges, axis, direction, center)
    matcher = _solver_module(project, "_local_mirror_match")
    index = "XYZ".index(axis)
    desired = dict(plan.center_updates)
    stats = Counter(source_vertices=0, target_vertices=0, continuous_shells=0, center_vertices=len(plan.center_ids),
                    centered_vertices=len(plan.center_updates))
    if mode == "nearest":
        stats.update(reused=0, ties=0)
    max_distance = 0.
    for region in plan.regions:
        source = {v: planner.reflect(points[v], index) for v in region.source}
        target = {v: points[v] for v in region.target}
        stats.update(source_vertices=len(source), target_vertices=len(target))
        if region.continuous:
            stats["continuous_shells"] += 1
        if mode == "nearest":
            mapping, distances = matcher.nearest(source, target)
            max_distance = max(max_distance, distances.pop("max_distance_cm"))
            stats.update(distances)
        else:
            region_faces = [faces[i] for i in region.faces]
            if region.continuous:
                _require_side_faces(region_faces, region)
            plane = {v: points[v] for v in region.plane}
            mapping = _side_mapping(matcher, source, target, plane, region_faces, mode)
        if mapping.keys() != target.keys() or any(vertex not in source for vertex in mapping.values()):
            raise ValueError("无法覆盖全部目标顶点，未镜像")
        desired.update((v, source[w]) for v, w in mapping.items())

    if desired.keys() != plan.write_ids:
        raise ValueError("镜像计算未覆盖预检写入集合")
    if mode == "nearest":
        stats["max_distance_cm"] = max_distance
    with (directory / "patch.json").open("w", encoding="utf-8") as stream:
        json.dump({"points": [(*key, *desired[key]) for key in sorted(desired)]},
                  stream, allow_nan=False, separators=(",", ":"))
    return dict(axis=axis, **stats)


class _UncertainRequest(RuntimeError):
    """The DCC may still be using the exchange directory."""


def _diagnostic(error):
    lines = str(error or "没有返回诊断信息").strip().splitlines()
    detail = lines[-1] if lines else "没有返回诊断信息"
    return detail.removeprefix("ValueError: ").removeprefix("RuntimeError: ")


def _call(client, action, **params):
    try:
        response = client.call(action, **params)
    except BridgeUnavailable as exc:
        if exc.kind == "refused":
            raise
        raise _UncertainRequest(str(exc)) from exc
    except Exception as exc:
        # Losing the local wait does not cancel a request already sent to the host.
        raise _UncertainRequest(str(exc)) from exc
    if not isinstance(response, dict) or type(response.get("ok")) is not bool:
        raise _UncertainRequest("宿主没有返回可确认的操作结果")
    if not response["ok"]:
        error = str(response.get("error") or "宿主操作失败")
        if any(marker in error.lower() for marker in
               ("timeout", "timed out", "超时", "可能仍在执行", "不会自动取消", "可能部分更新")):
            raise _UncertainRequest(_diagnostic(error))
        raise RuntimeError(_diagnostic(error))
    if not isinstance(response.get("data"), dict):
        raise _UncertainRequest("宿主未返回镜像结果")
    return response["data"]


def run_mirror(client, dcc, *, axis="X", direction="positive_to_negative", mode="nearest", center=True):
    """Capture once, solve away from the DCC main thread, and request one apply."""
    started = perf_counter()
    label = dcc_label(dcc)
    directory, retain, operation = None, False, "检查连接"
    try:
        if dcc not in _HOSTS:
            raise ValueError("不支持的模型顶点镜像宿主")
        if not getattr(client, "connected", False):
            raise RuntimeError(f"{label} 未连接，请先在中台连接")
        if axis not in ("X", "Y", "Z") or direction not in _DIRECTIONS or mode not in _MODES:
            raise ValueError("无效的模型顶点镜像选项")
        if type(center) is not bool:
            raise ValueError("中线归零开关无效")
        root = Path(tempfile.gettempdir()).resolve()
        directory = Path(tempfile.mkdtemp(prefix=_EXCHANGE_PREFIX, dir=root))
        action = f"local_mirror_{dcc}"
        timeouts = dict(timeout=605, connect_timeout=2)
        if dcc == "max":
            timeouts["execution_timeout"] = 600
        operation = f"读取 {label} 选区"
        snapshot = _call(client, action, op="snapshot", directory=str(directory),
                         axis=axis, direction=direction, mode=mode, center=center, **timeouts)
        token = snapshot.get("token")
        if not isinstance(token, str) or not token:
            raise ValueError("宿主未返回选区快照标识")
        operation = "计算镜像顶点"
        report = _solve(directory, axis, direction, mode, center)
        if not getattr(client, "connected", False):
            raise RuntimeError(f"{label} 已断开，尚未写入顶点")
        operation = f"应用 {label} 顶点位置"
        result = _call(client, action, op="apply", directory=str(directory), token=token, **timeouts)
        changed = result.get("changed_vertices")
        if type(changed) is not int or not 0 <= changed <= report["target_vertices"] + report["centered_vertices"]:
            raise _UncertainRequest("宿主没有返回有效的已移动顶点数")
        response = dict(ok=True, data=dict(report, changed_vertices=changed))
    except _UncertainRequest as exc:
        retain = True
        detail = str(exc).rstrip("。")
        response = dict(ok=False, error=f"{operation}：{detail}。{label} 可能仍在执行，请核对场景后再操作。")
    except Exception as exc:
        response = dict(ok=False, error=f"{operation}：{exc}")
    finally:
        if directory is not None and not retain:
            try:
                if directory.resolve().parent != root or not directory.name.startswith(_EXCHANGE_PREFIX):
                    raise OSError("镜像临时路径已变化")
                shutil.rmtree(directory)
            except OSError:
                retain = True
    if retain and directory is not None:
        response["retained_path"] = str(directory)
    response["elapsed_seconds"] = perf_counter() - started
    return response


class _Signals(QtCore.QObject):
    finished = QtCore.Signal(object)


class _MirrorTask(QtCore.QRunnable):
    def __init__(self, client, dcc, params):
        super().__init__()
        self.client, self.dcc, self.params = client, dcc, params
        self.signals = _Signals()

    def run(self):
        self.signals.finished.emit(run_mirror(self.client, self.dcc, **self.params))


class LocalMirrorWidget(QtWidgets.QWidget, BasePluginWidget):
    action_label = "模型顶点镜像"

    def __init__(self, client, log, parent=None, *, dcc):
        super().__init__(parent)
        self.client, self.log, self.dcc = client, log, dcc
        self._task = None

        group = QtWidgets.QGroupBox()
        form = QtWidgets.QFormLayout()
        form.setRowWrapPolicy(QtWidgets.QFormLayout.RowWrapPolicy.WrapLongRows)
        self.axis = self._add_choices(form, "轴向", [(axis, axis) for axis in "XYZ"])
        self.direction = self._add_choices(form, "方向", [
            ("+到-", "positive_to_negative"),
            ("-到＋", "negative_to_positive"),
        ])
        self.mode = self._add_choices(form, "匹配", [
            ("最近点", "nearest"), ("拓扑", "topology"), ("UV", "uv"),
        ])
        self.center = QtWidgets.QCheckBox("中线归零")
        self.center.setChecked(True)
        form.addRow(" ", self.center)
        self.button = QtWidgets.QPushButton("镜像顶点")
        self.button.clicked.connect(self._start)

        content = QtWidgets.QVBoxLayout(group)
        content.setContentsMargins(8, 8, 8, 8)
        content.addLayout(form)
        content.addWidget(self.button)
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.addWidget(group)

    def _add_choices(self, form, label, options):
        buttons = QtWidgets.QButtonGroup(self)
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(12)
        for text, value in options:
            button = QtWidgets.QRadioButton(text)
            button.setProperty("mirrorValue", value)
            buttons.addButton(button)
            row.addWidget(button)
        buttons.buttons()[0].setChecked(True)
        row.addStretch(1)
        form.addRow(label, row)
        return buttons

    @QtCore.Slot()
    def _start(self):
        if self._task is not None:
            return
        self.button.setEnabled(False)
        params = dict(axis=self.axis.checkedButton().property("mirrorValue"),
                      direction=self.direction.checkedButton().property("mirrorValue"),
                      mode=self.mode.checkedButton().property("mirrorValue"),
                      center=self.center.isChecked())
        task = self._task = _MirrorTask(self.client, self.dcc, params)
        task.signals.finished.connect(self._finished, QtCore.Qt.QueuedConnection)
        QtCore.QThreadPool.globalInstance().start(task)

    @QtCore.Slot(object)
    def _finished(self, result):
        self._task = None
        self.button.setEnabled(True)
        self.log_result(f"local_mirror_{self.dcc}", result)

    def format_log_result(self, action, result):
        elapsed = f"。耗时 {result['elapsed_seconds']:.3f} 秒"
        retained = result.get("retained_path")
        if retained:
            yield "warn", f"镜像交换文件已保留：{retained}"
        if not result.get("ok"):
            yield "error", f"镜像失败：{result['error'].rstrip('。')}{elapsed}"
            return
        data = result["data"]
        message = (f"世界 {data['axis']}=0 镜像完成，源侧 {data['source_vertices']} 点，"
                   f"目标侧 {data['target_vertices']} 点，移动 {data['changed_vertices']} 点")
        if "reused" in data:
            message += (f"，复用源点的额外目标 {data['reused']} 点，等距查询 {data['ties']} 次，"
                        f"匹配最远距离 {data['max_distance_cm']:.6g} cm")
        message += (f"，连续片 {data['continuous_shells']}，识别中线 {data['center_vertices']} 点，"
                    f"中线归零 {data['centered_vertices']} 点")
        yield "info", message + elapsed


def create_widget(client, log, parent=None, *, dcc):
    return LocalMirrorWidget(client, log, parent, dcc=dcc)
