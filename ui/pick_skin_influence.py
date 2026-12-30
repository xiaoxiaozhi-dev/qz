"""Configure the host-local skin influence shortcut."""

import re

from PySide6 import QtCore, QtGui, QtWidgets

from ui.plugin_widget import set_role


_STATUS = "pick_skin_influence_status"
_CONFIGURE = "pick_skin_influence_configure"
_DEFAULT_KEY = "S"
_ONLINE = ("ready", "busy")
_KEY = re.compile(r"(?:Ctrl\+)?(?:Alt\+)?(?:Shift\+)?(?:[A-Z0-9]|F(?:[1-9]|1[0-2]))")


class _Signals(QtCore.QObject):
    finished = QtCore.Signal(object)


class _Request(QtCore.QRunnable):
    def __init__(self, client, action, parameters, generation, previous_error):
        super().__init__()
        self.client = client
        self.action = action
        self.parameters = parameters
        self.generation = generation
        self.previous_error = previous_error
        self.signals = _Signals()

    def run(self):
        try:
            result = self.client.call(self.action, connect_timeout=1, timeout=10,
                                      **self.parameters)
        except Exception as error:
            result = {"ok": False, "error": str(error)}
        self.signals.finished.emit(result)


class PickSkinInfluenceWidget(QtWidgets.QWidget):
    def __init__(self, client, log, parent=None, *, dcc):
        super().__init__(parent)
        self.client = client
        self.log = log
        self.dcc = dcc
        self._connection = "offline"
        self._generation = 0
        self._binding = None
        self._request = None
        self._pending_error = ""

        group = QtWidgets.QGroupBox()
        form = QtWidgets.QFormLayout(group)
        form.setContentsMargins(8, 8, 8, 8)
        form.setRowWrapPolicy(QtWidgets.QFormLayout.RowWrapPolicy.WrapLongRows)
        self.toggle = QtWidgets.QCheckBox("启用快捷键")
        self.toggle.clicked.connect(self._toggle)
        self.key_edit = QtWidgets.QKeySequenceEdit(QtGui.QKeySequence(_DEFAULT_KEY))
        self.key_edit.setMaximumSequenceLength(1)
        self.key_edit.editingFinished.connect(self._edit_key)
        self.keyset = QtWidgets.QLabel()
        self.keyset.setWordWrap(True)
        self.keyset.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self.status = QtWidgets.QLabel()
        self.status.setWordWrap(True)
        self.status.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        form.addRow(" ", self.toggle)
        form.addRow("键位", self.key_edit)
        form.addRow("键位配置" if dcc == "blender" else "快捷键集", self.keyset)
        form.addRow(self.status)

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.addWidget(group)
        self._show_binding()
        self._show_status("未连接，快捷键状态未知", "warning")

    @QtCore.Slot(str, str)
    def set_bridge_state(self, dcc, state):
        if dcc != self.dcc or state == self._connection:
            return
        self._connection = state
        if state not in _ONLINE:
            self._generation += 1
            self._binding = None
            self._pending_error = ""
            message = ("未连接，快捷键状态未知" if state == "offline"
                       else "桥接暂不可用，快捷键状态未知")
            self._show_status(message, "warning")
        elif state == "ready" and self._binding is None and self._request is None:
            self._refresh()
        self._show_binding()

    def _show_binding(self):
        binding = self._binding
        ready = self._connection == "ready" and binding is not None and self._request is None
        self.toggle.setEnabled(ready)
        self.key_edit.setEnabled(ready)
        self.toggle.setTristate(binding is None)
        if binding is None:
            self.toggle.setCheckState(QtCore.Qt.CheckState.PartiallyChecked)
            self.keyset.setText("—")
            self.keyset.setToolTip("")
        else:
            self.toggle.setChecked(binding.get("configured", binding["enabled"]))
            keyset = binding["keyset"]
            label = binding.get("keyset_label")
            self.keyset.setText((label if isinstance(label, str) and label else keyset) or "宿主未提供")
            self.keyset.setToolTip(keyset)

    def _show_status(self, message, role=""):
        self.status.setText(message)
        self.status.setVisible(bool(message))
        set_role(self.status, role)

    def _set_key(self, key):
        with QtCore.QSignalBlocker(self.key_edit):
            self.key_edit.setKeySequence(QtGui.QKeySequence(key))

    def _start(self, action, *, previous_error="", **parameters):
        if self._connection != "ready" or self._request is not None:
            return
        task = self._request = _Request(
            self.client, action, parameters, self._generation, previous_error)
        task.signals.finished.connect(self._finished, QtCore.Qt.ConnectionType.QueuedConnection)
        if not previous_error:
            self._show_status("正在读取快捷键…" if action == _STATUS else "正在更新快捷键…")
        self._show_binding()
        QtCore.QThreadPool.globalInstance().start(task)

    def _configure(self, enabled, key):
        self._start(_CONFIGURE, enabled=enabled, key=key, expected_keyset=self._binding["keyset"])

    def _refresh(self):
        if self._connection == "ready":
            previous_error, self._pending_error = self._pending_error, ""
            self._start(_STATUS, previous_error=previous_error)

    def _chosen_key(self):
        return self.key_edit.keySequence().toString(QtGui.QKeySequence.SequenceFormat.PortableText)

    @QtCore.Slot(bool)
    def _toggle(self, enabled):
        if self._binding is not None:
            key = self._chosen_key() if enabled else self._binding["key"]
            if _KEY.fullmatch(key):
                self._configure(enabled, key)
            else:
                self._invalid_key()
        self._show_binding()

    def _invalid_key(self):
        self._set_key(self._binding["key"])
        self._show_status("请选择字母、数字或 F1–F12，可组合 Ctrl、Alt、Shift", "warning")

    @QtCore.Slot()
    def _edit_key(self):
        if self._binding is None or self._request is not None or self._connection != "ready":
            return
        key = self._chosen_key()
        if not _KEY.fullmatch(key):
            self._invalid_key()
        elif self._binding.get("configured", self._binding["enabled"]) and key != self._binding["key"]:
            self._configure(True, key)

    @QtCore.Slot(object)
    def _finished(self, result):
        task = self._request
        self._request = None
        if task.generation != self._generation:
            self._refresh()
            return
        if not isinstance(result, dict):
            result = {}
        data = result.get("data") if result.get("ok") else None
        if (isinstance(data, dict) and type(data.get("enabled")) is bool
                and isinstance(data.get("keyset"), str) and isinstance(data.get("key"), str)
                and type(data.get("configured", data["enabled"])) is bool
                and _KEY.fullmatch(data["key"])):
            self._binding = data
            self._set_key(data["key"])
            inactive = data.get("configured", False) and not data["enabled"]
            if task.previous_error:
                self._show_status(task.previous_error, "error")
            elif inactive:
                conflict = data.get("conflict")
                message = (conflict if isinstance(conflict, str) and conflict
                           else "快捷键已配置，当前未生效")
                self._show_status(message, "warning")
            else:
                self._show_status("")
            if task.action == _CONFIGURE and not inactive:
                message = f"快捷键 {data['key']} 已启用" if data["enabled"] else "快捷键已关闭"
                self.log.info(f"[拾取蒙皮影响] {message}")
        else:
            self._binding = None
            error = str(result.get("error") or "宿主未返回有效的快捷键状态")
            if "unknown action" in error.lower():
                error = "请重载宿主动作库，再重新打开卡片"
            self._show_status(error, "error")
            if task.action == _CONFIGURE:
                self.log.error(f"[拾取蒙皮影响] {error}")
                self._pending_error = error
                self._refresh()
        self._show_binding()


def create_widget(client, log, parent=None, *, dcc):
    return PickSkinInfluenceWidget(client, log, parent, dcc=dcc)
