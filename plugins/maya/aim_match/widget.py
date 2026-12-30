"""Three reusable Maya reference points, stored for the life of this card."""
from functools import partial
import math

from PySide6 import QtCore, QtWidgets as W

from dcc_bridge import BridgeUnavailable
from ui.plugin_widget import BasePluginWidget, set_role


_POINTS = {"position": "位置", "target": "目标", "up": "向上点"}


def _format_coordinate(value):
    text = f"{value:.4f}".rstrip("0").rstrip(".")
    return "0" if text == "-0" else text


class _Signals(QtCore.QObject):
    finished = QtCore.Signal(object)


class _Task(QtCore.QRunnable):
    def __init__(self, client, slot, params):
        super().__init__()
        self.client, self.slot, self.params = client, slot, params
        self.signals = _Signals()

    def run(self):
        try:
            result = self.client.call("aim_match", timeout=60, connect_timeout=1, **self.params)
        except BridgeUnavailable as exc:
            message = str(exc)
            if exc.kind == "timeout" and self.slot is None:
                message += "。Maya 可能仍在执行，请先检查场景。"
            result = {"ok": False, "error": message}
        except Exception as exc:
            result = {"ok": False, "error": str(exc)}
        self.signals.finished.emit(result)


class AimMatchWidget(W.QWidget, BasePluginWidget):
    action_label = "朝向匹配"

    def __init__(self, client, log, parent=None):
        super().__init__(parent)
        self.client, self.log = client, log
        self._task = None
        self.points = {}
        self.enabled_slots = set()
        self.box = W.QGroupBox()
        self.form = W.QFormLayout(self.box)
        self.form.setContentsMargins(10, 10, 10, 10)
        self.form.setFieldGrowthPolicy(W.QFormLayout.AllNonFixedFieldsGrow)
        self.form.setLabelAlignment(QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter)
        self.form.setHorizontalSpacing(10)
        self.form.setVerticalSpacing(8)
        self.aim, self.aim_reverse = self._axes("朝向轴", 0)
        self.up, self.up_reverse = self._axes("向上轴", 1)
        self._last_aim, self._last_up = self.aim.checkedId(), self.up.checkedId()
        self.aim.idClicked.connect(partial(self._choose_axis, self.up))
        self.up.idClicked.connect(partial(self._choose_axis, self.aim))

        self.checks, self.pickers = {}, {}
        checks, buttons = W.QHBoxLayout(), W.QHBoxLayout()
        checks.setSpacing(7)
        buttons.setSpacing(7)
        for key, title in _POINTS.items():
            check = self.checks[key] = W.QCheckBox()
            check.setProperty("qzIndicatorOnly", True)
            check.setAccessibleName("启用" + title)
            check.clicked.connect(lambda checked, slot=key: self._toggle(slot, checked))
            checks.addWidget(check, 1, QtCore.Qt.AlignCenter)
            button = self.pickers[key] = W.QPushButton(title)
            button.clicked.connect(partial(self._capture, key))
            buttons.addWidget(button, 1)
        self.form.addRow("启用", checks)
        self.form.addRow("拾取", buttons)
        self.button = W.QPushButton("匹配朝向")
        self.button.clicked.connect(self._apply)
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)
        layout.addWidget(self.box)
        layout.addWidget(self.button)
        self._refresh()

    def _axes(self, title, initial):
        row = W.QHBoxLayout()
        group = W.QButtonGroup(self)
        for i, axis in enumerate("XYZ"):
            radio = W.QRadioButton(axis)
            group.addButton(radio, i)
            row.addWidget(radio, 1)
        group.button(initial).setChecked(True)
        reverse = W.QCheckBox("反向")
        row.addWidget(reverse)
        self.form.addRow(title, row)
        return group, reverse

    def _choose_axis(self, other, index):
        # When the two choices collide, swap their previous axes.
        if other.checkedId() == index:
            other.button(self._last_up if other == self.aim else self._last_aim).setChecked(True)
        self._last_aim, self._last_up = self.aim.checkedId(), self.up.checkedId()

    def _toggle(self, key, checked):
        if checked:
            self.enabled_slots.add(key)
        else:
            self.enabled_slots.discard(key)
        self._refresh()

    def _refresh(self):
        # Disabling target suspends up without forgetting the user's up choice.
        for key, check in self.checks.items():
            available = key in self.points and (key != "up" or "target" in self.enabled_slots)
            check.setEnabled(available)
            check.setChecked(available and key in self.enabled_slots)
        self.box.setEnabled(self._task is None)
        self.button.setEnabled(self._task is None and bool(self.enabled_slots & {"position", "target"}))

    def _capture(self, key):
        self._send(key, {"operation": "capture"})

    def _apply(self):
        params = {key: self.points[key] for key, check in self.checks.items() if check.isChecked()}
        for key, group, reverse in (("aim_axis", self.aim, self.aim_reverse),
                                    ("up_axis", self.up, self.up_reverse)):
            params[key] = ("-" if reverse.isChecked() else "") + group.checkedButton().text()
        self._send(None, dict(operation="apply", **params))

    def _send(self, key, params):
        if self._task is not None:
            return
        task = self._task = _Task(self.client, key, params)
        task.signals.finished.connect(self._finished, QtCore.Qt.QueuedConnection)
        self._refresh()
        QtCore.QThreadPool.globalInstance().start(task)

    @QtCore.Slot(object)
    def _finished(self, result):
        key = self._task.slot
        self._task = None
        self._refresh()
        self.log_result(key, result)

    def format_log_result(self, key, result):
        data = result.get("data") or {}
        if not result.get("ok"):
            error = str(result.get("error") or "").strip() or "Maya 未返回错误详情"
            yield "error", error.splitlines()[-1]
        elif data.get("warning"):
            yield "warn", data["warning"]
        elif key is not None:
            point = data.get("point")
            if not (isinstance(point, list) and len(point) == 3 and
                    all(type(x) in (int, float) and math.isfinite(x) for x in point)):
                yield "error", "未收到有效的世界坐标，保留原记录。"
                return
            self.points[key] = point
            set_role(self.pickers[key], "recorded")
            self._toggle(key, True)
            coords = ", ".join(_format_coordinate(v) for v in point)
            yield "info", f"已拾取{_POINTS[key]} ({coords})"
        else:
            yield "info", f"匹配完成，选中 {data['count']} 个物体，修改 {data['changed']} 个。"


def create_widget(client, log, parent=None):
    return AimMatchWidget(client, log, parent)
