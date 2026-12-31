"""绑定场景检查。检测、定位和确认修复通过同一个 Maya 动作执行。"""
from PySide6 import QtCore, QtGui, QtWidgets as W
from PySide6.QtCore import Qt

from plugins.maya.rig_checklist import settings
from ui.plugin_widget import BasePluginWidget, set_role


class _Signals(QtCore.QObject):
    finished = QtCore.Signal(object, object)


class _Task(QtCore.QRunnable):
    def __init__(self, client, operation, keys, **params):
        super().__init__()
        self.client, self.operation, self.keys = client, operation, keys
        self.params = params
        self.signals = _Signals()

    def run(self):
        try:
            response = self.client.call("rig_checklist", operation=self.operation, keys=self.keys,
                                        timeout=300, connect_timeout=1, **self.params)
        except Exception as exc:
            message = str(exc)
            if self.operation == "fix":
                message += "。修复可能已开始，请先核对 Maya 场景。"
            response = {"ok": False, "error": message}
        self.signals.finished.emit(self, response)


def _button(layout, text, callback):
    button = W.QPushButton(text)
    button.setProperty("qzDensity", "compact")
    button.clicked.connect(callback)
    layout.addWidget(button)
    return button


def _summary(results):
    statuses = [r["status"] for r in results.values()]
    counts = "   ".join(f"{s} {statuses.count(s)}" for s in ("通过", "异常", "失败", "跳过") if s in statuses)
    return f"{counts}   ·   {sum(r['seconds'] for r in results.values()):.2f} 秒"


