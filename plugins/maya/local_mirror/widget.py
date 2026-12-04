"""Controls for mirroring selected mesh regions in Maya."""
from time import perf_counter

from PySide6 import QtCore, QtWidgets

from dcc_bridge import BridgeUnavailable
from ui.plugin_widget import BasePluginWidget


class _Signals(QtCore.QObject):
    finished = QtCore.Signal(object)


class _MirrorTask(QtCore.QRunnable):
    def __init__(self, client, params):
        super().__init__()
        self.client, self.params = client, params
        self.signals = _Signals()

    def run(self):
        started = perf_counter()
        try:
            result = self.client.call("local_mirror", timeout=300, connect_timeout=2, **self.params)
        except BridgeUnavailable as exc:
            message = str(exc)
            if exc.kind == "timeout":
                message += "。Maya 可能仍在执行，请核对场景后再操作。"
            result = {"ok": False, "error": message}
        except Exception as exc:
            result = {"ok": False, "error": str(exc)}
        self.signals.finished.emit(dict(result, elapsed_seconds=perf_counter() - started))


class LocalMirrorWidget(QtWidgets.QWidget, BasePluginWidget):
    action_label = "模型顶点镜像"

    def __init__(self, client, log, parent=None):
        super().__init__(parent)
        self.client, self.log = client, log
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
            ("最近点", "nearest"),
            ("拓扑", "topology"),
            ("UV", "uv"),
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
        self._task = _MirrorTask(self.client, params)
        self._task.signals.finished.connect(self._finished, QtCore.Qt.QueuedConnection)
        QtCore.QThreadPool.globalInstance().start(self._task)

    @QtCore.Slot(object)
    def _finished(self, result):
        self._task = None
        self.button.setEnabled(True)
        self.log_result("local_mirror", result)

    def format_log_result(self, action, result):
        elapsed = f"。耗时 {result['elapsed_seconds']:.3f} 秒"
        if not result.get("ok"):
            # Maya dispatch includes a traceback. Surface its final diagnostic.
            lines = str(result.get("error") or "未收到 Maya 响应").strip().splitlines()
            detail = lines[-1] if lines else "未收到 Maya 响应"
            for exception in ("ValueError: ", "RuntimeError: "):
                detail = detail.removeprefix(exception)
            yield "error", f"镜像失败：{detail.rstrip('。')}{elapsed}"
            return
        data = result["data"]
        message = (f"世界 {data['axis']}=0 镜像完成，源侧 {data['source_vertices']} 点，"
                   f"目标侧 {data['target_vertices']} 点，移动 {data['changed_vertices']} 点")
        if "reused" in data:
            message += (f"，复用源点的额外目标 {data['reused']} 点，等距查询 {data['ties']} 次，"
                        f"匹配最远距离 {data['max_distance_cm']:.6g} cm")
        if data.get("continuous_shells"):
            message += (f"，连续片 {data['continuous_shells']}，识别中线 {data['center_vertices']} 点，"
                        f"中线归零 {data['centered_vertices']} 点")
        yield "info", message + elapsed


def create_widget(client, log, parent=None):
    return LocalMirrorWidget(client, log, parent)
