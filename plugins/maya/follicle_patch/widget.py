"""Maya · 在选区中心或逐个元素创建正方形毛囊面片。"""
from PySide6 import QtCore, QtWidgets as W

from dcc_bridge import BridgeUnavailable
from ui.plugin_widget import BasePluginWidget


class _Signals(QtCore.QObject):
    finished = QtCore.Signal(object)


class _CreateTask(QtCore.QRunnable):
    def __init__(self, client, params):
        super().__init__()
        self.client, self.params = client, params
        self.signals = _Signals()

    def run(self):
        try:
            result = self.client.call("follicle_patch", timeout=300, connect_timeout=1, **self.params)
        except BridgeUnavailable as exc:
            message = str(exc)
            if exc.kind == "timeout":
                message += "。Maya 可能仍在创建，请先检查场景，避免重复创建。"
            result = {"ok": False, "error": message}
        except Exception as exc:
            result = {"ok": False, "error": str(exc)}
        self.signals.finished.emit(result)


class _FolliclePatchWidget(W.QWidget, BasePluginWidget):
    action_label = "毛囊面片"

    def __init__(self, client, log, parent=None):
        super().__init__(parent)
        self.client, self.log = client, log
        self._task = None

        group = W.QGroupBox()
        form = W.QFormLayout()
        form.setFieldGrowthPolicy(W.QFormLayout.AllNonFixedFieldsGrow)
        form.setHorizontalSpacing(10)
        form.setVerticalSpacing(8)
        self.mode = self._choices(form, "方式", [("整体创建", "all"), ("逐个创建", "each")])
        self.reverse = W.QCheckBox("反向")
        self.axis = self._choices(form, "朝向", [("法线", "normal"), ("X", "X"), ("Y", "Y"),
                                                ("Z", "Z")], self.reverse)
        self.side = W.QDoubleSpinBox()
        self.side.setDecimals(2)
        self.side.setRange(0.01, 1000000)
        self.side.setSingleStep(0.1)
        self.side.setValue(1.0)
        form.addRow("大小", self.side)

        self.button = W.QPushButton("创建毛囊面片")
        self.button.clicked.connect(self._start)
        content = W.QVBoxLayout(group)
        content.setContentsMargins(8, 8, 8, 8)
        content.addLayout(form)
        content.addWidget(self.button)
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.addWidget(group)

    def _choices(self, form, title, options, extra=None):
        buttons = W.QButtonGroup(self)
        row = W.QHBoxLayout()
        row.setSpacing(7 if extra is not None else 12)
        for text, value in options:
            button = W.QRadioButton(text)
            button.setProperty("value", value)
            buttons.addButton(button)
            row.addWidget(button)
        buttons.buttons()[0].setChecked(True)
        if extra is not None:
            row.addWidget(extra)
        row.addStretch()
        form.addRow(title, row)
        return buttons

    def _start(self):
        if self._task is not None:
            return
        params = dict(mode=self.mode.checkedButton().property("value"),
                      axis=self.axis.checkedButton().property("value"),
                      reverse=self.reverse.isChecked(), size=self.side.value())
        self.button.setEnabled(False)
        task = self._task = _CreateTask(self.client, params)
        task.signals.finished.connect(self._finished, QtCore.Qt.QueuedConnection)
        QtCore.QThreadPool.globalInstance().start(task)

    @QtCore.Slot(object)
    def _finished(self, result):
        self._task = None
        self.button.setEnabled(True)
        self.log_result("follicle_patch", result)

    def format_log_result(self, action, result):
        if not result.get("ok"):
            error = str(result.get("error") or "").strip() or "Maya 未返回错误详情"
            yield "error", f"创建失败，{error.splitlines()[-1]}"
            return
        data = result["data"]
        if data.get("warning"):
            yield "warn", data["warning"]
            return
        if data["mixed"]:
            yield "warn", "同时选中了节点和组件，仅使用关节和变换节点。"
        kind = "节点" if data["source_type"] == "node" else "组件"
        summary = f"处理 {data['source_count']} 个{kind}，创建 {data['count']} 组毛囊面片"
        if data["count"] == 1:
            yield "info", f"{summary}，已选中 {data['follicle']}。"
        else:
            yield "info", f"{summary}，已选中 {data['group']} 下的全部新毛囊。"


def create_widget(client, log, parent=None):
    return _FolliclePatchWidget(client, log, parent)
