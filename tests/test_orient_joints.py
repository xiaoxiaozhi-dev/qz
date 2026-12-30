"""Run the Maya joint orientation card on the real offscreen Qz node."""
import os
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6 import QtCore, QtTest, QtWidgets as W
from dcc_bridge import BridgeUnavailable
from ui.app_style import apply_application_style
from ui.plugin_loader import scan
from ui.plugin_node import NODE_WIDTH, PluginNode


class OrientJointsCardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = W.QApplication.instance() or W.QApplication([])
        apply_application_style(cls.app)
        cls.info = next(i for i in scan(str(ROOT / "plugins")) if i.key == ("maya", "orient_joints"))

    def setUp(self):
        self.client, self.log = Mock(), Mock()
        self.card = self.info.load_factory()(self.client, self.log)
        self.node = PluginNode(self.info.name, self.card, dcc="maya")
        self.node.resize(self.node.sizeHint())
        self.node.show()
        self.app.processEvents()
        self.addCleanup(self.node.deleteLater)
        self.addCleanup(self.node.close)

    def click(self, button, data, **request):
        self.client.call.reset_mock()
        self.client.call.return_value = {"ok": True, "data": data}
        self.assertTrue(button.isEnabled())
        QtTest.QTest.mouseClick(button, QtCore.Qt.LeftButton)
        self.assertFalse(button.isEnabled())
        self.card.button.click()
        deadline = time.monotonic() + 5
        while self.card._task is not None and time.monotonic() < deadline:
            QtTest.QTest.qWait(5)
        self.assertTrue(button.isEnabled())
        self.client.call.assert_called_once_with("orient_joints", timeout=60, connect_timeout=1, **request)

    def test_form_defaults_and_orientation(self):
        c = self.card
        self.assertEqual(self.info.name, "关节轴向")
        self.assertLessEqual(self.node.minimumSizeHint().width(), NODE_WIDTH)
        self.assertEqual([c.form.itemAt(i, c.form.ItemRole.LabelRole).widget().text()
                          for i in range(c.form.rowCount())], ["朝向轴", "向上轴", "世界轴", " ", "末端"])
        for group in (c.aim, c.up, c.world, c.end):
            self.assertEqual(group.button(0).x(), c.auto_up.x())
        self.assertEqual([c.end.button(i).text() for i in range(3)], ["父级", "保持", "世界"])
        self.assertEqual(c.angle.value(), 90)
        self.assertEqual(c.angle.singleStep(), .1)
        self.client.call.assert_not_called()
        self.click(c.button, dict(count=3, changed=2, compensated=5), operation="orient", aim_axis="X",
                   up_axis="Y", world_axis="Z", auto_up=False, end="parent")
        self.assertIn("补偿 5 个", self.log.info.call_args.args[0])

    def test_swap_signed_axes_and_end_choices(self):
        c = self.card
        c.aim.button(1).click()
        self.assertEqual(c.up.checkedId(), 0)
        c.up.button(1).click()
        self.assertEqual(c.aim.checkedId(), 0)
        c.aim.button(2).click()
        c.world.button(0).click()
        for check in (c.aim_reverse, c.up_reverse, c.world_reverse, c.auto_up):
            check.click()
        for i, end in enumerate(("keep", "world"), 1):
            c.end.button(i).click()
            self.click(c.button, dict(count=1, changed=1, compensated=0), operation="orient",
                       aim_axis="-Z", up_axis="-Y", world_axis="-X", auto_up=True, end=end)

    def test_visibility_does_not_send_orientation(self):
        c = self.card
        for button, visible in ((c.show_axes, True), (c.hide_axes, False)):
            self.click(button, dict(count=3, changed=1, visible=visible), operation="display", visible=visible)
            self.assertIn(button.text()[:2], self.log.info.call_args.args[0])

    def test_all_six_local_rotations_use_one_value(self):
        c = self.card
        c.angle.setValue(12.3)
        for axis in "XYZ":
            for sign in (-1, 1):
                degrees = sign * 12.3
                self.click(c.tweaks[axis, sign], dict(count=3, changed=3, compensated=0, axis=axis,
                                                      degrees=degrees), operation="tweak", axis=axis, degrees=degrees)
                self.assertIn(f"{degrees:g}°", self.log.info.call_args.args[0])

    def test_early_exit_and_timeout(self):
        c = self.card
        params = dict(operation="orient", aim_axis="X", up_axis="Y", world_axis="Z", auto_up=False, end="parent")
        self.click(c.button, {"warning": "请选择关节"}, **params)
        self.assertIn("请选择关节", self.log.warn.call_args.args[0])
        self.client.call.side_effect = BridgeUnavailable("超时", "timeout")
        self.click(c.button, {}, **params)
        self.assertIn("检查场景", self.log.error.call_args.args[0])
        self.client.call.side_effect = None
        self.click(c.button, dict(count=1, changed=0, compensated=0, roots_kept=1), **params)
        self.assertIn("保持原朝向", self.log.info.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
