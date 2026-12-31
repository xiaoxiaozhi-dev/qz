"""Maya · 在选区中心或逐个元素创建正方形毛囊面片。"""
from PySide6 import QtCore, QtWidgets as W

from dcc_bridge import BridgeUnavailable
from ui.plugin_widget import BasePluginWidget


def _orientation_note(data):
    info = data.get("orientation")
    if not info:
        return ""
    aligned = info["aligned"]
    if data["count"] > 1:
        if aligned:
            return f"，其中 {aligned} 个沿模型布线"
        return "，使用世界向上轴"
    axis = info.get("alternate") or info["up_axis"]
    basis = f"世界 {axis} 轴投影"
    if info.get("alternate"):
        basis = "备用" + basis
    if aligned:
        angle = round(info["angle"], 2)
        if not angle:
            return f"，沿模型布线，与{basis}重合"
        return f"，沿模型布线，与{basis}相差 {angle:g}°"
    if info["topology"] and data["source_type"] == "component":
        return f"，无可用的投影边，使用{basis}"
    return f"，使用{basis}"


class _Signals(QtCore.QObject):
    finished = QtCore.Signal(object, object)


class _Task(QtCore.QRunnable):
    def __init__(self, client, action, timeout, **params):
        super().__init__()
        self.action, self.timeout = action, timeout
        self.client, self.params = client, params
        self.signals = _Signals()

    def run(self):
        try:
            result = self.client.call(self.action, timeout=self.timeout, connect_timeout=1, **self.params)
        except BridgeUnavailable as exc:
            message = str(exc)
            if self.action == "follicle_patch" and exc.kind == "timeout":
                message += "。Maya 可能仍在创建，请先检查场景，避免重复创建。"
            result = {"ok": False, "error": message}
        except Exception as exc:
            result = {"ok": False, "error": str(exc)}
        self.signals.finished.emit(self, result)


