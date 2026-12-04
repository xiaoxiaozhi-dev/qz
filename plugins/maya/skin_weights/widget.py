"""参考 SkinClusterIO 的检查/限制布局；数值任务后台运行。"""

from PySide6 import QtCore, QtWidgets
from ui.plugin_widget import BasePluginWidget
from ui.maya_blender_skin_transfer import run_blender_transfer, format_blender_transfer_messages
from ui.skin_weights import run_operation, format_log_messages
from ui.skin_transfer import run_transfer, format_transfer_messages
from ui.skin_weight_files import run_file_operation, format_file_messages


class _Signals(QtCore.QObject):
    finished = QtCore.Signal(object)


class _Task(QtCore.QRunnable):
    def __init__(self, client, operation, threshold, mode, max_client=None, transfer_mode="vertex_id",
                 blender_client=None, clipboard_mode="current"):
        super().__init__()
        self.client, self.operation = client, operation
        self.threshold, self.mode = threshold, mode
        self.max_client = max_client
        self.blender_client = blender_client
        self.transfer_mode = transfer_mode
        self.clipboard_mode = clipboard_mode
        self.signals = _Signals()

    def run(self):
        try:
            if self.operation == "send_max":
                result = run_transfer(self.client, self.max_client)
            elif self.operation == "send_blender":
                result = run_blender_transfer(self.client, self.blender_client)
            elif self.operation in ("export_file", "import_file"):
                result = run_file_operation(self.client, self.operation, self.transfer_mode)
            elif self.operation in ("copy_weights", "paste_weights"):
                result = self.client.call("skin_weight_clipboard", op=self.operation.split("_")[0],
                                          mode=self.clipboard_mode, timeout=120)
                data = result["data"] if result.get("ok") else result
                data["operation"] = self.operation
            else:
                result = run_operation(self.client, self.operation, self.threshold, self.mode,
                                       clean=self.operation == "check")
        except Exception as exc:
            result = {"ok": False, "error": str(exc), "operation": self.operation}
        self.signals.finished.emit(result)


