"""The Maya card initializes its up axis once and dispatches one creation per click."""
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
        params = dict(mode="all", axis="normal", reverse=False, size=1.0,
                      up_axis="Y", topology=True)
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

    def finish_query(self):
        # Complete the worker before delivering its queued result on the UI thread.
        self.assertTrue(QtCore.QThreadPool.globalInstance().waitForDone(3000))
        self.app.processEvents()
        self.assertIsNone(self.card._axis_task)
        self.assertTrue(self.card.button.isEnabled())

    def test_initialize_on_first_maya_ready_only(self):
        for dcc, state in (("max", "ready"), ("blender", "ready"), ("maya", "offline"),
                           ("maya", "waiting"), ("maya", "busy")):
            self.card.set_bridge_state(dcc, state)
        self.client.call.assert_not_called()
        self.client.call.return_value = {"ok": True, "data": {"up_axis": "Z"}}
        self.card.set_bridge_state("maya", "ready")
        self.card.set_bridge_state("maya", "ready")
        self.assertFalse(self.card.button.isEnabled())
        self.finish_query()
        self.assertEqual(self.card.up_axis.checkedButton().text(), "Z")
        for state in ("busy", "ready", "offline", "ready"):
            self.card.set_bridge_state("maya", state)
        self.finish_query()
        self.client.call.assert_called_once_with("follicle_patch_up_axis", timeout=3, connect_timeout=1)
        self.click({"ok": True, "data": {"warning": "请先选择网格"}}, up_axis="Z")
        self.card.up_axis.buttons()[0].click()
        self.click({"ok": True, "data": {"warning": "请先选择网格"}}, up_axis="X")

    def test_manual_before_first_connection(self):
        self.card.set_bridge_state("maya", "offline")
        self.card.up_axis.buttons()[0].click()
        self.card.set_bridge_state("maya", "ready")
        self.finish_query()
        self.client.call.assert_not_called()
        self.assertEqual(self.card.up_axis.checkedButton().text(), "X")

    def test_clicking_already_selected_y_wins_over_late_z(self):
        self.client.call.return_value = {"ok": True, "data": {"up_axis": "Z"}}
        self.card.set_bridge_state("maya", "ready")
        self.card.up_axis.buttons()[1].click()
        self.assertTrue(self.card.button.isEnabled())
        self.finish_query()
        self.assertEqual(self.card.up_axis.checkedButton().text(), "Y")
        self.client.call.assert_called_once()
        self.log.warn.assert_not_called()

    def test_disconnect_invalidates_queued_axis(self):
        self.client.call.side_effect = [{"ok": True, "data": {"up_axis": a}} for a in "ZY"]
        self.card.set_bridge_state("maya", "ready")
        self.assertTrue(QtCore.QThreadPool.globalInstance().waitForDone(3000))
        self.card.set_bridge_state("maya", "offline")
        self.card.set_bridge_state("maya", "ready")
        self.finish_query()
        self.assertEqual(self.client.call.call_count, 2)
        self.assertEqual(self.card.up_axis.checkedButton().text(), "Y")
        self.log.warn.assert_not_called()

    def test_axis_query_timeout_keeps_manual_controls(self):
        self.client.call.side_effect = BridgeUnavailable("超时", "timeout")
        self.card.set_bridge_state("maya", "ready")
        self.finish_query()
        self.assertEqual(self.card.up_axis.checkedButton().text(), "Y")
        self.assertIn("手动切换", self.log.warn.call_args.args[0])
        self.log.error.assert_not_called()
        self.client.call.side_effect = None
        self.card.up_axis.buttons()[2].click()
        self.click({"ok": True, "data": {"warning": "请先选择网格"}}, up_axis="Z")

    def test_layout_and_defaults(self):
        self.assertEqual(self.info.name, "毛囊面片")
        self.assertLessEqual(self.node.minimumSizeHint().width(), NODE_WIDTH)
        layout = self.card.layout()
        name, patch, secondary = [layout.itemAt(i).widget() for i in range(layout.count())]
        for box in (name, patch, secondary):
            self.assertIsInstance(box, QtWidgets.QGroupBox)
            self.assertEqual(box.title(), "")
        self.assertIs(self.card.name_edit.parent(), name)
        self.assertEqual(name.layout().rowCount(), 1)
        self.assertEqual(name.layout().labelForField(self.card.name_edit).text(), "名称")
        self.assertIs(self.card.button.parent(), patch)
        self.assertIs(self.card.secondary_button.parent(), secondary)
        form = patch.findChild(QtWidgets.QFormLayout)
        self.assertEqual([form.itemAt(i, form.ItemRole.LabelRole).widget().text()
                          for i in range(form.rowCount())], ["方式", "朝向", "向上轴", "拓扑参考", "大小"])
        self.assertEqual([b.text() for b in self.card.mode.buttons()], ["整体创建", "逐个创建"])
        self.assertEqual([b.text() for b in self.card.axis.buttons()], ["法线", "X", "Y", "Z"])
        self.assertEqual([b.text() for b in self.card.up_axis.buttons()], list("XYZ"))
        self.assertEqual(self.card.up_axis.checkedButton().text(), "Y")
        self.assertEqual(self.card.topology.text(), "沿模型布线")
        self.assertTrue(self.card.topology.isChecked())
        self.assertEqual(self.card.reverse.text(), "反向")
        self.assertFalse(self.card.reverse.isChecked())
        self.assertFalse(self.card.findChildren(QtWidgets.QAbstractSpinBox))
        self.assertEqual(self.card.findChildren(QtWidgets.QLineEdit), [self.card.name_edit, self.card.side])
        self.assertEqual(self.card.name_edit.text(), "")
        self.assertEqual(self.card.name_edit.placeholderText(), "留空使用 sec")
        self.assertEqual(self.card.name_edit.mapTo(self.card, QtCore.QPoint()).x(),
                         self.card.side.mapTo(self.card, QtCore.QPoint()).x())
        self.assertEqual(self.card.name_edit.width(), self.card.side.width())
        self.assertEqual(self.card.side.text(), "1")
        self.assertEqual(self.card.side.x(), self.card.axis.buttons()[0].x())
        self.assertEqual(self.card.side.x(), self.card.mode.buttons()[0].x())
        self.assertEqual(self.card.side.x(), self.card.up_axis.buttons()[0].x())
        self.assertEqual(self.card.side.x(), self.card.topology.x())
        self.assertEqual(self.card.findChildren(QtWidgets.QPushButton),
                         [self.card.button, self.card.secondary_button])
        self.assertEqual(self.card.secondary_button.text(), "创建 / 追加次级")
        self.assertEqual(self.card.button.text(), "创建毛囊面片")
        self.click({"ok": True, "data": dict(source_count=5, source_type="component",
                                             mixed=False, follicle="|g|follicle3", count=1)})
        line = self.log.info.call_args.args[0]
        self.assertIn("5 个组件", line)
        self.assertIn("follicle3", line)
        self.log.warn.assert_not_called()

    def test_same_name_and_secondary_share_settings_and_busy_state(self):
        self.card.name_edit.setText("  brow  ")
        self.card.side.setText("0.5")
        self.card.mode.buttons()[1].click()
        buttons = [self.card.button, self.card.secondary_button]
        for op, button in zip(("create", "secondary"), buttons):
            self.client.call.reset_mock()
            data = dict(source_count=2, source_type="component", mixed=False, appended=True,
                        count=2, group="brow_grp")
            if op == "secondary":
                data["secondary_skin"] = "brow_skinCluster"
            self.client.call.return_value = {"ok": True, "data": data}
            button.click()
            for other in buttons:
                self.assertFalse(other.isEnabled())
                other.click()
            self.finish_query()
            self.assertTrue(all(b.isEnabled() for b in buttons))
            self.client.call.assert_called_once_with(
                "follicle_patch", timeout=300, connect_timeout=1, name="brow",
                mode="each", size=.5, axis="normal", up_axis="Y", topology=True, reverse=False,
                **({"operation": op} if op == "secondary" else {}))
            line = self.log.info.call_args.args[0]
            self.assertIn("追加", line)
            self.assertIn("brow_skinCluster" if op == "secondary" else "brow_grp", line)

    def test_name_is_optional_and_retained_across_creations(self):
        self.card.name_edit.setText("  L_brow  ")
        self.click({"ok": True, "data": dict(source_count=1, source_type="component",
                                             mixed=False, follicle="|L_brow_grp|L_brow_follicle", count=1)},
                   name="L_brow")
        self.card.mode.buttons()[1].click()
        self.click({"ok": True, "data": dict(source_count=3, source_type="component",
                                             mixed=False, group="L_brow_grp", appended=True, count=3)},
                   name="L_brow", mode="each")
        self.assertEqual(self.card.name_edit.text().strip(), "L_brow")
        self.card.name_edit.setText("   ")
        self.click({"ok": True, "data": {"warning": "请先选择网格"}}, mode="each")

    def test_up_axis_and_topology_are_independent(self):
        self.card.topology.click()
        self.card.mode.buttons()[1].click()
        for button in self.card.up_axis.buttons():
            button.click()
            self.click({"ok": True, "data": dict(source_count=2, source_type="component",
                                                 mixed=False, group="patchGroup", count=2)},
                       mode="each", up_axis=button.text(), topology=False)

    def test_each_axis_reverse_and_single_side(self):
        self.card.mode.buttons()[1].click()
        self.card.reverse.click()
        self.card.side.selectAll()
        QtTest.QTest.keyClicks(self.card.side, "0.5")
        for i, axis in enumerate(("normal", "X", "Y", "Z")):
            self.card.axis.buttons()[i].click()
            self.click({"ok": True, "data": dict(source_count=3, source_type="component",
                                                 mixed=False, group="patchGroup", count=3)},
                       mode="each", axis=axis, reverse=True, size=0.5)
            self.assertEqual(self.card.side.text(), "0.5")
            self.assertIn("创建 3 组", self.log.info.call_args.args[0])
            self.assertIn("patchGroup", self.log.info.call_args.args[0])
        self.log.warn.assert_not_called()

    def test_bad_size_never_dispatches(self):
        for value in ("", "  ", "abc", "0", "-1", "NaN", "inf", "1000001"):
            self.card.side.setText(value)
            self.card.button.click()
            self.client.call.assert_not_called()
            self.assertIsNone(self.card._task)
            self.assertIn("大小", self.log.warn.call_args.args[0])
        self.card.side.setText("0.125")
        self.click({"ok": True, "data": {"warning": "请先选择网格"}}, size=0.125)

    def test_topology_log_distinguishes_coincidence_from_fallback(self):
        data = dict(source_count=1, source_type="component", mixed=False, count=1,
                    follicle="|g|follicle1")
        for enabled, aligned, angle, expected in [
                (True, 1, 0.00001, "沿模型布线，与世界 Y 轴投影重合"),
                (True, 1, 29.595485, "与世界 Y 轴投影相差 29.6°"),
                (True, 0, None, "无可用的投影边"),
                (False, 0, None, "使用世界 Y 轴投影")]:
            data["orientation"] = dict(up_axis="Y", topology=enabled, aligned=aligned, angle=angle)
            self.card.topology.setChecked(enabled)
            self.click({"ok": True, "data": data}, topology=enabled)
            self.assertIn(expected, self.log.info.call_args.args[0])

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