class _FolliclePatchWidget(W.QWidget, BasePluginWidget):
    action_label = "毛囊面片"

    def __init__(self, client, log, parent=None):
        super().__init__(parent)
        self.client, self.log = client, log
        self._task = None
        self._axis_task = None
        self._axis_initialized = False

        name_group = W.QGroupBox()
        name_form = W.QFormLayout(name_group)
        name_form.setContentsMargins(8, 8, 8, 8)
        name_form.setFieldGrowthPolicy(W.QFormLayout.AllNonFixedFieldsGrow)
        name_form.setHorizontalSpacing(6)
        self.name_edit = W.QLineEdit()
        self.name_edit.setPlaceholderText("留空使用 sec")
        self.name_edit.setToolTip("同名面片自动归组，多个组时可填完整组名，如 sec01_grp。次级按模型复用蒙皮。")
        name_form.addRow("名称", self.name_edit)

        group = W.QGroupBox()
        form = W.QFormLayout()
        form.setFieldGrowthPolicy(W.QFormLayout.AllNonFixedFieldsGrow)
        form.setHorizontalSpacing(6)
        form.setVerticalSpacing(8)
        self.mode = self._choices(form, "方式", [("整体创建", "all"), ("逐个创建", "each")])
        self.reverse = W.QCheckBox("反向")
        self.axis = self._choices(form, "朝向", [("法线", "normal"), ("X", "X"), ("Y", "Y"),
                                                ("Z", "Z")], self.reverse)
        self.up_axis = self._choices(form, "向上轴", [(a, a) for a in "XYZ"], default=1)
        # Clicking the already checked Y is still an explicit user choice.
        self.up_axis.buttonClicked.connect(self._keep_axis)
        self.topology = W.QCheckBox("沿模型布线")
        self.topology.setChecked(True)
        self.topology.setToolTip("勾选后面片 Y 轴沿布线，取消勾选则沿世界向上轴的投影。\n"
                                 "两者平行时方向相同。选边时沿所选边，物体和关节使用世界向上轴。")
        form.addRow("拓扑参考", self.topology)
        self.side = W.QLineEdit("1")
        form.addRow("大小", self.side)

        self.button = W.QPushButton("创建毛囊面片")
        self.button.clicked.connect(lambda: self._start("create"))
        content = W.QVBoxLayout(group)
        content.setContentsMargins(8, 8, 8, 8)
        content.addLayout(form)
        content.addWidget(self.button)
        name_form.labelForField(self.name_edit).setMinimumWidth(form.labelForField(self.topology).sizeHint().width())

        secondary = W.QGroupBox()
        secondary_layout = W.QVBoxLayout(secondary)
        secondary_layout.setContentsMargins(8, 8, 8, 8)
        self.secondary_button = W.QPushButton("创建 / 追加次级")
        secondary.setToolTip(
            "选择同一蒙皮模型的点、边或面，沿用上方设置。\n"
            "创建独立面片、圆形控制器和次级骨骼，自动复用该模型的后置蒙皮。\n"
            "新增骨骼初始权重为零，请在次级蒙皮层绘制权重。\n"
            "如需跟随角色整体缩放，用主控制器对次级总组做缩放约束。")
        self.secondary_button.clicked.connect(lambda: self._start("secondary"))
        secondary_layout.addWidget(self.secondary_button)
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.addWidget(name_group)
        layout.addWidget(group)
        layout.addWidget(secondary)

    def _update_buttons(self):
        for button in (self.button, self.secondary_button):
            button.setEnabled(self._task is None and self._axis_task is None)

    def _choices(self, form, title, options, extra=None, default=0):
        buttons = W.QButtonGroup(self)
        row = W.QHBoxLayout()
        row.setSpacing(3 if extra is not None else 12)
        for text, value in options:
            button = W.QRadioButton(text)
            button.setProperty("value", value)
            buttons.addButton(button)
            row.addWidget(button)
        buttons.buttons()[default].setChecked(True)
        if extra is not None:
            row.addWidget(extra)
        row.addStretch()
        form.addRow(title, row)
        return buttons

    @QtCore.Slot(str, str)
    def set_bridge_state(self, dcc, state):
        if dcc != "maya" or self._axis_initialized:
            return
        if state == "offline":
            self._axis_task = None
            self._update_buttons()
        elif state == "ready" and self._axis_task is None:
            task = self._axis_task = _Task(self.client, "follicle_patch_up_axis", 3)
            self._update_buttons()
            task.signals.finished.connect(self._axis_finished, QtCore.Qt.QueuedConnection)
            QtCore.QThreadPool.globalInstance().start(task)

    @QtCore.Slot()
    def _keep_axis(self):
        self._axis_initialized = True
        self._axis_task = None
        self._update_buttons()

    @QtCore.Slot(object, object)
    def _axis_finished(self, task, result):
        # A manual choice or disconnect invalidates an outstanding query.
        if task is not self._axis_task:
            return
        self._keep_axis()
        data = result.get("data") if isinstance(result, dict) and result.get("ok") else None
        axis = data.get("up_axis") if isinstance(data, dict) else None
        if axis in ("Y", "Z"):
            self.up_axis.buttons()["XYZ".index(axis)].setChecked(True)
        else:
            self.log.warn(f"[{self.action_label}] 未能读取 Maya 向上轴，暂用 Y，可手动切换。")

    def _start(self, operation):
        if self._task is not None or self._axis_task is not None:
            return
        try:
            size = float(self.side.text())
        except ValueError:
            size = 0
        if not 0.01 <= size <= 1000000:
            self.log.warn(f"[{self.action_label}] 请输入 0.01 到 1000000 之间的面片大小。")
            self.side.setFocus()
            self.side.selectAll()
            return
        params = dict(mode=self.mode.checkedButton().property("value"),
                      axis=self.axis.checkedButton().property("value"),
                      up_axis=self.up_axis.checkedButton().property("value"),
                      topology=self.topology.isChecked(),
                      reverse=self.reverse.isChecked(), size=size)
        name = self.name_edit.text().strip()
        if name:
            params["name"] = name
        if operation != "create":
            params["operation"] = operation
        task = self._task = _Task(self.client, "follicle_patch", 300, **params)
        self._update_buttons()
        task.signals.finished.connect(self._finished, QtCore.Qt.QueuedConnection)
        QtCore.QThreadPool.globalInstance().start(task)

    @QtCore.Slot(object, object)
    def _finished(self, task, result):
        if task is not self._task:
            return
        self._task = None
        self._update_buttons()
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
        verb = "追加" if data.get("appended") else "创建"
        if data.get("secondary_skin"):
            yield "info", (f"已{verb} {data['count']} 个次级并选中新控制器。"
                           f"请在 {data['secondary_skin']} 绘制权重，新增骨骼初始权重为 0。")
            return
        summary = f"处理 {data['source_count']} 个{kind}，{verb} {data['count']} 组毛囊面片"
        summary += _orientation_note(data)
        if data["count"] == 1:
            yield "info", f"{summary}，已选中 {data['follicle']}。"
        else:
            yield "info", f"{summary}，已选中 {data['group']} 下的全部新毛囊。"


def create_widget(client, log, parent=None):
    return _FolliclePatchWidget(client, log, parent)
