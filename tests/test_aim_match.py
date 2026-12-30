"""Offscreen Qz card tests for captures, axis choices and reusable reference points."""
import os
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6 import QtCore, QtGui, QtTest, QtWidgets as W
from dcc_bridge import BridgeUnavailable
from ui.app_style import apply_application_style
from ui.plugin_loader import scan
from ui.plugin_node import NODE_WIDTH, PluginNode


class AimCardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = W.QApplication.instance() or W.QApplication([])
        apply_application_style(cls.app)
        cls.info = next(i for i in scan(str(ROOT/"plugins")) if i.key == ("maya", "aim_match"))

    def setUp(self):
        self.client, self.log = Mock(), Mock()
        self.card = self.info.load_factory()(self.client, self.log)
        self.node = PluginNode(self.info.name, self.card, dcc="maya")
        self.node.resize(self.node.sizeHint())
        self.node.show()
        self.app.processEvents()
        self.addCleanup(self.node.deleteLater)
        self.addCleanup(self.node.close)

    def click(self, button, response, **expected):
        self.client.call.reset_mock()
        self.client.call.return_value = response
        self.assertTrue(button.isEnabled())
        QtTest.QTest.mouseClick(button, QtCore.Qt.LeftButton)
        self.assertFalse(button.isEnabled())
        button.click()
        deadline = time.monotonic() + 5
        while self.card._task is not None and time.monotonic() < deadline:
            QtTest.QTest.qWait(5)
        self.assertIsNone(self.card._task)
        self.client.call.assert_called_once_with("aim_match", timeout=60, connect_timeout=1, **expected)

    def capture(self, slot, point):
        self.click(self.card.pickers[slot], {"ok": True, "data": {"point": point}}, operation="capture")
        self.assertEqual(self.card.pickers[slot].property("qzRole"), "recorded")
        self.assertEqual(self.card.points[slot], point)

    def match(self, aim="X", up_axis="Y", **points):
        self.click(self.card.button, {"ok": True, "data": dict(count=2, changed=1)},
                   operation="apply", aim_axis=aim, up_axis=up_axis, **points)
        self.assertIn("修改 1 个", self.log.info.call_args.args[0])

    def test_form_and_initial_state(self):
        c = self.card
        self.assertEqual(self.info.name, "朝向匹配")
        self.assertLessEqual(self.node.minimumSizeHint().width(), NODE_WIDTH)
        self.assertEqual([c.form.itemAt(i, c.form.ItemRole.LabelRole).widget().text()
                          for i in range(c.form.rowCount())], ["朝向轴", "向上轴", "启用", "拾取"])
        self.assertEqual(c.aim.checkedButton().text(), "X")
        self.assertEqual(c.up.checkedButton().text(), "Y")
        self.assertEqual(c.aim.button(0).x(), c.pickers["position"].x())
        self.assertEqual([b.text() for b in c.pickers.values()], ["位置", "目标", "向上点"])
        for key, box in c.checks.items():
            self.assertFalse(box.isEnabled() or box.isChecked())
            pick = c.pickers[key]
            self.assertLess(box.geometry().bottom(), pick.geometry().top())
            option = W.QStyleOptionButton()
            box.initStyleOption(option)
            tick = box.style().subElementRect(W.QStyle.SE_CheckBoxIndicator, option, box)
            self.assertLessEqual(abs(box.x() + tick.center().x() - pick.geometry().center().x()), 1)
        self.assertFalse(c.button.isEnabled())
        self.assertEqual(c.button.text(), "匹配朝向")
        self.client.call.assert_not_called()

    def test_pick_log_only_rounds_for_display(self):
        points = {"position": [-0.0, 10000000, -2.5], "target": [1e-8, -0.00012, 10],
                  "up": [-1.19209e-07, 0.981386, 2.2169]}
        expected = {"position": "位置 (0, 10000000, -2.5)", "target": "目标 (0, -0.0001, 10)",
                    "up": "向上点 (0, 0.9814, 2.2169)"}
        for slot, point in points.items():
            self.capture(slot, point.copy())
            self.assertEqual(self.log.info.call_args.args[0], "[朝向匹配] 已拾取" + expected[slot])
        self.assertEqual(self.card.points, points)
        self.match(**points)

    def test_all_five_combinations_and_retention(self):
        c = self.card
        p, t, u = [1, 2, 0], [5, 2, 0], [1, 5, 0]
        self.capture("position", p)
        self.match(position=p)
        self.capture("target", t)
        self.match(position=p, target=t)
        c.checks["position"].click()
        self.match(target=t)
        self.capture("up", u)
        self.match(target=t, up=u)
        c.checks["position"].click()
        self.match(position=p, target=t, up=u)
        c.checks["target"].click()
        self.assertFalse(c.checks["up"].isEnabled() or c.checks["up"].isChecked())
        self.assertEqual(c.pickers["up"].palette().color(QtGui.QPalette.Button).name(), "#305692")
        self.match(position=p)
        c.checks["target"].click()
        self.match(position=p, target=t, up=u)
        c.checks["up"].click()
        c.checks["target"].click()
        c.checks["target"].click()
        self.match(position=p, target=t)
        self.assertEqual(c.points, dict(position=p, target=t, up=u))
        self.log.warn.assert_not_called()

    def test_up_first_and_no_enabled_reference(self):
        c = self.card
        self.capture("up", [0, 0, 1])
        self.assertFalse(c.checks["up"].isEnabled() or c.button.isEnabled())
        self.capture("target", [1, 0, 0])
        self.match(target=[1, 0, 0], up=[0, 0, 1])
        c.checks["target"].click()
        self.assertFalse(c.button.isEnabled())
        c.button.click()
        self.client.call.assert_called_once()

    def test_reverse_and_swap_axes(self):
        c = self.card
        self.capture("target", [4, 5, 6])
        c.aim.button(1).click()
        c.aim_reverse.click()
        c.up_reverse.click()
        self.match("-Y", "-X", target=[4, 5, 6])
        c.up.button(1).click()
        c.aim.button(2).click()
        self.match("-Z", "-Y", target=[4, 5, 6])

    def test_failed_picks_keep_previous_point_and_manual_enablement(self):
        c = self.card
        self.capture("position", [1, 1, 1])
        c.checks["position"].click()
        for result in [{"ok": True, "data": {"warning": "选择为空"}},
                       {"ok": True, "data": {"point": [1, 2, float("nan")]}},
                       {"ok": False, "error": "trace\nRuntimeError: 未连接"}]:
            self.click(c.pickers["position"], result, operation="capture")
            self.assertEqual(c.points["position"], [1, 1, 1])
            self.assertFalse(c.checks["position"].isChecked())
        self.capture("position", [0, 0, 0])
        self.match(position=[0, 0, 0])

    def test_match_failure_and_timeout_allow_reuse(self):
        c = self.card
        self.capture("position", [4, 2, 3])
        params = dict(operation="apply", position=[4, 2, 3], aim_axis="X", up_axis="Y")
        self.click(c.button, {"ok": True, "data": {"warning": "通道锁定"}}, **params)
        self.assertIn("通道锁定", self.log.warn.call_args.args[0])
        self.client.call.side_effect = BridgeUnavailable("超时", "timeout")
        self.click(c.button, None, **params)
        self.assertIn("检查场景", self.log.error.call_args.args[0])
        self.client.call.side_effect = None
        self.match(position=[4, 2, 3])


if __name__ == "__main__":
    unittest.main()
