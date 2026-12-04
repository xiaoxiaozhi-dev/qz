"""Local mirror correspondence and real Qt dispatch."""
from math import dist
import os
from pathlib import Path
from random import Random
import sys
from threading import Event, get_ident
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6 import QtCore, QtTest, QtWidgets

from dcc_bridge import BridgeUnavailable
from maya_actions._local_mirror_match import nearest
from ui.plugin_loader import scan
from ui.plugin_node import NODE_WIDTH, PluginNode


class NearestTests(unittest.TestCase):
    def test_nearest_maps_far_and_tied_targets_with_source_reuse(self):
        mapping, stats = nearest({0: (-1., 0., 0.), 1: (-1., 2., 0.)},
                                 {2: (-81., 0., 0.), 3: (-1., 1., 0.), 4: (-3., 0., 0.)})
        self.assertEqual(mapping, {2: 0, 3: 0, 4: 0})
        self.assertEqual(stats, dict(reused=2, ties=1, max_distance_cm=80.))

    def test_distance_and_ties_match_exhaustive_search(self):
        rng = Random(418)
        for flat in (False, True):
            source = {i: (0 if flat else rng.randrange(-5, 5),
                          rng.randrange(-5, 5), rng.randrange(-5, 5))
                      for i in reversed(range(100))}
            target = {i: (100 if flat else rng.randrange(-10, 10),
                          rng.randrange(-10, 10), rng.randrange(-10, 10))
                      for i in range(240)}
            want, ties, farthest = {}, 0, 0
            for i, point in target.items():
                ordered = sorted((dist(point, p), j) for j, p in source.items())
                want[i] = ordered[0][1]
                ties += ordered[0][0] == ordered[1][0]
                farthest = max(farthest, ordered[0][0])
            found, report = nearest(source, target)
            self.assertEqual(found, want)
            self.assertEqual(report["ties"], ties)
            self.assertEqual(report["reused"], len(target) - len(set(want.values())))
            self.assertAlmostEqual(report["max_distance_cm"], farthest)


class Client:
    connected = True

    def __init__(self):
        self.calls = []
        self.release = Event()
        self.timeout = False

    def call(self, action, **kwargs):
        self.calls.append((action, kwargs, get_ident()))
        if not self.release.wait(5):
            raise RuntimeError("Test did not release worker")
        if self.timeout:
            raise BridgeUnavailable("等待响应超时", "timeout")
        return dict(ok=True, data=dict(axis=kwargs["axis"], target_vertices=5, source_vertices=3,
                                       changed_vertices=5, reused=2, ties=1, max_distance_cm=.75,
                                       continuous_shells=1, center_vertices=2, centered_vertices=1))


class Log:
    def __init__(self):
        self.info_lines, self.error_lines = [], []

    def info(self, message):
        self.info_lines.append((message, get_ident()))

    def error(self, message):
        self.error_lines.append((message, get_ident()))


class CardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def setUp(self):
        self.client, self.log = Client(), Log()
        info = next(p for p in scan(str(ROOT / "plugins")) if p.key == ("maya", "local_mirror"))
        self.card = info.load_factory()(self.client, self.log)
        self.node = PluginNode(info.name, self.card, dcc=info.dcc)
        self.node.resize(self.node.sizeHint())
        self.node.show()
        self.app.processEvents()

    def tearDown(self):
        self.client.release.set()
        QtCore.QThreadPool.globalInstance().waitForDone(5000)
        self.app.processEvents()
        self.node.close()

    def wait_for_action(self):
        for _ in range(100):
            if self.card.button.isEnabled():
                return
            QtTest.QTest.qWait(10)
        self.fail("Local mirror did not finish")

    def test_card_layout_and_independent_radio_groups(self):
        self.assertTrue(self.card.property("qzPluginContent"))
        self.assertEqual(self.node.title_text, "模型顶点镜像")
        self.assertEqual(self.card.button.text(), "镜像顶点")
        self.assertEqual(self.node.width(), NODE_WIDTH)
        self.assertFalse(self.card.findChildren(QtWidgets.QComboBox))
        (box,) = self.card.findChildren(QtWidgets.QGroupBox)
        self.assertEqual(box.title(), "")
        labels = self.card.findChildren(QtWidgets.QLabel)
        self.assertCountEqual([label.text() for label in labels], ["轴向", "方向", "匹配", " "])
        self.assertFalse(self.card.findChildren(QtWidgets.QDoubleSpinBox))
        groups = self.card.axis, self.card.direction, self.card.mode
        radio_buttons = self.card.findChildren(QtWidgets.QRadioButton)
        self.assertEqual(set(radio_buttons), {button for group in groups for button in group.buttons()})
        self.assertCountEqual([len(group.buttons()) for group in groups], (3, 2, 3))
        for widget in [*labels, *radio_buttons, self.card.center, self.card.button]:
            self.assertIs(widget.parentWidget(), box)
            self.assertTrue(widget.isVisible())
            self.assertTrue(box.rect().contains(widget.geometry()))
        self.assertIsInstance(self.card.center, QtWidgets.QCheckBox)
        form = box.layout().itemAt(0).layout()
        row, role = form.getWidgetPosition(self.card.center)
        self.assertEqual(role, QtWidgets.QFormLayout.ItemRole.FieldRole)
        self.assertEqual(form.itemAt(row, QtWidgets.QFormLayout.ItemRole.LabelRole).widget().text(), " ")
        for group in groups:
            self.assertEqual(self.card.center.x(), group.buttons()[0].x())
        self.assertEqual([group.checkedButton().text() for group in groups],
                         ["X", "+到-", "最近点"])
        self.assertTrue(self.card.center.isChecked())
        self.click_choice(self.card.axis, "Z")
        self.click_choice(self.card.direction, "-到＋")
        self.click_choice(self.card.mode, "UV")
        self.assertEqual([group.checkedButton().text() for group in groups], ["Z", "-到＋", "UV"])
        for group in groups:
            self.assertTrue(group.exclusive())
            buttons = group.buttons()
            self.assertEqual(sum(button.isChecked() for button in buttons), 1)
            for left, right in zip(buttons, buttons[1:]):
                self.assertGreaterEqual(right.x() - left.geometry().right() - 1, 12)

    def click_choice(self, group, text):
        button = next(button for button in group.buttons() if button.text() == text)
        QtTest.QTest.mouseClick(button, QtCore.Qt.LeftButton,
                               pos=QtCore.QPoint(8, button.height() // 2))
        self.assertIs(group.checkedButton(), button)

    def test_card_dispatches_three_modes_asynchronously(self):
        choices = [
            ("X", "+到-", "positive_to_negative", "最近点", "nearest"),
            ("Y", "-到＋", "negative_to_positive", "拓扑", "topology"),
            ("Z", "+到-", "positive_to_negative", "UV", "uv"),
        ]
        for index, (axis, direction_text, direction, mode_text, mode) in enumerate(choices):
            self.click_choice(self.card.axis, axis)
            self.click_choice(self.card.direction, direction_text)
            self.click_choice(self.card.mode, mode_text)
            center = index != 1
            if self.card.center.isChecked() != center:
                QtTest.QTest.mouseClick(self.card.center, QtCore.Qt.LeftButton, pos=QtCore.QPoint(8, 8))
            self.client.release.clear()
            QtTest.QTest.mouseClick(self.card.button, QtCore.Qt.LeftButton)
            self.assertFalse(self.card.button.isEnabled())
            QtTest.QTest.mouseClick(self.card.button, QtCore.Qt.LeftButton)
            self.client.release.set()
            self.wait_for_action()
            self.assertEqual(len(self.client.calls), index + 1)
            action, params, worker = self.client.calls[-1]
            self.assertEqual(action, "local_mirror")
            self.assertEqual(params, dict(axis=axis, direction=direction, mode=mode,
                                          center=center, timeout=300, connect_timeout=2))
            self.assertNotEqual(worker, get_ident())
            message, caller = self.log.info_lines[-1]
            self.assertEqual(caller, get_ident())
            self.assertTrue(message.startswith("[模型顶点镜像] "))
            self.assertIn("移动 5 点", message)
            self.assertIn("0.75 cm", message)
            self.assertIn("识别中线 2 点", message)
            self.assertIn("复用源点的额外目标 2 点", message)
            self.assertRegex(message, r"耗时 \d+\.\d{3} 秒$")

    def test_timeout_is_reported_without_replay(self):
        self.client.timeout = True
        self.client.release.set()
        QtTest.QTest.mouseClick(self.card.button, QtCore.Qt.LeftButton)
        self.wait_for_action()
        self.assertEqual(len(self.client.calls), 1)
        self.assertEqual(len(self.log.error_lines), 1)
        message, caller = self.log.error_lines[0]
        self.assertEqual(caller, get_ident())
        self.assertTrue(message.startswith("[模型顶点镜像] "))
        self.assertIn("Maya 可能仍在执行", message)
        self.assertRegex(message, r"耗时 \d+\.\d{3} 秒$")


if __name__ == "__main__":
    unittest.main()
