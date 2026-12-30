"""Maya-local shortcut runtime. Startup does not import the Qz bridge."""

from html import escape
import json
import math
import os
from pathlib import Path
import re
import tempfile


DEFAULT_KEY = "S"
_MODIFIERS = ("Ctrl", "Alt", "Shift")
_PAINT_CLIENT = "artAttrSkin"
_APP_FILTER = "_qzPickSkinInfluenceFilter"
_SAMPLE_INTERVAL_MS = 200
_JOINT_RADIUS_PX = 10


def parse_key(key):
    parts = key.split("+") if isinstance(key, str) else []
    if (not parts or not re.fullmatch(r"[A-Z0-9]|F(?:[1-9]|1[0-2])", parts[-1])
            or len(set(parts[:-1])) != len(parts[:-1]) or set(parts[:-1]) - set(_MODIFIERS)):
        raise ValueError("快捷键须为 A–Z、0–9 或 F1–F12，可组合 Ctrl、Alt、Shift")
    return "+".join([modifier for modifier in _MODIFIERS if modifier in parts[:-1]] + parts[-1:])


def settings_path(cmds):
    return Path(cmds.internalVar(userPrefDir=True)) / "qzPickSkinInfluence.json"


def read_settings(cmds):
    try:
        data = json.loads(settings_path(cmds).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return False, DEFAULT_KEY
    if not isinstance(data, dict) or type(data.get("enabled")) is not bool:
        raise ValueError("Maya 的 Qz 拾取蒙皮影响设置无效")
    return data["enabled"], parse_key(data.get("key"))


def write_settings(cmds, enabled, key):
    write_preference(settings_path(cmds), json.dumps({"enabled": enabled, "key": key}).encode("utf-8"))


def write_preference(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=path.stem + "-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def paint_hotkey_conflict(cmds, key):
    if not cmds.hotkeyCtx(q=True, typeExists="Tool"):
        return ""
    parts = key.split("+")
    clients = cmds.hotkeyCtx(q=True, type="Tool", clientArray=True) or []
    if isinstance(clients, str):
        clients = [clients]
    if _PAINT_CLIENT not in clients:
        return ""
    options = dict(q=True, ctrlModifier="Ctrl" in parts[:-1], altModifier="Alt" in parts[:-1],
                   shiftModifier="Shift" in parts[:-1])
    base = parts[-1]
    if len(base) == 1:
        base = base.lower()
    for flag in ("name", "releaseName"):
        command = cmds.hotkey(base, ctxClient=_PAINT_CLIENT, **options, **{flag: True})
        if command:
            return command
    return ""


def _paint_context(cmds):
    ctx = cmds.currentCtx()
    if cmds.contextInfo(ctx, c=True) != _PAINT_CLIENT:
        return None
    query = cmds.artAttrSkinPaintCtx
    if (query(ctx, q=True, whichTool=True) != "skinWeights"
            or query(ctx, q=True, skinPaintMode=True) != 1
            or query(ctx, q=True, influence=True) == "blendWeight"):
        return None
    if (cmds.optionMenuGrp("artAttrSkinWeightType", exists=True)
            and cmds.optionMenuGrp("artAttrSkinWeightType", q=True, select=True) == 2):
        return None
    return ctx


def _viewport_pixel(local_x, local_y, width, height, pixel_width, pixel_height):
    return (int(local_x * pixel_width / width),
            pixel_height - 1 - int(local_y * pixel_height / height))


def _cursor_at(gui, widgets):
    pos = gui.QCursor.pos()
    return pos, widgets.QApplication.widgetAt(pos)


def _hovered_view(cmds, omui, widgets, wrap, pos, under):
    if under is None:
        return None
    for panel in cmds.getPanel(type="modelPanel"):
        try:
            view = omui.M3dView.getM3dViewFromModelPanel(panel)
            pointer = view.widget()
            if pointer is None:
                continue
            widget = wrap(int(pointer), widgets.QWidget)
            if not widget.isVisible() or not (widget == under or widget.isAncestorOf(under)):
                continue
            local = widget.mapFromGlobal(pos)
            if widget.rect().contains(local) and view.portWidth() > 0 and view.portHeight() > 0:
                pixel = _viewport_pixel(local.x(), local.y(), widget.width(), widget.height(),
                                        view.portWidth(), view.portHeight())
                return panel, view, widget, pixel
        except (RuntimeError, TypeError):
            continue
    return None


def _paint_skin(cmds, om, oma, ctx):
    query = cmds.artAttrSkinPaintCtx
    active = query(ctx, q=True, attrSelected=True) or ""
    if not (active.startswith("skinCluster.") and active.endswith(".paintWeights")):
        return None
    cluster = active[len("skinCluster."):-len(".paintWeights")]
    attrs = (query(ctx, q=True, objattrArrayNoMenu=True) or "").split()
    # The native selection callback also clears paintTrans on other listed skins.
    if {attr for attr in attrs if attr.startswith("skinCluster.")} != {active}:
        return None
    return cluster, oma.MFnSkinCluster(om.MSelectionList().add(cluster).getDependNode(0))


def _verified_tri_vertices(om, skin, mesh_path, mesh, face, triangle):
    index = skin.indexForOutputShape(mesh_path.node())
    source = om.MFnDependencyNode(mesh_path.node()).findPlug("inMesh", False).sourceWithConversion()
    if source != skin.findPlug("outputGeometry", False).elementByLogicalIndex(index):
        return None
    geometry = skin.findPlug("input", False).elementByLogicalIndex(index)
    original = om.MFnMesh(geometry.child(skin.attribute("inputGeometry")).asMObject())
    if (original.numVertices != mesh.numVertices
            or tuple(map(list, original.getVertices())) != tuple(map(list, mesh.getVertices()))):
        return None
    return mesh.getPolygonTriangleVertices(face, triangle)


def _hit_mesh(cmds, om, panel, view, pixel):
    if not cmds.modelEditor(panel, q=True, polymeshes=True):
        return None
    origin, far = om.MPoint(), om.MPoint()
    view.viewToWorld(*pixel, origin, far)
    direction = far - origin
    limit = direction.length()
    if limit <= 0:
        return None
    ray = om.MFloatPoint(origin), om.MFloatVector(direction / limit)
    filters = view.filteredObjectList()
    filtered = bool(cmds.isolateSelect(panel, q=True, state=True)
                    or cmds.modelEditor(panel, q=True, objectFilter=True))
    nearest = None
    for name in cmds.ls(dag=True, type="mesh", allPaths=True, long=True, visible=True, noIntermediate=True) or []:
        path = om.MSelectionList().add(name).getDagPath(0)
        if filtered:
            parent = om.MDagPath(path)
            parent.pop()
            if not (filters.hasItem(path) or filters.hasItem(parent)):
                continue
        mesh = om.MFnMesh(path)
        hidden = set(mesh.getInvisibleFaces())
        options = {}
        if hidden:
            faces = [i for i in range(mesh.numPolygons) if i not in hidden]
            if not faces:
                continue
            options["faceIds"] = faces
        hit = mesh.closestIntersection(*ray, om.MSpace.kWorld, limit, False, **options)
        if hit is not None and hit[1] < limit:
            limit = hit[1]
            nearest = path, mesh, hit
    return nearest


def _joint_influence(om, influences, view, pixel):
    nearest = None
    for influence in influences:
        if not influence.node().hasFn(om.MFn.kJoint):
            continue
        pivot = om.MFnTransform(influence).rotatePivot(om.MSpace.kWorld)
        x, y, in_view = view.worldToView(pivot)
        distance = (x - pixel[0]) ** 2 + (y - pixel[1]) ** 2
        if in_view and distance <= _JOINT_RADIUS_PX ** 2:
            candidate = distance, influence.fullPathName(), influence.partialPathName()
            if nearest is None or candidate < nearest:
                nearest = candidate
    return nearest[2] if nearest is not None else None


def _surface_influence(cmds, om, skin, influences, panel, view, pixel):
    geometry = _hit_mesh(cmds, om, panel, view, pixel)
    if geometry is None:
        return
    path, mesh, (_, _, face, triangle, u, v) = geometry
    if (path.isInstanced() or cmds.getAttr(path.fullPathName() + ".displaySmoothMesh")
            or not any(path.node() == node for node in skin.getOutputGeometry())):
        return
    vertices = _verified_tri_vertices(om, skin, path, mesh, face, triangle)
    if vertices is None:
        return
    # MFnSingleIndexedComponent orders elements by their index.
    corners = sorted(zip(vertices, (u, v, 1. - u - v)))
    component = om.MFnSingleIndexedComponent()
    ids = component.create(om.MFn.kMeshVertComponent)
    component.addElements([vertex for vertex, _ in corners])
    weights, width = skin.getWeights(path, ids)
    if width == 0 or width != len(influences) or len(weights) != 3 * width:
        return
    values = [math.fsum(max(0., bary) * weights[row * width + column]
                        for row, (_, bary) in enumerate(corners))
              for column in range(width)]
    if not all(math.isfinite(weight) for weight in values) or max(values) <= 0:
        return
    best = min(range(width), key=lambda i: (-values[i], influences[i].fullPathName()))
    return influences[best].partialPathName()


def _pick(cmds, mel, om, oma, ctx, panel, view, pixel, *, initial):
    paint = _paint_skin(cmds, om, oma, ctx)
    if paint is None:
        return
    cluster, skin = paint
    influences = skin.influenceObjects()
    chosen = _joint_influence(om, influences, view, pixel)
    if chosen is None:
        chosen = _surface_influence(cmds, om, skin, influences, panel, view, pixel)
    if chosen is None or chosen not in (cmds.listConnections(cluster + ".matrix", s=True, d=False) or []):
        return
    current = cmds.artAttrSkinPaintCtx(ctx, q=True, influence=True)
    if chosen != current:
        mel.eval("artSkinSelectInfluenceForCluster(\"artAttrSkinPaintCtx\", %s, %s);"
                 % (json.dumps(chosen, ensure_ascii=False), json.dumps(cluster, ensure_ascii=False)))
        if cmds.artAttrSkinPaintCtx(ctx, q=True, influence=True) != chosen:
            return
    elif not initial:
        return
    if cmds.treeView("theSkinClusterInflList", exists=True):
        mel.eval('artSkinRevealSelected("artAttrSkinPaintCtx");')
    cmds.inViewMessage(statusMessage=escape(chosen.rsplit("|", 1)[-1]), position="topCenter",
                       fontSize=20, frameOffset=24, fade=True, fadeInTime=0, fadeStayTime=1000,
                       fadeOutTime=150)


def _qt():
    try:
        from PySide2 import QtCore, QtGui, QtWidgets
        from shiboken2 import wrapInstance
    except ImportError:
        from PySide6 import QtCore, QtGui, QtWidgets
        from shiboken6 import wrapInstance
    return QtCore, QtGui, QtWidgets, wrapInstance


def _event_filter(app, qt, cmds, mel, om, oma, omui):
    core, gui, widgets, wrap = qt
    modifier_flags = dict(Ctrl=core.Qt.ControlModifier, Alt=core.Qt.AltModifier, Shift=core.Qt.ShiftModifier)
    modifier_keys = (core.Qt.Key_Control, core.Qt.Key_Alt, core.Qt.Key_Shift, core.Qt.Key_Meta)
    input_types = (widgets.QLineEdit, widgets.QTextEdit, widgets.QPlainTextEdit,
                   widgets.QAbstractSpinBox, widgets.QComboBox, widgets.QAbstractItemView)

    def editing(widget):
        while isinstance(widget, widgets.QWidget):
            if isinstance(widget, input_types):
                return True
            widget = widget.parentWidget()
        return False

    class ViewportFilter(core.QObject):
        key = ""
        held = None

        def __init__(self, parent):
            super().__init__(parent)
            self.sample_key = ""
            self.last_position = None
            self.timer = core.QTimer(self)
            self.timer.setSingleShot(True)
            self.timer.setTimerType(core.Qt.PreciseTimer)
            self.timer.setInterval(_SAMPLE_INTERVAL_MS)
            self.timer.timeout.connect(self._sample_movement)

        def _target(self, cursor, receiver=None):
            try:
                focus = app.focusWidget()
                if app.activePopupWidget() or app.activeModalWidget() or editing(receiver) or editing(focus):
                    return None
                ctx = _paint_context(cmds)
                hovered = _hovered_view(cmds, omui, widgets, wrap, *cursor) if ctx else None
                if hovered is None or paint_hotkey_conflict(cmds, self.key):
                    return None
                panel, view, widget, pixel = hovered
                if receiver is None:
                    return ctx, panel, view, pixel
                if receiver == widget.window():
                    receiver = focus
                if not isinstance(receiver, widgets.QWidget) or receiver.window() != widget.window():
                    return None
                # Maya can give focus to the model panel's layout instead of its GL widget.
                if (not receiver.inherits("QmayaGLWidget") and receiver != widget
                        and not widget.isAncestorOf(receiver)
                        and receiver.objectName() not in cmds.getPanel(type="modelPanel")):
                    return None
            except (RuntimeError, TypeError):
                return None
            return ctx, panel, view, pixel

        def _sample(self, ctx, panel, view, pixel, *, initial):
            try:
                _pick(cmds, mel, om, oma, ctx, panel, view, pixel, initial=initial)
            except (RuntimeError, ValueError, TypeError):
                # No valid correspondence or the scene changed during the query.
                pass

        def _sample_movement(self):
            if self.held is None or self.key != self.sample_key:
                return
            cursor = _cursor_at(gui, widgets)
            if cursor[0] != self.last_position:
                target = self._target(cursor)
                if target is not None:
                    self.last_position = cursor[0]
                    self._sample(*target, initial=False)
            if self.held is not None and self.key == self.sample_key:
                self.timer.start()

        def eventFilter(self, receiver, event):
            kind = event.type()
            if kind == core.QEvent.ApplicationDeactivate:
                self.held = None
                self.timer.stop()
            if kind not in (core.QEvent.ShortcutOverride, core.QEvent.KeyPress, core.QEvent.KeyRelease):
                return False
            if event.key() == self.held:
                if kind == core.QEvent.KeyRelease and not event.isAutoRepeat():
                    self.held = None
                    self.timer.stop()
                event.accept()
                return True
            if self.held is not None and event.key() in modifier_keys:
                self.sample_key = ""
                self.timer.stop()
            if not self.key or kind == core.QEvent.KeyRelease or event.isAutoRepeat():
                return False
            *modifiers, key = self.key.split("+")
            wanted = core.Qt.NoModifier
            for modifier in modifiers:
                wanted |= modifier_flags[modifier]
            actual_modifiers = event.modifiers()
            if (event.key() != getattr(core.Qt, "Key_" + key)
                    or (actual_modifiers | core.Qt.NoModifier) != (wanted | core.Qt.NoModifier)):
                return False
            cursor = _cursor_at(gui, widgets)
            target = self._target(cursor, receiver)
            if target is None:
                return False
            event.accept()
            if kind == core.QEvent.KeyPress:
                self.held = event.key()
                self.sample_key = self.key
                self.last_position = cursor[0]
                self._sample(*target, initial=True)
                if self.held is not None and self.key == self.sample_key:
                    self.timer.start()
            return True

    return ViewportFilter(app)


def active_key(cmds):
    if cmds.about(batch=True):
        return ""
    app = _qt()[2].QApplication.instance()
    current = getattr(app, _APP_FILTER, None)
    return current.key if current is not None else ""


def refresh():
    from maya import cmds, mel
    from maya.api import OpenMaya as om, OpenMayaAnim as oma, OpenMayaUI as omui

    if cmds.about(batch=True):
        return ""
    enabled, key = read_settings(cmds)
    qt = _qt()
    app = qt[2].QApplication.instance()
    if app is None:
        return ""
    current = getattr(app, _APP_FILTER, None)
    if enabled:
        if current is None:
            current = _event_filter(app, qt, cmds, mel, om, oma, omui)
            app.installEventFilter(current)
            setattr(app, _APP_FILTER, current)
        current.key = key
    elif current is not None:
        current.key = ""
        app.removeEventFilter(current)
        current.deleteLater()
        delattr(app, _APP_FILTER)
    return key if enabled else ""