class _Checklist(W.QWidget, BasePluginWidget):
    action_label = "绑定场景检查"

    def __init__(self, client, log, parent=None):
        super().__init__(parent)
        self.client, self.log = client, log
        self._task = None
        self._online = True
        self.options = settings.load(log)
        self.titles = self.options.titles()
        self.results = {}
        self.rows = {}
        self.pages = W.QStackedLayout(self)
        self._build_checks()
        self._build_preview()
        self.tree.setCurrentItem(self.rows["duplicate"])
        self._details()

    def _page(self):
        page = W.QWidget()
        self.pages.addWidget(page)
        layout = W.QVBoxLayout(page)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(7)
        return layout

    def _build_checks(self):
        layout = self._page()
        toolbar = W.QHBoxLayout()
        layout.addLayout(toolbar)
        self.all_btn = _button(toolbar, "全选", lambda: self._toggle(Qt.Checked))
        self.none_btn = _button(toolbar, "全不选", lambda: self._toggle(Qt.Unchecked))
        toolbar.addStretch()
        self.recheck_btn = _button(toolbar, "复检异常和失败项", lambda: self._check(self._problems()))
        self.settings_btn = _button(toolbar, "设置", self._settings)

        self.tree = W.QTreeWidget()
        self.tree.setHeaderLabels(["检查项目", "状态", "异常数", "耗时 (秒)"])
        self.tree.setRootIsDecorated(False)
        self.tree.setAlternatingRowColors(True)
        self.tree.setUniformRowHeights(True)
        header = self.tree.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, W.QHeaderView.Stretch)
        fm = self.fontMetrics()
        width = max(fm.horizontalAdvance(s) for s in self.titles.values()) + 40
        for column, sample in enumerate(("待检查", "异常数", "耗时 (秒)"), 1):
            size = fm.horizontalAdvance(sample) + 17
            self.tree.setColumnWidth(column, size)
            width += size
        row_height = fm.height() + 5
        self.tree.setMinimumSize(width, header.sizeHint().height() + row_height * len(self.titles) + 4)
        for key, title in self.titles.items():
            row = W.QTreeWidgetItem(self.tree, [title, "待检查", "—", "—"])
            row.setSizeHint(0, QtCore.QSize(0, row_height))
            row.setData(0, Qt.UserRole, key)
            row.setCheckState(0, Qt.Unchecked)
            for column in (1, 2, 3):
                row.setTextAlignment(column, Qt.AlignCenter)
            self.rows[key] = row
        self.tree.currentItemChanged.connect(self._details)
        self.tree.itemChanged.connect(self._refresh)
        self.tree.itemDoubleClicked.connect(self._single)
        layout.addWidget(self.tree)
        actions = W.QHBoxLayout()
        layout.addLayout(actions)
        self.single_btn = _button(actions, "检测当前项", self._single)
        self.check_btn = _button(actions, "检测勾选项", lambda: self._check(self._checked(), reset=True))
        self.summary = W.QLabel("勾选项目后检测，或双击一行单独检测。")
        set_role(self.summary, "muted")
        layout.addWidget(self.summary)
        self.details = W.QListWidget()
        self.details.setSelectionMode(W.QAbstractItemView.ExtendedSelection)
        self.details.setUniformItemSizes(True)
        self.details.setFixedHeight(row_height * 4 + 6)
        self.details.itemDoubleClicked.connect(self._locate)
        self.details.itemSelectionChanged.connect(self._refresh)
        layout.addWidget(self.details)
        tools = W.QHBoxLayout()
        layout.addLayout(tools)
        self.locate_btn = _button(tools, "定位对象", self._locate)
        self.fix_btn = _button(tools, "预览修复…", self._preview)

    def _build_preview(self):
        # Keep confirmation inside the card, including when the canvas is zoomed.
        layout = self._page()
        self.preview_title = W.QLabel()
        layout.addWidget(self.preview_title)
        self.warning = W.QLabel()
        self.warning.setWordWrap(True)
        set_role(self.warning, "warning")
        layout.addWidget(self.warning)
        toolbar = W.QHBoxLayout()
        layout.addLayout(toolbar)
        _button(toolbar, "全选", lambda: self._toggle_preview(Qt.Checked))
        _button(toolbar, "全不选", lambda: self._toggle_preview(Qt.Unchecked))
        toolbar.addStretch()
        toolbar.addWidget(W.QLabel("只处理勾选的对象"))
        self.candidates = W.QListWidget()
        self.candidates.setWordWrap(True)
        self.candidates.setTextElideMode(Qt.ElideNone)
        self.candidates.itemChanged.connect(self._update_count)
        layout.addWidget(self.candidates)
        actions = W.QHBoxLayout()
        layout.addLayout(actions)
        self.cancel_btn = _button(actions, "取消", self._cancel)
        self.apply_btn = _button(actions, "确认修复", self._apply)

    def _settings(self):
        # Use the actual window as owner so the dialog is not scaled by the canvas.
        proxy = self.window().graphicsProxyWidget()
        views = proxy.scene().views() if proxy and proxy.scene() else []
        view = next((v for v in views if v.isVisible()), None)
        parent = view.window() if view else self.window()
        dialog = settings.SettingsDialog(self.options, parent)
        try:
            if view:
                viewport = view.viewport()
                center = viewport.mapToGlobal(viewport.rect().center())
                dialog.adjustSize()
                dialog.move(center - dialog.rect().center())
            if dialog.exec() != W.QDialog.Accepted or dialog.options == self.options:
                return
            self.options = dialog.options
        finally:
            dialog.deleteLater()
        self.titles = self.options.titles()
        self.results.clear()
        self._show_results()
        self.summary.setText("设置已保存，请重新检测。" if self._online else "设置已保存，请先连接 Maya。")

    @QtCore.Slot(str, str)
    def set_bridge_state(self, dcc, state):
        if dcc != "maya" or state not in ("offline", "ready"):
            return
        self._online = state == "ready"
        if not self._online:
            self._task = None
            self.setEnabled(True)
            self._cancel()
            self.results.clear()
            self._show_results()
            self.summary.setText("请先连接 Maya。")
        else:
            if not self.results and not self._task:
                self.summary.setText("勾选项目后检测，或双击一行单独检测。")
            self._refresh()

    def _current(self):
        return self.tree.currentItem().data(0, Qt.UserRole)

    def _checked(self):
        return [k for k, item in self.rows.items() if item.checkState(0) == Qt.Checked]

    def _problems(self):
        return [k for k, r in self.results.items() if r["issues"] or r["errors"]]

    def _toggle(self, state):
        with QtCore.QSignalBlocker(self.tree):
            for item in self.rows.values():
                item.setCheckState(0, state)
        self._refresh()

    def _refresh(self):
        result = self.results.get(self._current(), {})
        count = len(self._checked())
        self.check_btn.setText(f"检测勾选项 ({count})")
        self.single_btn.setEnabled(self._online)
        self.check_btn.setEnabled(self._online and bool(count))
        self.recheck_btn.setEnabled(bool(self._problems()))
        self.locate_btn.setEnabled(bool(result.get("locatable") and self._indices()))
        self.fix_btn.setEnabled(bool(result.get("warning")))

    def _show_results(self):
        with QtCore.QSignalBlocker(self.tree):
            for key, row in self.rows.items():
                r = self.results.get(key)
                status = r["status"] if r else "待检查"
                row.setText(0, self.titles[key])
                row.setText(1, status)
                row.setText(2, str(len(r["issues"])) if r and not r["skipped"] else "—")
                row.setText(3, f"{r['seconds']:.3f}" if r else "—")
                color = {"通过": "#5ec269", "异常": "#e0a33a", "失败": "#e05555"}.get(status, "#999999")
                row.setForeground(1, QtGui.QColor(color))
        self._details()

    def _details(self):
        result = self.results.get(self._current())
        with QtCore.QSignalBlocker(self.details):
            self.details.clear()
            if not result:
                self.details.addItem("尚未检测")
            else:
                for i, text in enumerate(result["issues"]):
                    item = W.QListWidgetItem(text, self.details)
                    item.setData(Qt.UserRole, i)
                    item.setToolTip(text)
                for error in result["errors"]:
                    item = W.QListWidgetItem(error, self.details)
                    item.setToolTip(error)
                if not self.details.count():
                    self.details.addItem(result["skipped"] or "未发现异常")
        self._refresh()

    def _indices(self):
        selected = self.details.selectedItems()
        if selected:
            return sorted(i.data(Qt.UserRole) for i in selected if i.data(Qt.UserRole) is not None)
        return list(range(len(self.results[self._current()]["issues"])))

    def _single(self):
        self._check([self._current()])

    def _check(self, keys, reset=False):
        if reset:
            self.results.clear()
        for key in keys:
            self.results.pop(key, None)
        self._show_results()
        self._start("check", keys)

    def _locate(self):
        if self.locate_btn.isEnabled():
            key = self._current()
            self._start("locate", [key], ticket=self.results[key]["ticket"], indices=self._indices())

    def _preview(self):
        self._start("preview", [self._current()])

    def _confirm(self, key, result):
        self.preview_title.setText("修复预览  ·  " + self.titles[key])
        self.warning.setText(result["warning"])
        with QtCore.QSignalBlocker(self.candidates):
            self.candidates.clear()
            for text in result["issues"]:
                item = W.QListWidgetItem(text, self.candidates)
                item.setToolTip(text)
                item.setCheckState(Qt.Checked)
        self._update_count()
        self.pages.setCurrentIndex(1)
        self.cancel_btn.setFocus()

    def _toggle_preview(self, state):
        with QtCore.QSignalBlocker(self.candidates):
            for i in range(self.candidates.count()):
                self.candidates.item(i).setCheckState(state)
        self._update_count()

    def _chosen(self):
        return [i for i in range(self.candidates.count()) if self.candidates.item(i).checkState() == Qt.Checked]

    def _update_count(self):
        count = len(self._chosen())
        self.apply_btn.setText(f"确认修复 ({count})")
        self.apply_btn.setEnabled(bool(count))

    def _cancel(self):
        self.pages.setCurrentIndex(0)
        self.candidates.clear()

    def _apply(self):
        key, chosen = self._current(), self._chosen()
        if not chosen:
            return
        self._cancel()
        self._start("fix", [key], ticket=self.results[key]["ticket"], indices=chosen)

    def _start(self, operation, keys, **params):
        if not self._online or self._task or not keys:
            return
        self.setEnabled(False)
        message = {"check": "正在检测", "preview": "正在重新扫描", "fix": "正在修复", "locate": "正在定位"}
        self.summary.setText(message[operation] + "…")
        task = self._task = _Task(self.client, operation, keys, settings=self.options.payload(), **params)
        task.signals.finished.connect(self._finished, Qt.QueuedConnection)
        QtCore.QThreadPool.globalInstance().start(task)

    @QtCore.Slot(object, object)
    def _finished(self, task, response):
        if self._task is not task:
            return
        self._task = None
        self.setEnabled(True)
        data = self.log_result(task.operation, response)
        if not data:
            self.summary.setText("请求失败，详情见日志。")
            if task.operation in ("fix", "preview", "locate"):
                self.results.pop(task.keys[0], None)
                self._show_results()
            return
        if task.operation == "fix":
            self._check(list(self.results), reset=True)
        elif task.operation == "locate":
            self.summary.setText(f"已在 Maya 定位 {data['count']} 条明细。")
        else:
            results = data["results"]
            self.results.update(results)
            focus = next((k for k in task.keys if k in self._problems()), task.keys[0])
            self.tree.setCurrentItem(self.rows[focus])
            self._show_results()
            self.summary.setText(_summary(results))
            if task.operation == "preview" and results[focus]["warning"]:
                self._confirm(focus, results[focus])

    def format_log_result(self, action, result):
        if not result.get("ok"):
            error = str(result.get("error") or "Maya 未返回错误详情").strip()
            if "unknown action" in error or "unexpected keyword argument 'settings'" in error:
                error = "请先在 Maya「重载动作库」中重新扫描动作。"
            yield "error", error.splitlines()[-1]
            return
        data = result["data"]
        if action == "locate":
            yield "info", f"已定位 {data['count']} 条明细。"
        elif action == "fix":
            yield "info", f"已提交 {data['requested']} 项修复，正在复检。"
            for error in data["errors"]:
                yield "error", error
        else:
            results = data["results"]
            yield "info", f"检测 {len(results)} 项，{_summary(results)}"
            for key, r in results.items():
                if r["issues"]:
                    yield "warn", f"{self.titles[key]}，发现 {len(r['issues'])} 条异常。"
                for error in r["errors"]:
                    yield "error", f"{self.titles[key]}，{error}"


def create_widget(client, log, parent=None):
    return _Checklist(client, log, parent)
