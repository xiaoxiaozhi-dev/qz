"""One-page controller shape manager for the Maya card."""
from pathlib import Path

from PySide6 import QtCore, QtGui, QtWidgets as W
from plugins.maya.controller_manager import library
from plugins.maya.controller_manager.preview import AngleDialog, Gallery
from ui.plugin_widget import BasePluginWidget, set_role


_WIDTH_TICKS = 10  # Integer QSlider positions per unit of Maya lineWidth.
_DRIVERS = {
    "无": ("none", "只创建所选层级，不驱动源物体"),
    "t/r/s": ("prs", "分别约束位置、旋转和缩放"),
    "p/s": ("parent_scale", "父子约束和缩放约束"),
    "OPM": ("matrix", "通过偏移父对象矩阵（offsetParentMatrix）驱动源物体"),
    "child": ("child", "将源物体设为驱动节点的子级，保持世界姿态并归零关节方向"),
}


class _Signals(QtCore.QObject):
    done = QtCore.Signal(object)


class _Task(QtCore.QRunnable):
    def __init__(self, client, operation, params):
        super().__init__()
        self.client, self.operation, self.params = client, operation, params
        self.signals = _Signals()

    def run(self):
        try:
            result = self.client.call("controller_manager", operation=self.operation,
                                      connect_timeout=2, timeout=90, **self.params)
        except Exception as exc:
            result = dict(ok=False, error=str(exc))
        self.signals.done.emit(result)


class _Amount(W.QDoubleSpinBox):
    def __init__(self, initial, suffix):
        super().__init__()
        self.setButtonSymbols(W.QAbstractSpinBox.NoButtons)
        self.setDecimals(4)
        self.setRange(.0001, 100000)
        self.setValue(initial)
        self.setSuffix(suffix)
        self.setAlignment(QtCore.Qt.AlignCenter)
        self.setFixedSize(59, 26)

    def textFromValue(self, value):
        return self.locale().toString(value, "f", 4).rstrip("0").rstrip(self.locale().decimalPoint())


class _Swatch(W.QPushButton):
    def __init__(self, index, rgb):
        super().__init__()
        self.color = QtGui.QColor.fromRgbF(*rgb)
        self.setProperty("qzRole", "swatch")
        self.setSizePolicy(W.QSizePolicy.Ignored, W.QSizePolicy.Fixed)
        self.setFixedHeight(18)
        self.setAccessibleName(f"Maya 索引色 {index}")

    def paintEvent(self, event):
        rect = QtCore.QRectF(self.rect())
        with QtGui.QPainter(self) as painter:
            painter.setRenderHint(QtGui.QPainter.Antialiasing)
            painter.setBrush(self.color)
            painter.setPen(QtCore.Qt.NoPen)
            if not self.isEnabled():
                painter.setOpacity(.35)
            elif self.underMouse() or self.hasFocus() or self.isDown():
                edge = QtCore.Qt.black if self.color.lightnessF() > .6 else QtCore.Qt.white
                width = 2 if self.isDown() else 1
                painter.setPen(QtGui.QPen(edge, width))
                rect.adjust(width/2, width/2, -width/2, -width/2)
            painter.drawRoundedRect(rect, 3, 3)


def button(text, action):
    b = W.QPushButton(text)
    b.setProperty("qzDensity", "compact")
    b.setMinimumWidth(0)
    b.setSizePolicy(W.QSizePolicy.Preferred, W.QSizePolicy.Fixed)
    b.setMinimumHeight(26)
    b.clicked.connect(lambda checked=False: action())
    return b


def row(*parts, gap=5):
    layout = W.QHBoxLayout()
    layout.setSpacing(gap)
    for part in parts:
        if part is None:
            layout.addStretch()
        elif isinstance(part, W.QLayout):
            layout.addLayout(part)
        else:
            layout.addWidget(part)
    return layout


def line():
    separator = W.QFrame()
    separator.setFrameShape(W.QFrame.HLine)
    separator.setFrameShadow(W.QFrame.Sunken)
    separator.setFixedHeight(2)
    return separator


