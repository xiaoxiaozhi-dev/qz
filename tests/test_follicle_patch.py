"""The standalone Maya card dispatches one action per click and logs its result."""
import os
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6 import QtCore, QtTest, QtWidgets
from dcc_bridge import BridgeUnavailable
from ui.app_style import apply_application_style
from ui.plugin_loader import scan
from ui.plugin_node import NODE_WIDTH, PluginNode


class FolliclePatchCard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        apply_application_style(cls.app)
        cls.info = next(i for i in scan(str(ROOT / "plugins")) if i.key == ("maya", "follicle_patch"))

    def setUp(self):
        self.client, self.log = Mock(), Mock()
        self.card = self.info.load_factory()(self.client, self.log)
        self.node = PluginNode(self.info.name, self.card, dcc="maya")
        self.node.resize(self.node.sizeHint())
        self.node.show()
        self.app.processEvents()
        self.addCleanup(self.node.deleteLater)
        self.addCleanup(self.node.close)

    def click(self, result, **options):
        params = dict(mode="all", axis="normal", reverse=False, size=1.0)
        params.update(options)
        self.client.call.reset_mock()
        self.client.call.return_value = result
        self.card.button.click()
        self.assertFalse(self.card.button.isEnabled())
        self.card.button.click()
        deadline = time.monotonic() + 5
        while self.card._task and time.monotonic() < deadline:
            QtTest.QTest.qWait(5)
        self.assertTrue(self.card.button.isEnabled())
        self.client.call.assert_called_once_with("follicle_patch", timeout=300, connect_timeout=1,
                                                 **params)

    def test_layout_and_defaults(self):
        self.assertEqual(self.info.name, "毛囊面片")
        self.assertLessEqual(self.node.minimumSizeHint().width(), NODE_WIDTH)
        form = self.card.findChild(QtWidgets.QFormLayout)
        self.assertEqual([form.itemAt(i, form.ItemRole.LabelRole).widget().text()
                          for i in range(form.rowCount())], ["方式", "朝向", "大小"])
        self.assertEqual([b.text() for b in self.card.mode.buttons()], ["整体创建", "逐个创建"])
        self.assertEqual([b.text() for b in self.card.axis.buttons()], ["法线", "X", "Y", "Z"])
        self.assertEqual(self.card.reverse.text(), "反向")
        self.assertFalse(self.card.reverse.isChecked())
        self.assertEqual(self.card.findChildren(QtWidgets.QDoubleSpinBox), [self.card.side])
        self.assertEqual(self.card.findChildren(QtWidgets.QLineEdit), [self.card.side.lineEdit()])
        self.assertGreater(self.card.side.minimum(), 0)
        self.assertEqual(self.card.side.singleStep(), 0.1)
        self.assertEqual(self.card.side.value(), 1.0)
        self.assertEqual(self.card.side.x(), self.card.axis.buttons()[0].x())
        self.assertEqual(self.card.side.x(), self.card.mode.buttons()[0].x())
        self.assertEqual(self.card.findChildren(QtWidgets.QPushButton), [self.card.button])
        self.assertEqual(self.card.button.text(), "创建毛囊面片")
        self.click({"ok": True, "data": dict(source_count=5, source_type="component",
                                             mixed=False, follicle="|g|follicle3", count=1)})
        line = self.log.info.call_args.args[0]
        self.assertIn("5 个组件", line)
        self.assertIn("follicle3", line)
        self.log.warn.assert_not_called()

    def test_each_axis_reverse_and_single_side(self):
        self.card.mode.buttons()[1].click()
        self.card.reverse.click()
        self.card.side.selectAll()
        QtTest.QTest.keyClicks(self.card.side, "2.25")
        QtTest.QTest.keyClick(self.card.side, QtCore.Qt.Key_Up)
        for i, axis in enumerate(("normal", "X", "Y", "Z")):
            self.card.axis.buttons()[i].click()
            self.click({"ok": True, "data": dict(source_count=3, source_type="component",
                                                 mixed=False, group="patchGroup", count=3)},
                       mode="each", axis=axis, reverse=True, size=2.35)
            self.assertIn("创建 3 组", self.log.info.call_args.args[0])
            self.assertIn("patchGroup", self.log.info.call_args.args[0])
        self.log.warn.assert_not_called()

    def test_timeout_warns_against_duplicate_creation(self):
        self.client.call.side_effect = BridgeUnavailable("超时", "timeout")
        self.click(None)
        self.assertIn("避免重复创建", self.log.error.call_args.args[0])

    def test_mixed_selection(self):
        self.click({"ok": True, "data": dict(source_count=2, source_type="node",
                                             mixed=True, follicle="|g|follicle1", count=1)})
        self.assertIn("仅使用", self.log.warn.call_args.args[0])
        self.assertIn("2 个节点", self.log.info.call_args.args[0])

    def test_warning(self):
        self.click({"ok": True, "data": {"count": 0, "warning": "请先选择网格的点、边、面"}})
        self.assertIn("请先选择", self.log.warn.call_args.args[0])
        self.log.info.assert_not_called()

    def test_error(self):
        self.click({"ok": False, "error": "Traceback\nRuntimeError: 连接失败\n"})
        line = self.log.error.call_args.args[0]
        self.assertIn("连接失败", line)
        self.assertNotIn("Traceback", line)


if __name__ == "__main__":
    unittest.main()
