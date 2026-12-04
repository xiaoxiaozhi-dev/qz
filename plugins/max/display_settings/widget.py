"""Max scene and viewport display controls."""
from PySide6 import QtCore, QtWidgets

_OPTIONS = (
    ("selection_black", "黑色布线"),
    ("wire_object", "线框使用对象颜色"),
    ("shade_object", "明暗处理使用对象颜色"),
    ("hide_bones", "隐藏骨骼"),
    ("vertex_colors", "顶点颜色"),
    ("vertex_shaded", "明暗处理"),
    ("dx_mode", "DX 模式"),
)


class _Task(QtCore.QRunnable):
    class Signals(QtCore.QObject):
        finished = QtCore.Signal(object)

    def __init__(self, client, params):
        super().__init__()
        self.client, self.params = client, params
        self.signals = self.Signals()

    def run(self):
        try:
            result = self.client.call("display_settings_max", timeout=3, connect_timeout=1, **self.params)
        except Exception as exc:
            result = {"ok": False, "error": str(exc)}
        self.signals.finished.emit(result)


class DisplaySettingsWidget(QtWidgets.QWidget):
    def __init__(self, client, log, parent=None):
        super().__init__(parent)
        self.client, self.log = client, log
        self._task = None
        self._pending = None
        self.checks = {}
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        for key, label in _OPTIONS:
            box = QtWidgets.QCheckBox(label)
            box.clicked.connect(lambda checked, option=key: self._start(option, checked))
            self.checks[key] = box
            layout.addWidget(box)

    def _start(self, option, enabled):
        if self._task is not None:
            return
        self._pending = (option, enabled)
        for box in self.checks.values():
            box.setEnabled(False)
        task = self._task = _Task(self.client, dict(option=option, enabled=enabled))
        task.signals.finished.connect(self._finished, QtCore.Qt.QueuedConnection)
        QtCore.QThreadPool.globalInstance().start(task)

    @QtCore.Slot(object)
    def _finished(self, result):
        option, enabled = self._pending
        self._task = self._pending = None
        data = result.get("data") or {}
        if not result.get("ok") or data.get("error"):
            self.checks[option].setChecked(not enabled)
            self.log.error("[显示设置] " + (data.get("error") or result.get("error", "")))
        for box in self.checks.values():
            box.setEnabled(True)


def create_widget(client, log, parent=None):
    return DisplaySettingsWidget(client, log, parent)
