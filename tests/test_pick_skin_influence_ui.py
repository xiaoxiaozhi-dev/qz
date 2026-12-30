"""Exercise the shared shortcut settings card with a controllable bridge."""

import os
from pathlib import Path
import sys
from threading import Event
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6 import QtCore, QtGui, QtTest, QtWidgets

from ui.pick_skin_influence import create_widget
from ui.plugin_node import NODE_WIDTH, PluginNode


class Bridge:
    def __init__(self):
        self.binding = {"enabled": False, "key": "S", "keyset": "Artists"}
        self.requests = []
        self.error = None
        self.release = Event()
        self.release.set()

    def call(self, action, *, connect_timeout, timeout, **parameters):
        self.requests.append((action, parameters))
        if not self.release.wait(5):
            raise RuntimeError("Test did not release the request")
        if action == "pick_skin_influence_configure":
            if self.error or parameters["expected_keyset"] != self.binding["keyset"]:
                return {"ok": False, "error": self.error or "快捷键集已切换"}
            self.binding.update(enabled=parameters["enabled"], key=parameters["key"])
        return {"ok": True, "data": dict(self.binding)}


class Log:
    def __init__(self):
        self.errors = []

    def info(self, message):
        pass

    def error(self, message):
        self.errors.append(message)


class PickSkinInfluenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def setUp(self):
        self.bridge = Bridge()
        self.log = Log()
        self.card = create_widget(self.bridge, self.log, dcc="maya")
        self.node = PluginNode("拾取蒙皮影响", self.card, dcc="maya")
        self.node.setFixedWidth(NODE_WIDTH)
        self.node.show()

    def tearDown(self):
        self.bridge.release.set()
        self.wait_for(lambda: self.card._request is None)
        self.node.close()
        self.node.deleteLater()
        self.app.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)

    def wait_for(self, predicate):
        for _ in range(200):
            if predicate():
                return
            QtTest.QTest.qWait(10)
        self.fail("Timed out waiting for the shortcut card")

    def connect(self):
        self.card.set_bridge_state("maya", "ready")
        self.wait_for(self.card.toggle.isEnabled)

    def test_open_reconnect_and_busy_state(self):
        self.assertFalse(self.card.toggle.isEnabled())
        self.assertEqual(self.card.toggle.checkState(), QtCore.Qt.CheckState.PartiallyChecked)
        self.assertEqual(self.bridge.requests, [])
        self.card.set_bridge_state("max", "ready")
        self.assertEqual(self.bridge.requests, [])
        self.connect()
        self.card.set_bridge_state("maya", "ready")
        self.card.set_bridge_state("maya", "busy")
        self.assertFalse(self.card.toggle.isEnabled())
        self.card.set_bridge_state("maya", "ready")
        self.assertTrue(self.card.toggle.isEnabled())
        self.assertEqual(len(self.bridge.requests), 1)
        self.card.set_bridge_state("maya", "offline")
        self.assertEqual(self.card.toggle.checkState(), QtCore.Qt.CheckState.PartiallyChecked)
        self.connect()
        self.assertEqual(len(self.bridge.requests), 2)

    def test_enable_remap_and_disable(self):
        self.connect()
        self.card.toggle.click()
        self.wait_for(self.card.toggle.isEnabled)
        self.assertTrue(self.card.toggle.isChecked())
        self.card.key_edit.setKeySequence(QtGui.QKeySequence("Ctrl+Alt+S"))
        self.card.key_edit.editingFinished.emit()
        self.wait_for(self.card.key_edit.isEnabled)
        self.card.toggle.click()
        self.wait_for(self.card.toggle.isEnabled)
        self.assertFalse(self.card.toggle.isChecked())
        self.assertEqual(self.bridge.requests[1:], [
            ("pick_skin_influence_configure",
             {"enabled": True, "key": "S", "expected_keyset": "Artists"}),
            ("pick_skin_influence_configure",
             {"enabled": True, "key": "Ctrl+Alt+S", "expected_keyset": "Artists"}),
            ("pick_skin_influence_configure",
             {"enabled": False, "key": "Ctrl+Alt+S", "expected_keyset": "Artists"}),
        ])

    def test_changed_set_refreshes_once_and_keeps_error_visible(self):
        self.connect()
        self.bridge.binding["keyset"] = "Animation"
        self.card.toggle.click()
        self.wait_for(self.card.toggle.isEnabled)
        self.assertFalse(self.card.toggle.isChecked())
        self.assertEqual(self.card.keyset.text(), "Animation")
        self.assertEqual(self.card.status.text(), "快捷键集已切换")
        self.assertEqual(len(self.log.errors), 1)
        self.assertEqual([action for action, _ in self.bridge.requests], [
            "pick_skin_influence_status", "pick_skin_influence_configure",
            "pick_skin_influence_status",
        ])

    def test_busy_bridge_defers_failed_configuration_readback(self):
        self.connect()
        self.bridge.release.clear()
        self.bridge.error = "快捷键已被占用"
        self.card.toggle.click()
        self.card.set_bridge_state("maya", "busy")
        self.bridge.release.set()
        self.wait_for(lambda: self.card._request is None)
        self.assertFalse(self.card.toggle.isEnabled())
        self.assertEqual(len(self.bridge.requests), 2)
        self.connect()
        self.assertEqual(len(self.bridge.requests), 3)
        self.assertEqual(self.card.status.text(), "快捷键已被占用")

    def test_disconnect_discards_inflight_result(self):
        self.bridge.release.clear()
        self.card.set_bridge_state("maya", "ready")
        self.wait_for(lambda: len(self.bridge.requests) == 1)
        self.card.set_bridge_state("maya", "offline")
        self.card.set_bridge_state("maya", "ready")
        self.bridge.release.set()
        self.wait_for(self.card.toggle.isEnabled)
        self.assertEqual(len(self.bridge.requests), 2)

    def test_configured_but_inactive_binding_can_be_removed(self):
        self.bridge.binding.update(configured=True, key="F4", conflict="F4 已被笔刷占用")
        self.connect()
        self.assertTrue(self.card.toggle.isChecked())
        self.assertEqual(self.card.status.text(), "F4 已被笔刷占用")
        self.bridge.binding.pop("configured")
        self.card.toggle.click()
        self.wait_for(self.card.toggle.isEnabled)
        self.assertFalse(self.card.toggle.isChecked())
        self.assertFalse(self.bridge.requests[-1][1]["enabled"])

    def test_disabled_card_accepts_a_real_keystroke_before_enabling(self):
        self.connect()
        self.card.key_edit.setFocus()
        QtTest.QTest.keyClick(self.card.key_edit, QtCore.Qt.Key.Key_F4)
        self.assertEqual(self.card.key_edit.keySequence().toString(), "F4")
        self.assertEqual(len(self.bridge.requests), 1)
        self.card.toggle.click()
        self.wait_for(self.card.toggle.isEnabled)
        self.assertEqual(self.bridge.requests[-1][1]["key"], "F4")
        self.assertLessEqual(self.card.width(), NODE_WIDTH)


if __name__ == "__main__":
    unittest.main()
