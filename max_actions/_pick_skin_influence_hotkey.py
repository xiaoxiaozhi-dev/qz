# -*- coding: utf-8 -*-
"""Thread-local Max keyboard routing. It never changes native key assignments."""
from __future__ import unicode_literals

import ctypes as C
from ctypes import wintypes as W
import re


_MODIFIERS = (('Ctrl', 0x11), ('Alt', 0x12), ('Shift', 0x10))
_KEY = re.compile(r'^(?:[A-Z0-9]|F(?:[1-9]|1[0-2]))\Z')
_HOOK = getattr(C, 'WINFUNCTYPE', C.CFUNCTYPE)(C.c_ssize_t, C.c_int, W.WPARAM, W.LPARAM)
_DOWN = (0x100, 0x104)
_UP = (0x101, 0x105)
_KEY_MESSAGES = _DOWN + _UP
_TEXT_TYPES = ('QLineEdit', 'QTextEdit', 'QPlainTextEdit', 'QAbstractSpinBox',
               'QKeySequenceEdit', 'QComboBox')
_PICK_INTERVAL_MS = 200
_HUD_DURATION_MS = 1000


def key_spec(value):
    parts = value.split('+')
    names = {name.lower(): (name, vk) for name, vk in _MODIFIERS}
    mods = [part.strip().lower() for part in parts[:-1]]
    key = parts[-1].strip().upper()
    if not _KEY.match(key) or len(mods) != len(set(mods)) or any(m not in names for m in mods):
        raise ValueError('快捷键只支持 A–Z、0–9、F1–F12 和 Ctrl、Alt、Shift 组合')
    chosen = [(name, vk) for name, vk in _MODIFIERS if name.lower() in mods]
    return '+'.join([name for name, _ in chosen] + [key]), (
        ord(key) if len(key) == 1 else 0x6f + int(key[1:])), frozenset(vk for _, vk in chosen)


def _windows():
    api = C.WinDLL('user32', use_last_error=True)
    signatures = (
        ('SetWindowsHookExW', W.HANDLE, (C.c_int, _HOOK, W.HANDLE, W.DWORD)),
        ('UnhookWindowsHookEx', W.BOOL, (W.HANDLE,)),
        ('CallNextHookEx', C.c_ssize_t, (W.HANDLE, C.c_int, W.WPARAM, W.LPARAM)),
        ('GetCursorPos', W.BOOL, (C.POINTER(W.POINT),)),
        ('WindowFromPoint', W.HWND, (W.POINT,)),
        ('ScreenToClient', W.BOOL, (W.HWND, C.POINTER(W.POINT))),
        ('ClientToScreen', W.BOOL, (W.HWND, C.POINTER(W.POINT))),
        ('GetWindowRect', W.BOOL, (W.HWND, C.POINTER(W.RECT))),
        ('SetWindowPos', W.BOOL, (W.HWND, W.HWND, C.c_int, C.c_int, C.c_int, C.c_int, W.UINT)),
        ('GetParent', W.HWND, (W.HWND,)),
        ('GetFocus', W.HWND, ()),
        ('GetActiveWindow', W.HWND, ()),
        ('GetKeyState', C.c_short, (C.c_int,)),
        ('GetClientRect', W.BOOL, (W.HWND, C.POINTER(W.RECT))),
        ('GetWindowThreadProcessId', W.DWORD, (W.HWND, C.POINTER(W.DWORD))),
    )
    for name, result, args in signatures:
        function = getattr(api, name)
        function.restype, function.argtypes = result, args
    return api