class ControllerManager(W.QWidget, BasePluginWidget):
    action_label = "控制器管理"

    def __init__(self, client, log, parent=None):
        super().__init__(parent)
        self.client, self.log = client, log
        self.store = library.Library()
        self.gallery = Gallery(self.store)
        self._task = self._callback = None
        self.shape_clip = self.color_clip = None
        self.groups, self.amounts, self.steps = {}, {}, {}
        self.title = W.QLabel()
        self.title.setSizePolicy(W.QSizePolicy.Ignored, W.QSizePolicy.Preferred)
        self.counter = W.QLabel()
        set_role(self.counter, "hint")
        self.gallery.currentRowChanged.connect(self._title)
        self.gallery.itemDoubleClicked.connect(lambda item: self.create())
        self.gallery.customContextMenuRequested.connect(self._menu)
        self.gallery.refresh()

        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(9, 9, 9, 9)
        layout.setSpacing(8)
        header = row(self.title, self.counter)
        header.setStretch(0, 1)
        for text, width, callback in (("导入", 50, self._import), ("导出", 50, self._export),
                                      ("保存形状", 74, self._save)):
            b = button(text, callback)
            b.setFixedWidth(width)
            header.addWidget(b)
        layout.addLayout(header)
        layout.addWidget(self.gallery)
        self.form = W.QFormLayout()
        self.form.setRowWrapPolicy(W.QFormLayout.DontWrapRows)
        self.form.setLabelAlignment(QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter)
        self.form.setFieldGrowthPolicy(W.QFormLayout.AllNonFixedFieldsGrow)
        self.form.setHorizontalSpacing(8)
        self.form.setVerticalSpacing(7)
        layout.addLayout(self.form)
        self.radius = _Amount(1, " cm")
        self.ctrl = W.QCheckBox("Ctrl")
        self.grp = W.QCheckBox("Grp")
        self.offset = W.QCheckBox("Offset")
        self.ctrl.setChecked(True)
        self.grp.setChecked(True)
        self.ctrl.setToolTip("取消后使用最内层组作为驱动源，只有「child」会改变源物体的父级")
        self.soft = W.QCheckBox("软选择半径")
        self.ctrl.toggled.connect(self._creation_state)
        self.soft.toggled.connect(self._creation_state)
        self.form.addRow("半径", row(self.radius, None, self.soft, gap=8))
        self.form.addRow("创建选项", row(self.ctrl, self.grp, self.offset, None, gap=12))
        self.form.addRow("驱动选项", self._radios("driver", _DRIVERS, "无"))
        for radio in self.groups["driver"].buttons():
            radio.setToolTip(_DRIVERS[radio.text()][1])
        self.create_btn = button("创建", self.create)
        self.replace_btn = button("替换", self.replace)
        self.copy_btn = button("复制", self.copy)
        self.paste_btn = button("粘贴", lambda: self.send("paste", "粘贴", shapes=self.shape_clip))
        self.paste_btn.setEnabled(False)
        self.form.addRow(row(self.create_btn, self.replace_btn, self.copy_btn, self.paste_btn))
        self.form.addRow(line())
        for op, label, default, value, unit in (
                ("scale", "缩放", "XYZ", 10, "%"), ("rotate", "旋转", "Z", 90, "°"),
                ("offset", "偏移", "X", .1, " cm")):
            choices = ("X", "Y", "Z", "XYZ") if op == "scale" else ("X", "Y", "Z")
            axes = self._radios(op, choices, default)
            self.amounts[op] = _Amount(value, unit)
            steps = []
            for sign, symbol in ((-1, "−"), (1, "+")):
                b = button(symbol, lambda k=op, s=sign, t=label: self.send(
                    k, t, axis=self.choice(k), value=s*self.amounts[k].value()))
                b.setFixedWidth(31)
                b.setAccessibleName(label + symbol)
                steps.append(b)
            self.steps[op] = steps
            self.form.addRow(label, row(axes, None, self.amounts[op], *steps, gap=4))
        self.form.addRow(line())
        self.form.addRow("镜像", row(self._radios("mirror", "XYZ", "X"), None,
                                     self._radios("space", ("自身", "世界"), "世界")))
        self.mirror_btn = button("镜像形状", lambda: self.send(
            "mirror", "镜像", axis=self.choice("mirror"),
            space="world" if self.choice("space") == "世界" else "self"))
        self.merge_btn = button("合并形状", lambda: self.send("merge", "合并"))
        self.form.addRow(row(self.mirror_btn, self.merge_btn))
        self.form.addRow(line())
        self.viewport, self.outliner = W.QCheckBox("视口"), W.QCheckBox("大纲")
        self.viewport.setChecked(True)
        self.rgb = button("自定义颜色", self._rgb)
        self.rgb.setFixedWidth(110)
        self._indicator(QtGui.QColor("#40bfab"))
        self.form.addRow("颜色", row(self.viewport, self.outliner, None, self.rgb, gap=10))
        # The canvas proxy starts at minimumSizeHint. The shared swatch style
        # allows a 0px minimum, so reserve both palette rows on their container.
        palette = W.QWidget()
        palette.setFixedHeight(38)
        colors = W.QGridLayout(palette)
        colors.setContentsMargins(0, 0, 0, 0)
        colors.setSpacing(2)
        self.swatches = []
        for index, rgb in enumerate(library.data.PALETTE):
            swatch = _Swatch(index, rgb)
            swatch.clicked.connect(lambda checked=False, i=index: self.apply_color(dict(index=i)))
            colors.addWidget(swatch, index//16, index%16)
            self.swatches.append(swatch)
        self.form.addRow(palette)
        self.copy_color_btn = button("复制颜色", self._copy_color)
        self.paste_color_btn = button("粘贴颜色", lambda: self.apply_color(self.color_clip))
        self.paste_color_btn.setEnabled(False)
        self.form.addRow(row(self.copy_color_btn, self.paste_color_btn,
                             button("重置颜色", lambda: self.apply_color(None))))
        self.width_slider = W.QSlider(QtCore.Qt.Horizontal)
        self.width_slider.setRange(_WIDTH_TICKS, 10 * _WIDTH_TICKS)
        self.width_slider.setSingleStep(1)
        self.width_slider.setPageStep(1)
        self.width_slider.setValue(_WIDTH_TICKS)
        self.width_label = W.QLabel("1.0")
        self.width_label.setMinimumWidth(27)
        self.width_slider.valueChanged.connect(self._width_changed)
        self.width_slider.sliderReleased.connect(self._width_commit)
        self.default_btn = button("默认", self._default)
        self.default_btn.setFixedWidth(52)
        self.form.addRow("线宽", row(self.width_slider, self.width_label, self.default_btn))
        for error in self.store.errors:
            self.note("加载失败 " + error, "error")

    def _radios(self, name, items, default):
        group = self.groups[name] = W.QButtonGroup(self)
        for item in items:
            radio = W.QRadioButton(item)
            radio.setStyleSheet("QRadioButton { spacing: 3px; } "
                                "QRadioButton::indicator { width: 12px; height: 12px; border-radius: 7px; }")
            group.addButton(radio)
            radio.setChecked(item == default)
        return row(*group.buttons(), gap=6)

    def choice(self, key):
        return self.groups[key].checkedButton().text()

    def _title(self, i=None):
        key = self.gallery.key()
        name = self.store.items[key]["name"] if key else "无形状"
        self.title.setToolTip(name)
        self.title.setTextFormat(QtCore.Qt.PlainText)
        self.title.setText(self.title.fontMetrics().elidedText(name, QtCore.Qt.ElideRight, max(30, self.title.width())))
        self.counter.setText(f"{self.gallery.currentRow()+1}/{self.gallery.count()}")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._title()

    def note(self, message, level="info"):
        getattr(self.log, level, self.log.info)(f"[{self.action_label}] {message}")

    def send(self, operation, label, done=None, **kwargs):
        if self._task is not None:
            return
        self._callback = done
        self._label = label
        task = self._task = _Task(self.client, operation, kwargs)
        self.setEnabled(False)
        task.signals.done.connect(self._finished, QtCore.Qt.QueuedConnection)
        QtCore.QThreadPool.globalInstance().start(task)

    @QtCore.Slot(object)
    def _finished(self, response):
        callback = self._callback
        self._callback = self._task = None
        self.setEnabled(True)
        result = self.log_result("controller_manager", response)
        if result and not result.get("warning") and callback:
            callback(result)

    def format_log_result(self, action, result):
        if not result.get("ok"):
            error = str(result.get("error") or "未收到 Maya 响应").strip().splitlines()
            yield "error", f"{self._label}失败，{error[-1]}"
            return
        data = result.get("data") or {}
        if data.get("warning"):
            yield "warn", data["warning"]
        elif self._callback is None:
            n = data.get("count", 0)
            unit = {"合并": "个形状", "创建组": "套组"}.get(self._label, "个控制器")
            yield "info", f"{self._label}完成，处理 {n} {unit}" if n else f"{self._label}没有变化"

    def _creation_state(self):
        self.soft.setEnabled(self.ctrl.isChecked())
        self.radius.setEnabled(self.ctrl.isChecked() and not self.soft.isChecked())

    def create(self):
        options = dict(ctrl=self.ctrl.isChecked(), grp=self.grp.isChecked(), offset=self.offset.isChecked())
        if not any(options.values()):
            self.note("请至少勾选 Ctrl、Grp 或 Offset 中的一项", "warn")
            return
        params = {}
        if options["ctrl"]:
            key = self.gallery.key()
            if not key:
                self.note("请选择控制器形状", "warn")
                return
            params.update(shapes=self.store.items[key]["shapes"], soft=self.soft.isChecked(),
                          radius=self.radius.value())
        self.send("create", "创建" if options["ctrl"] else "创建组", create_options=options,
                  driver=_DRIVERS[self.choice("driver")][0], **params)

    def replace(self):
        if self.gallery.key():
            self.send("replace", "替换", shapes=self.store.items[self.gallery.key()]["shapes"])

    def copy(self):
        def done(result):
            self.shape_clip = result["shapes"]
            self.paste_btn.setEnabled(True)
        self.send("capture", "复制形状", done)

    def _copy_color(self):
        def done(result):
            self.color_clip = result["color"]
            self.paste_color_btn.setEnabled(True)
        self.send("copy_color", "复制颜色", done)

    def apply_color(self, color):
        if not (self.viewport.isChecked() or self.outliner.isChecked()):
            self.note("请勾选视口或大纲", "warn")
            return
        self.send("color" if color else "reset_color", "设置颜色" if color else "重置颜色",
                  color=color or {}, viewport=self.viewport.isChecked(), outliner=self.outliner.isChecked())

    def _indicator(self, color):
        self.custom_color = color
        pixmap = QtGui.QPixmap(14, 13)
        pixmap.fill(color)
        self.rgb.setIcon(QtGui.QIcon(pixmap))

    def _picker_anchor(self):
        # A card is embedded in a QGraphicsProxyWidget. Parent the picker to the
        # real window and convert the card center through the visible view once.
        proxy = self.window().graphicsProxyWidget()
        views = [] if not proxy or not proxy.scene() else [
            v for v in proxy.scene().views() if v.isVisible()]
        if not views:
            return (None if proxy else self.window(), self.mapToGlobal(self.rect().center()),
                    self.screen().availableGeometry())
        view = next((v for v in views if v.viewport().underMouse()), views[0])
        viewport = view.viewport()
        center = viewport.mapToGlobal(view.mapFromScene(proxy.mapToScene(proxy.boundingRect().center())))
        canvas = QtCore.QRect(viewport.mapToGlobal(QtCore.QPoint()), viewport.size())
        button_pos = proxy.mapToScene(proxy.subWidgetRect(self.rgb).center())
        screen = QtGui.QGuiApplication.screenAt(viewport.mapToGlobal(view.mapFromScene(button_pos))) or view.screen()
        bounds = canvas.intersected(screen.availableGeometry())
        return view.window(), center, bounds if not bounds.isEmpty() else canvas

    def _rgb(self):
        parent, center, bounds = self._picker_anchor()
        picker = W.QColorDialog(parent)
        picker.setOption(W.QColorDialog.DontUseNativeDialog)
        picker.setCurrentColor(self.custom_color)
        picker.adjustSize()
        # QColorDialog has a fixed minimum size. On small canvases keep its full
        # controls accessible through a scroll area rather than clipping them.
        window = picker
        if picker.width()+20 > bounds.width() or picker.height()+42 > bounds.height():
            window = W.QDialog(parent)
            scroll = W.QScrollArea()
            picker.setWindowFlags(QtCore.Qt.Widget)
            scroll.setWidget(picker)
            layout = W.QVBoxLayout(window)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.addWidget(scroll)
            picker.accepted.connect(window.accept)
            picker.rejected.connect(window.reject)
            window.resize(picker.size()+QtCore.QSize(18, 18))
        try:
            window.setWindowTitle("自定义颜色")
            window.setWindowModality(QtCore.Qt.WindowModal)
            window.show()
            frame = window.frameGeometry()
            if window is not picker:
                chrome = frame.size() - window.size()
                window.resize(window.size().boundedTo(bounds.size() - chrome))
                frame = window.frameGeometry()
            frame.moveCenter(center)
            window.move(max(bounds.left(), min(frame.left(), bounds.right()-frame.width()+1)),
                        max(bounds.top(), min(frame.top(), bounds.bottom()-frame.height()+1)))
            if window.exec() != W.QDialog.Accepted:
                return
            color = picker.selectedColor()
        finally:
            window.deleteLater()
        if color.isValid():
            self._indicator(color)
            self.apply_color(dict(rgb_mode=True, rgb=list(color.getRgbF()[:3])))

    def _width_changed(self, value):
        self.width_label.setText(f"{value / _WIDTH_TICKS:.1f}")
        if not self.width_slider.isSliderDown():
            self._width_commit()

    def _width_commit(self):
        self.send("width", "设置线宽", value=self.width_slider.value() / _WIDTH_TICKS)

    def _default(self):
        with QtCore.QSignalBlocker(self.width_slider):
            self.width_slider.setValue(_WIDTH_TICKS)
        self.width_label.setText("默认")
        self.send("width", "恢复默认线宽", value=-1)

    def _import(self):
        files, _ = W.QFileDialog.getOpenFileNames(self, "导入控制器形状", "", "形状 (*.json *.cs)")
        self.import_files(files)

    def import_files(self, files):
        last, count = None, 0
        for file in files:
            try:
                last = self.store.save(library.read(file), unique=True)
                count += 1
            except (ValueError, OSError) as exc:
                self.note(f"{Path(file).name} 导入失败，{exc}", "error")
        if last:
            self.gallery.refresh(last)
            self.note(f"已导入 {count} 个形状")

    def _export(self):
        path = self.gallery.key()
        if not path:
            return
        doc = self.store.items[path]
        name = "".join(ch if ch.isalnum() or ch in "_-" else "_" for ch in doc["name"])
        dest, _ = W.QFileDialog.getSaveFileName(self, "导出形状", name+".json", "JSON (*.json)")
        if dest:
            try:
                target = Path(dest)
                if target.suffix.lower() != ".json":
                    target = Path(dest+".json")
                    if target.exists() and not self._confirm(f"覆盖 {target.name}？"):
                        return
                if target.resolve().parent in (library.BUILTIN.resolve(), self.store.root.resolve()):
                    raise ValueError("请选择库以外的目录，库内修改请使用保存或覆盖")
                library.write(target, doc)
                self.note(f"已导出 {target}")
            except (ValueError, OSError) as exc:
                self.note(f"导出失败，{exc}", "error")

    def _confirm(self, text):
        return W.QMessageBox.question(self, self.action_label, text, W.QMessageBox.Yes | W.QMessageBox.No,
                                      W.QMessageBox.No) == W.QMessageBox.Yes

    def _store(self, doc, overwrite=None):
        try:
            saved = self.store.save(doc, overwrite)
            self.gallery.refresh(saved)
            self.note(f"已保存 {self.store.items[saved]['name']}")
        except (ValueError, OSError) as exc:
            self.note(f"保存失败，{exc}", "error")

    def _save(self, overwrite=None):
        def done(result):
            if overwrite:
                doc = self.store.items[overwrite]
                self._store(dict(doc, shapes=result["shapes"]), overwrite)
            else:
                name, ok = W.QInputDialog.getText(self, "保存形状", "形状名称", text=result["name"])
                if ok:
                    self._store(dict(version=1, name=name, shapes=result["shapes"]))
        if overwrite and not self._confirm(f"将选中的控制器保存为「{self.store.items[overwrite]['name']}」并覆盖？"):
            return
        self.send("capture", "读取控制器", done)

    def _menu(self, pos):
        item = self.gallery.itemAt(pos)
        if not item or not self.isEnabled():
            return
        self.gallery.setCurrentItem(item)
        key = self.gallery.key()
        doc = self.store.items[key]
        owned = key.parent == self.store.root
        menu = W.QMenu(self)
        actions = {}

        def add(text, callback, enabled=True):
            action = menu.addAction(text)
            action.setEnabled(enabled)
            actions[action] = callback

        def rename():
            name, ok = W.QInputDialog.getText(self, "重命名", "形状名称", text=doc["name"])
            if ok:
                self._store(dict(doc, name=name), key)

        def angle():
            dlg = AngleDialog(self, doc)
            if dlg.exec() == W.QDialog.Accepted:
                if owned:
                    self._store(dlg.doc, key)
                else:
                    name, ok = W.QInputDialog.getText(self, "另存自定义形状", "形状名称", text=doc["name"]+" 副本")
                    if ok:
                        self._store(dict(dlg.doc, name=name))

        def delete():
            if self._confirm(f"从自定义库删除「{doc['name']}」？此操作不进入 Maya 撤销栈。"):
                try:
                    self.store.delete(key)
                    self.gallery.refresh()
                except (ValueError, OSError) as exc:
                    self.note(str(exc), "error")

        add("创建控制器", self.create)
        add("替换选中控制器", self.replace)
        menu.addSeparator()
        add("设置预览角度" if owned else "设置预览角度并另存", angle)
        add("重命名", rename, owned)
        add("覆盖保存", lambda: self._save(key), owned)
        add("导出形状", self._export)
        add("删除形状", delete, owned)
        chosen = menu.exec(self.gallery.viewport().mapToGlobal(pos))
        if chosen in actions:
            actions[chosen]()
        menu.deleteLater()


def create_widget(client, log, parent=None):
    return ControllerManager(client, log, parent)
