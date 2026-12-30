"""Paint the controller library directly from local-space NURBS data."""
from PySide6 import QtCore, QtGui, QtWidgets

from plugins.maya.controller_manager import library


def draw_shape(painter, rect, lines, selected=False, hover=False):
    painter.save()
    painter.setRenderHint(QtGui.QPainter.Antialiasing)
    border, foreground = "#505050", "#dfdfdf"
    if selected:
        border, foreground = "#40bfab", "#6ee5cb"
    elif hover:
        border = "#959595"
    painter.setBrush(QtGui.QColor("#23423d" if selected else "#323232"))
    painter.setPen(QtGui.QColor(border))
    painter.drawRoundedRect(QtCore.QRectF(rect).adjusted(2, 2, -2, -2), 4, 4)
    painter.translate(QtCore.QRectF(rect).center())
    span = min(rect.width(), rect.height())*.65
    painter.scale(span, span)
    pen = QtGui.QPen(QtGui.QColor(foreground), 1.45)
    pen.setCosmetic(True)
    pen.setJoinStyle(QtCore.Qt.RoundJoin)
    painter.setPen(pen)
    for line in lines:
        painter.drawPolyline(line)
    painter.restore()


def polygons(doc):
    return [QtGui.QPolygonF([QtCore.QPointF(x, y) for x, y in line]) for line in library.projection(doc)]


class _Tile(QtWidgets.QStyledItemDelegate):
    def sizeHint(self, option, index):
        return self.parent().gridSize()

    def paint(self, painter, option, index):
        gallery = self.parent()
        path = gallery.keys[index.row()]
        if path not in gallery.lines:
            gallery.lines[path] = polygons(gallery.library.items[path])
        draw_shape(painter, option.rect, gallery.lines[path],
                   bool(option.state & QtWidgets.QStyle.State_Selected),
                   bool(option.state & QtWidgets.QStyle.State_MouseOver))


class Gallery(QtWidgets.QListWidget):
    def __init__(self, store):
        super().__init__()
        self.library = store
        self.lines = {}
        self.keys = []
        self.columns = 5
        self.setProperty("qzItemContextMenu", True)
        self.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
        self.setViewMode(QtWidgets.QListView.IconMode)
        self.setMovement(QtWidgets.QListView.Static)
        self.setResizeMode(QtWidgets.QListView.Adjust)
        self.setUniformItemSizes(True)
        self.setWordWrap(False)
        self.setItemDelegate(_Tile(self))
        self.setMouseTracking(True)
        self.setVerticalScrollMode(QtWidgets.QAbstractItemView.ScrollPerPixel)
        self.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOn)
        self.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        self.setFixedHeight(146)
        self.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Fixed)

    def refresh(self, path=None):
        self.clear()
        self.lines.clear()
        self.keys = list(self.library.items)
        for key in self.keys:
            item = QtWidgets.QListWidgetItem()
            item.setToolTip(self.library.items[key]["name"])
            item.setData(QtCore.Qt.AccessibleTextRole, item.toolTip())
            self.addItem(item)
        if self.keys:
            self.setCurrentRow(self.keys.index(path) if path in self.keys else 0)
            self.scrollToItem(self.currentItem())

    def _resize_grid(self):
        w = self.viewport().width() // self.columns
        if w > 0:
            size = QtCore.QSize(w, 48 if self.columns == 5 else max(32, int(w*.87)))
            if self.gridSize() != size:
                self.setGridSize(size)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._resize_grid()

    def wheelEvent(self, event):
        if event.modifiers() & QtCore.Qt.ControlModifier:
            self.columns = max(2, min(8, self.columns + (-1 if event.angleDelta().y() > 0 else 1)))
            self._resize_grid()
            if self.currentItem():
                self.scrollToItem(self.currentItem())
            event.accept()
        else:
            super().wheelEvent(event)

    def key(self):
        return self.keys[self.currentRow()] if self.currentRow() >= 0 else None


class AngleDialog(QtWidgets.QDialog):
    def __init__(self, parent, doc):
        super().__init__(parent)
        self.setWindowTitle("预览角度")
        self.doc = dict(doc)
        self.view = QtWidgets.QLabel()
        self.view.setFixedSize(180, 160)
        self.spins = []
        form = QtWidgets.QFormLayout(self)
        form.addRow(self.view)
        angles = doc.get("preview", {}).get("rotation", [0, 0, 0])
        for axis, value in zip("XYZ", angles):
            spin = QtWidgets.QDoubleSpinBox()
            spin.setRange(-360, 360)
            spin.setValue(value)
            spin.setSuffix("°")
            spin.valueChanged.connect(self.render_shape)
            self.spins.append(spin)
            form.addRow(axis, spin)
        self.auto = QtWidgets.QCheckBox("自动选择角度")
        self.auto.setChecked("preview" not in doc)
        self.auto.toggled.connect(self.render_shape)
        form.addRow(self.auto)
        buttons = QtWidgets.QDialogButtonBox()
        buttons.addButton("保存", QtWidgets.QDialogButtonBox.AcceptRole)
        buttons.addButton("取消", QtWidgets.QDialogButtonBox.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)
        self.render_shape()

    def render_shape(self):
        for spin in self.spins:
            spin.setEnabled(not self.auto.isChecked())
        if self.auto.isChecked():
            self.doc.pop("preview", None)
        else:
            self.doc["preview"] = dict(rotation=[spin.value() for spin in self.spins])
        pix = QtGui.QPixmap(self.view.size())
        pix.fill(QtCore.Qt.transparent)
        painter = QtGui.QPainter(pix)
        draw_shape(painter, pix.rect(), polygons(self.doc))
        painter.end()
        self.view.setPixmap(pix)