class SkinWeightsWidget(QtWidgets.QWidget, BasePluginWidget):
    def __init__(self, client, log, parent=None):
        super().__init__(parent)
        self.client, self.log = client, log
        self.action_label = "蒙皮权重"
        self._task = None
        self._dcc_clients = {}
        self.mode_cbox = QtWidgets.QComboBox()
        self.mode_cbox.addItems(["按比例分配", "平均分配"])
        self.max_inf_sbox = QtWidgets.QSpinBox()
        self.max_inf_sbox.setRange(1, 100000)
        self.max_inf_sbox.setValue(4)
        self.max_inf_sbox.setButtonSymbols(QtWidgets.QAbstractSpinBox.NoButtons)
        self.inf_lab = QtWidgets.QLabel("未检测")
        self.check_btn = QtWidgets.QPushButton("清理并检测最大影响")
        self.select_btn = QtWidgets.QPushButton("选择超出顶点")
        self.fix_btn = QtWidgets.QPushButton("修改超出影响")
        self.copy_weights_btn = QtWidgets.QPushButton("复制选区权重")
        self.paste_weights_btn = QtWidgets.QPushButton("粘贴选区权重")
        self.clipboard_mode_cbox = QtWidgets.QComboBox()
        self.clipboard_mode_cbox.addItem("当前姿势", "current")
        self.clipboard_mode_cbox.addItem("蒙皮姿势", "bind")
        self.clipboard_mode_cbox.setCurrentIndex(self.clipboard_mode_cbox.findData("bind"))
        self.clipboard_mode_cbox.setCurrentIndex(self.clipboard_mode_cbox.findData("bind"))
        self.import_mode_cbox = QtWidgets.QComboBox()
        self.import_mode_cbox.addItem("按顶点编号", "vertex_id")
        self.import_mode_cbox.addItem("按最近表面点", "closest_point")
        self.export_btn = QtWidgets.QPushButton("导出权重")
        self.import_btn = QtWidgets.QPushButton("导入权重")
        self.send_btn = QtWidgets.QPushButton("发送权重到 Max")
        self.send_blender_btn = QtWidgets.QPushButton("发送权重到 Blender")
        self.check_btn.clicked.connect(lambda: self._start("check"))
        self.select_btn.clicked.connect(lambda: self._start("select_excess"))
        self.fix_btn.clicked.connect(lambda: self._start("limit"))
        self.copy_weights_btn.clicked.connect(lambda: self._start("copy_weights"))
        self.paste_weights_btn.clicked.connect(lambda: self._start("paste_weights"))
        self.export_btn.clicked.connect(lambda: self._start("export_file"))
        self.import_btn.clicked.connect(lambda: self._start("import_file"))
        self.send_btn.clicked.connect(lambda: self._start("send_max"))
        self.send_blender_btn.clicked.connect(lambda: self._start("send_blender"))

        group = QtWidgets.QGroupBox("")
        form = QtWidgets.QVBoxLayout(group)
        for label, control in (("分配方式", self.mode_cbox),
                               ("设置最大骨骼影响数", self.max_inf_sbox)):
            row = QtWidgets.QHBoxLayout()
            row.addWidget(QtWidgets.QLabel(label))
            row.addWidget(control)
            form.addLayout(row)
        line = QtWidgets.QFrame()
        line.setFrameShape(QtWidgets.QFrame.HLine)
        form.addWidget(line)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("当前最大骨骼影响数"))
        row.addWidget(self.inf_lab)
        form.addLayout(row)
        line = QtWidgets.QFrame()
        line.setFrameShape(QtWidgets.QFrame.HLine)
        form.addWidget(line)
        buttons = QtWidgets.QHBoxLayout()
        for button in (self.check_btn, self.select_btn, self.fix_btn):
            buttons.addWidget(button)
        form.addLayout(buttons)
        clipboard_group = QtWidgets.QGroupBox()
        clipboard_layout = QtWidgets.QVBoxLayout(clipboard_group)
        clipboard_options = QtWidgets.QHBoxLayout()
        clipboard_options.addWidget(QtWidgets.QLabel("匹配位置"))
        clipboard_options.addWidget(self.clipboard_mode_cbox)
        clipboard_layout.addLayout(clipboard_options)
        clipboard_buttons = QtWidgets.QHBoxLayout()
        clipboard_buttons.addWidget(self.copy_weights_btn)
        clipboard_buttons.addWidget(self.paste_weights_btn)
        clipboard_layout.addLayout(clipboard_buttons)
        file_group = QtWidgets.QGroupBox("")
        file_layout = QtWidgets.QVBoxLayout(file_group)
        import_mode = QtWidgets.QHBoxLayout()
        import_mode.addWidget(QtWidgets.QLabel("导入方式"))
        import_mode.addWidget(self.import_mode_cbox)
        file_layout.addLayout(import_mode)
        file_buttons = QtWidgets.QHBoxLayout()
        file_buttons.addWidget(self.export_btn)
        file_buttons.addWidget(self.import_btn)
        file_layout.addLayout(file_buttons)
        transfer_group = QtWidgets.QGroupBox("")
        transfer_layout = QtWidgets.QVBoxLayout(transfer_group)
        transfer_layout.addWidget(self.send_btn)
        transfer_layout.addWidget(self.send_blender_btn)
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.addWidget(group)
        layout.addWidget(clipboard_group)
        layout.addWidget(file_group)
        layout.addWidget(transfer_group)
        self._set_busy(False)

    def set_dcc_clients(self, clients):
        self._dcc_clients = clients

    def _start(self, operation):
        if self._task is not None:
            return
        max_client = self._dcc_clients.get("max")
        if operation == "send_max":
            if max_client is None or not getattr(max_client, "connected", False):
                self.log_result("skin_weights", dict(ok=False, operation="send_max",
                                error="Max 未连接，请先在中台连接 Max"))
                return
        elif operation not in ("send_blender", "export_file", "import_file",
                               "copy_weights", "paste_weights"):
            self.inf_lab.setText("处理中…")
        self._set_busy(True)
        task = _Task(self.client, operation, self.max_inf_sbox.value(),
                     self.mode_cbox.currentIndex(), max_client=max_client,
                     transfer_mode=self.import_mode_cbox.currentData(),
                     blender_client=self._dcc_clients.get("blender"),
                     clipboard_mode=self.clipboard_mode_cbox.currentData())
        self._task = task
        task.signals.finished.connect(self._finished, QtCore.Qt.QueuedConnection)
        QtCore.QThreadPool.globalInstance().start(task)

    def _set_busy(self, busy):
        for control in (self.check_btn, self.select_btn, self.fix_btn,
                        self.mode_cbox, self.max_inf_sbox, self.send_btn, self.send_blender_btn,
                        self.export_btn, self.import_btn, self.import_mode_cbox,
                        self.copy_weights_btn, self.paste_weights_btn, self.clipboard_mode_cbox):
            control.setEnabled(not busy)

    def format_log_result(self, action, response):
        data = response.get("data", {}) if response.get("ok") else response
        if data.get("operation") == "send_max":
            return format_transfer_messages(response)
        if data.get("operation") == "send_blender":
            return format_blender_transfer_messages(response)
        if data.get("operation") in ("export_file", "import_file"):
            return format_file_messages(response)
        if data.get("operation") in ("copy_weights", "paste_weights"):
            label = "复制选区权重" if data["operation"] == "copy_weights" else "粘贴选区权重"
            if not response.get("ok"):
                return [("error", f"{label}失败：{response.get('error', '未知错误')}")]
            return [("info", f"{label}完成，{data['vertices']} 个顶点，耗时 {data['elapsed_seconds']:.2f} 秒")]
        return format_log_messages(response)

    @QtCore.Slot(object)
    def _finished(self, result):
        self._task = None
        data = self.log_result("skin_weights", result)
        result_data = result.get("data", {}) if result.get("ok") else result
        operation = result_data.get("operation")
        self._set_busy(False)
        if operation in ("send_max", "send_blender", "export_file", "copy_weights"):
            return
        if operation == "paste_weights" and not data:
            return
        if not data or data.get("max_influences") is None:
            self.inf_lab.setText("需重新检测")
            return
        text = str(data["max_influences"])
        if data.get("invalid_vertices"):
            text += f'（异常 {data["invalid_vertices"]}）'
        self.inf_lab.setText(text)


def create_widget(client, log, parent=None):
    return SkinWeightsWidget(client, log, parent)
