"""Maya joint orientation and local axis adjustments."""
from functools import partial

from PySide6 import QtCore, QtWidgets as W

from dcc_bridge import BridgeUnavailable
from ui.plugin_widget import BasePluginWidget


class _Signals(QtCore.QObject):
    finished = QtCore.Signal(object)


class _Task(QtCore.QRunnable):
    def __init__(self, client, params):
        super().__init__()
        self.client, self.params = client, params
        self.signals = _Signals()

    def run(self):
        try:
            result = self.client.call("orient_joints", timeout=60, connect_timeout=1, **self.params)
        except BridgeUnavailable as exc:
            message = str(exc)
            if exc.kind == "timeout":
                message += "。Maya 可能仍在执行，请先检查场景。"
            result = {"ok": False, "error": message}
        except Exception as exc:
            result = {"ok": False, "error": str(exc)}
        self.signals.finished.emit(result)


class OrientJointsWidget(W.QWidget, BasePluginWidget):
    action_label = "关节轴向"

    def __init__(self, client, log, parent=None):
        super().__init__(parent)
        self.client, self.log = client, log
        self._task = None
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)
        visibility = W.QHBoxLayout()
        self.show_axes = W.QPushButton("显示轴向")
        self.hide_axes = W.QPushButton("隐藏轴向")
        for button, visible in ((self.show_axes, True), (self.hide_axes, False)):
            button.clicked.connect(partial(self._send, operation="display", visible=visible))
            visibility.addWidget(button)
        layout.addLayout(visibility)

        box = W.QGroupBox()
        self.form = W.QFormLayout(box)
        self.form.setContentsMargins(10, 10, 10, 10)
        self.form.setFieldGrowthPolicy(W.QFormLayout.AllNonFixedFieldsGrow)
        self.form.setLabelAlignment(QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter)
        self.form.setHorizontalSpacing(10)
        self.form.setVerticalSpacing(8)
        self.aim, self.aim_reverse = self._axes("朝向轴", 0)
        self.up, self.up_reverse = self._axes("向上轴", 1)
        self.world, self.world_reverse = self._axes("世界轴", 2)
        self._last_aim, self._last_up = self.aim.checkedId(), self.up.checkedId()
        self.aim.idClicked.connect(partial(self._choose_axis, self.up))
        self.up.idClicked.connect(partial(self._choose_axis, self.aim))
        self.auto_up = W.QCheckBox("自动计算向上方向")
        self.form.addRow(" ", self.auto_up)
        self.end, row = self._radios(("父级", "保持", "世界"), 0)
        self.form.addRow("末端", row)
        layout.addWidget(box)
        self.button = W.QPushButton("定向关节")
        self.button.clicked.connect(self._orient)
        layout.addWidget(self.button)

        adjustment = W.QGroupBox()
        grid = W.QGridLayout(adjustment)
        grid.setContentsMargins(10, 10, 10, 10)
        grid.setSpacing(7)
        angle_row = W.QFormLayout()
        angle_row.setFieldGrowthPolicy(W.QFormLayout.AllNonFixedFieldsGrow)
        self.angle = W.QDoubleSpinBox()
        self.angle.setDecimals(1)
        self.angle.setRange(0.1, 360.0)
        self.angle.setSingleStep(0.1)
        self.angle.setValue(90.0)
        angle_row.addRow("角度", self.angle)
        grid.addLayout(angle_row, 0, 0, 1, 3)
        self.tweaks = {}
        for i, sign in enumerate((-1, 1), 1):
            for j, axis in enumerate("XYZ"):
                button = W.QPushButton(axis + ("−" if sign < 0 else "+"))
                button.setProperty("qzDensity", "compact")
                button.clicked.connect(partial(self._tweak, axis, sign))
                self.tweaks[axis, sign] = button
                grid.addWidget(button, i, j)
        layout.addWidget(adjustment)

    def _radios(self, labels, initial):
        group = W.QButtonGroup(self)
        row = W.QHBoxLayout()
        row.setSpacing(7)
        for i, label in enumerate(labels):
            radio = W.QRadioButton(label)
            group.addButton(radio, i)
            row.addWidget(radio, 1)
        group.button(initial).setChecked(True)
        return group, row

    def _axes(self, title, initial):
        group, row = self._radios("XYZ", initial)
        reverse = W.QCheckBox("反向")
        row.addWidget(reverse)
        self.form.addRow(title, row)
        return group, reverse

    def _choose_axis(self, other, index):
        if other.checkedId() == index:
            other.button(self._last_up if other == self.aim else self._last_aim).setChecked(True)
        self._last_aim, self._last_up = self.aim.checkedId(), self.up.checkedId()

    def _orient(self):
        def signed(group, reverse):
            return ("-" if reverse.isChecked() else "") + group.checkedButton().text()

        self._send(operation="orient", aim_axis=signed(self.aim, self.aim_reverse),
                   up_axis=signed(self.up, self.up_reverse), world_axis=signed(self.world, self.world_reverse),
                   auto_up=self.auto_up.isChecked(), end=("parent", "keep", "world")[self.end.checkedId()])

    def _tweak(self, axis, sign):
        self._send(operation="tweak", axis=axis, degrees=sign * self.angle.value())

    def _send(self, **params):
        if self._task is not None:
            return
        task = self._task = _Task(self.client, params)
        task.signals.finished.connect(self._finished, QtCore.Qt.QueuedConnection)
        self.setEnabled(False)
        QtCore.QThreadPool.globalInstance().start(task)

    @QtCore.Slot(object)
    def _finished(self, result):
        operation = self._task.params["operation"]
        self._task = None
        self.setEnabled(True)
        self.log_result(operation, result)

    def format_log_result(self, operation, result):
        data = result.get("data") or {}
        if not result.get("ok"):
            error = str(result.get("error") or "").strip() or "Maya 未返回错误详情"
            yield "error", error.splitlines()[-1]
        elif data.get("warning"):
            yield "warn", data["warning"]
        elif operation == "display":
            label = "显示" if data["visible"] else "隐藏"
            yield "info", f"已{label} {data['count']} 个所选关节的轴向。"
        else:
            label = "定向完成" if operation == "orient" else f"沿局部 {data['axis']} 轴微调 {data['degrees']:g}°"
            message = f"{label}，选中 {data['count']} 个关节，修改 {data['changed']} 个。"
            if data["compensated"]:
                message += f"已补偿 {data['compensated']} 个未选子节点，保持世界位置和朝向。"
            if data.get("roots_kept"):
                message += f"{data['roots_kept']} 个末端没有父级，已保持原朝向。"
            yield "info", message


def create_widget(client, log, parent=None):
    return OrientJointsWidget(client, log, parent)