class Router(object):
    def __init__(self, rt, qt_core, qt_widgets, geometry, key, report, conflict=None):
        self.rt, self.qt, self.widgets, self.geometry = rt, qt_core, qt_widgets, geometry
        self.api, self.report = _windows(), report
        self.conflict = conflict
        self.main = int(rt.windows.getMAXHWND())
        self._hook_proc = _HOOK(self._message)
        self.handle = None
        self.held = False
        self.checking = False
        self.key, self.vk, self.modifiers = key_spec(key)
        self.pending = None
        self.hold_target = self.last_surface = None
        self.timer = qt_core.QTimer()
        self.timer.setSingleShot(True)
        self.timer.setTimerType(qt_core.Qt.PreciseTimer)
        self.timer.timeout.connect(self._deliver)
        self.hud = None
        self.hud_timer = qt_core.QTimer()
        self.hud_timer.setSingleShot(True)
        self.hud_timer.setTimerType(qt_core.Qt.PreciseTimer)
        self.hud_timer.timeout.connect(self._hide_hud)

    def install(self):
        thread = C.windll.kernel32.GetCurrentThreadId()
        if self.api.GetWindowThreadProcessId(self.main, None) != thread:
            raise RuntimeError('拾取蒙皮影响必须在 Max 主线程加载')
        self.handle = self.api.SetWindowsHookExW(3, self._hook_proc, None, thread)  # WH_GETMESSAGE
        if not self.handle:
            raise C.WinError(C.get_last_error())
        app = self.widgets.QApplication.instance()
        app.aboutToQuit.connect(self.close)
        app.applicationStateChanged.connect(self._application_state)

    def close(self):
        if self.handle:
            if not self.api.UnhookWindowsHookEx(self.handle):
                raise C.WinError(C.get_last_error())
            app = self.widgets.QApplication.instance()
            app.aboutToQuit.disconnect(self.close)
            app.applicationStateChanged.disconnect(self._application_state)
        self.handle = None
        self._cancel()
        if self.hud is not None:
            self.hud.deleteLater()
            self.hud = None

    def _cancel(self):
        self.held = False
        self.timer.stop()
        self.pending = None
        self.hold_target = self.last_surface = None
        self._hide_hud()

    def _application_state(self, state):
        if state != self.qt.Qt.ApplicationActive:
            self._cancel()

    def _pointer(self):
        point = W.POINT()
        return point if self.api.GetCursorPos(C.byref(point)) else None

    def _surface(self):
        if self.api.GetActiveWindow() != self.main:
            return None
        widget = self.widgets.QApplication.focusWidget()
        while widget is not None:
            if any(widget.inherits(name) for name in _TEXT_TYPES):
                return None
            widget = widget.parentWidget()
        focus = self.api.GetFocus()
        if not focus:
            return None
        point = self._pointer()
        if point is None:
            return None
        hit = self.api.WindowFromPoint(point)
        if not hit:
            return None
        views = [(index, int(self.rt.viewport.getHWnd(index=index) or 0))
                 for index in range(1, int(self.rt.viewport.numViews) + 1)]
        if focus != self.main and not any(hwnd and focus in (hwnd, self.api.GetParent(hwnd)) for _, hwnd in views):
            return None
        for index, hwnd in views:
            if hwnd != hit:
                continue
            kind = self.rt.viewport.getType(index=index)
            if not kind or kind == self.rt.name('view_none'):
                return None
            if not self.api.ScreenToClient(hit, C.byref(point)):
                return None
            rect = W.RECT()
            if not self.api.GetClientRect(hit, C.byref(rect)) or not (0 <= point.x < rect.right and 0 <= point.y < rect.bottom):
                return None
            return (index, hit, point.x, point.y)
        return None

    def _message(self, code, removed, address):
        if code >= 0 and removed == 1 and self.handle and not self.checking:
            self.checking = True
            try:
                message = C.cast(address, C.POINTER(W.MSG)).contents
                if (message.message in _KEY_MESSAGES and (message.wParam & 0xffff) == self.vk
                        and self._consume(message.message, message.lParam)):
                    message.message = 0  # WM_NULL, consumed before Max translates accelerators.
            except Exception as exc:
                self.report(exc)
            finally:
                self.checking = False
        return self.api.CallNextHookEx(self.handle, code, removed, address)

    def _consume(self, message, flags):
        if message in _UP:
            consumed, self.held = self.held, False
            self.hold_target = None
            if self.pending is None:
                self.timer.stop()
            return consumed
        if message not in _DOWN:
            return False
        if flags & (1 << 30) and self.held:
            return True
        self.held = False
        if not self._modifiers_match() or flags & (1 << 30):
            return False
        surface = self._surface()
        if surface is None:
            return False
        active = self.geometry.active_skin(self.rt)
        if active is None or (self.conflict is not None and self.conflict(self.key)):
            return False
        self.held = True
        self.pending = (surface, active)
        self.timer.start(0)
        return True

    def _modifiers_match(self):
        return frozenset(vk for _, vk in _MODIFIERS if self.api.GetKeyState(vk) < 0) == self.modifiers

    def _maxplus_view(self, hwnd):
        # Max 2020 exposes a ray routine per viewport through the shipped MaxPlus.
        try:
            import MaxPlus
        except ImportError:
            return None, None
        for view in MaxPlus.ViewportManager.Viewports:
            # The graphics validity flag can be false for a live window on
            # an inactive desktop. Match the native HWND and enabled viewport.
            if int(view.GetHWnd() or 0) == hwnd and view.IsEnabled():
                return MaxPlus, view
        return None, None

    def _ray(self, surface):
        index, hwnd, x, y = surface
        if int(self.rt.viewport.getHWnd(index=index) or 0) != hwnd:
            return None
        if index == int(self.rt.viewport.activeViewport):
            return self.rt.mapScreenToWorldRay(self.rt.Point2(x, y), applyUIScaling=False)
        MaxPlus, view = self._maxplus_view(hwnd)
        if view is None:
            return None
        ray = MaxPlus.Ray()
        view.MapScreenToWorldRay(float(x), float(y), ray)
        origin, direction = ray.GetPoint(), ray.GetDirection()
        return self.rt.ray(self.rt.Point3(origin.X, origin.Y, origin.Z),
                           self.rt.Point3(direction.X, direction.Y, direction.Z))

    def _projector(self, surface, ray):
        index, hwnd, x, y = surface
        rect = W.RECT()
        if not self.api.GetClientRect(hwnd, C.byref(rect)) or min(rect.right, rect.bottom) < 2:
            return None
        step_x = min(32, rect.right - 1 - x) if x < rect.right // 2 else -min(32, x)
        step_y = min(32, rect.bottom - 1 - y) if y < rect.bottom // 2 else -min(32, y)
        # Parallel rays already point along the view normal. Perspective rays
        # need the camera-plane normal, even when the view is panned off-centre.
        normal = tuple(ray.dir)
        if index == int(self.rt.viewport.activeViewport):
            if self.rt.viewport.IsPerspView():
                matrix = self.rt.viewport.getTM()
                normal = (matrix.row1.z, matrix.row2.z, matrix.row3.z)
        else:
            _, view = self._maxplus_view(hwnd)
            if view is None:
                return None
            if view.IsPerspView():
                matrix = view.GetViewMatrix()
                normal = tuple(matrix.GetRow(row).Z for row in range(3))
        ray_x = self._ray((index, hwnd, x + step_x, y))
        ray_y = self._ray((index, hwnd, x, y + step_y))
        if ray_x is None or ray_y is None:
            return None
        project = self.geometry.viewport_projector(ray, ray_x, ray_y, normal, step_x, step_y)

        def in_view(point):
            offset = project(point)
            if offset is not None and 0 <= x + offset[0] < rect.right and 0 <= y + offset[1] < rect.bottom:
                return offset

        return in_view

    def _hide_hud(self):
        self.hud_timer.stop()
        if self.hud is not None:
            self.hud.hide()

    def _hud_destroyed(self):
        self.hud = None
        self.hud_timer.stop()

    def _show_hud(self, surface, name):
        _, hwnd, _, _ = surface
        client, origin = W.RECT(), W.POINT()
        if (not self.api.GetClientRect(hwnd, C.byref(client)) or
                not self.api.ClientToScreen(hwnd, C.byref(origin))):
            return
        qt = self.qt.Qt
        if self.hud is None:
            from max_actions.user_toolbar import _main_window

            flags = qt.Tool | qt.FramelessWindowHint | qt.WindowTransparentForInput | qt.WindowDoesNotAcceptFocus
            self.hud = self.widgets.QLabel(_main_window(), flags)
            self.hud.destroyed.connect(self._hud_destroyed)
            self.hud.setAttribute(qt.WA_ShowWithoutActivating)
            self.hud.setAttribute(qt.WA_TransparentForMouseEvents)
            self.hud.setAttribute(qt.WA_TranslucentBackground)
            self.hud.setFocusPolicy(qt.NoFocus)
            self.hud.setTextFormat(qt.PlainText)
            self.hud.setStyleSheet('color: white; background-color: rgba(25, 25, 25, 215);'
                                   'border-radius: 4px; padding: 4px 10px;')
            font = self.hud.font()
            font.setPointSize(20)
            self.hud.setFont(font)
        label = self.hud
        window = int(label.winId())
        scale = label.devicePixelRatioF()
        label.setText(label.fontMetrics().elidedText(name, qt.ElideMiddle, max(1, int(client.right / scale) - 24)))
        label.adjustSize()
        bounds = W.RECT()
        if not self.api.GetWindowRect(window, C.byref(bounds)):
            return
        x = origin.x + (client.right - (bounds.right - bounds.left)) // 2
        y = origin.y + int(24 * scale)
        if self.api.SetWindowPos(window, None, x, y, 0, 0, 0x0015):  # no size, z-order or activation
            label.show()
            self.hud_timer.start(_HUD_DURATION_MS)

    def _deliver(self):
        pending, self.pending = self.pending, None
        if not self.handle or self.api.GetActiveWindow() != self.main:
            self._cancel()
            return
        try:
            if pending is not None:
                surface, active = pending
                self.hold_target = active if self.held else None
            elif self.held and self.hold_target is not None and self._modifiers_match():
                surface, active = self._surface(), self.hold_target
                if surface is None or (self.conflict is not None and self.conflict(self.key)):
                    self.hold_target = None
                    return
            else:
                return
            if self.geometry.active_skin(self.rt) != active:
                self.hold_target = None
                return
            if pending is not None or surface != self.last_surface:
                self.last_surface = surface
                ray = self._ray(surface)
                if ray is not None:
                    def feedback(influence, changed):
                        if pending is not None or changed:
                            from max_actions.user_scripts import _text

                            name = _text(self.rt.skinOps.GetBoneName(active[1], influence, 1))
                            self._show_hud(surface, name)

                    try:
                        project = self._projector(surface, ray)
                    except (AttributeError, RuntimeError, TypeError, ValueError):
                        project = None  # The existing ray is still valid for surface picking.
                    self.geometry.pick(self.rt, active[0], active[1], ray, project, feedback)
            if self.held and self.hold_target is not None:
                self.timer.start(_PICK_INTERVAL_MS)
        except Exception as exc:
            self.hold_target = None
            self.report(exc)
