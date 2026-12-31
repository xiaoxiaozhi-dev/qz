"""Offscreen controller card, file formats, gallery and workflow tests."""
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6 import QtCore, QtGui, QtTest, QtWidgets as W

from ui.app_style import apply_application_style
from ui.canvas import Canvas
from ui.plugin_loader import scan
from plugins.maya.controller_manager import library, preview


class Log:
    def __init__(self):
        self.messages = []

    def info(self, text):
        self.messages.append(text)

    warn = error = info


class Client:
    def __init__(self):
        self.calls = []

    def call(self, name, operation, **kwargs):
        assert name == "controller_manager"
        self.calls.append((operation, kwargs))
        return {"ok": True, "data": {"count": 1, "name": "Test", "color": {"index": 13},
                                     "shapes": library.read(library.BUILTIN/"04.json")["shapes"]}}


class Controllers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = W.QApplication.instance() or W.QApplication([])
        apply_application_style(cls.app)
        cls.info = next(i for i in scan(str(ROOT/"plugins")) if i.key == ("maya", "controller_manager"))

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.enterContext(patch.dict(os.environ, QZ_DATA_DIR=temp.name))
        self.log, self.client = Log(), Client()
        self.card = self.info.load_factory()(self.client, self.log)
        self.canvas = Canvas(lambda _: self.card)
        self.canvas.resize(780, 830)
        self.canvas.show()
        self.canvas.open_plugin(self.info, 0, 0)
        self.node = self.canvas._proxies[self.info.key]
        self.canvas.centerOn(self.node)
        self.app.processEvents()

    def tearDown(self):
        self.canvas.close()
        self.canvas.deleteLater()
        self.app.sendPostedEvents(None, QtCore.QEvent.DeferredDelete)
        self.app.processEvents()

    def wait(self):
        until = time.monotonic()+5
        while self.card._task is not None and time.monotonic()<until:
            QtTest.QTest.qWait(5)
        self.assertIsNone(self.card._task)
        self.assertTrue(self.card.isEnabled())
        return self.client.calls[-1]

    def click(self, button, op):
        QtTest.QTest.mouseClick(button, QtCore.Qt.LeftButton)
        operation, params = self.wait()
        self.assertEqual(operation, op)
        return params

    def test_layout_and_gallery(self):
        card = self.card
        self.assertFalse(card.findChildren(W.QComboBox))
        self.assertFalse(card.findChildren(W.QTabWidget))
        self.assertEqual(card.gallery.count(), 25)
        self.assertEqual(len(card.findChildren(W.QRadioButton)), 20)
        self.assertTrue(card.ctrl.isChecked())
        self.assertTrue(card.grp.isChecked())
        self.assertFalse(card.offset.isChecked())
        self.assertEqual(card.choice("driver"), "无")
        labels = [card.form.itemAt(i, W.QFormLayout.LabelRole).widget().text() for i in (1, 2)]
        self.assertEqual(labels, ["创建选项", "驱动选项"])
        for buttons in ((card.ctrl, card.grp, card.offset), card.groups["driver"].buttons()):
            self.assertEqual(len({b.y() for b in buttons}), 1)
            for button in buttons:
                self.assertGreaterEqual(button.width(), button.sizeHint().width())
                self.assertTrue(card.rect().contains(button.geometry()))
        self.assertEqual(len(card.swatches), 32)
        self.assertGreaterEqual(min(b.height() for b in card.swatches), 14)
        self.assertEqual(self.client.calls, [])
        rect = lambda n: card.gallery.visualItemRect(card.gallery.item(n))
        self.assertEqual(rect(0).y(), rect(4).y())
        self.assertGreater(rect(5).y(), rect(4).y())
        self.assertGreater(rect(0).width(), 30)
        for doc in card.store.items.values():
            self.assertTrue(preview.polygons(doc))
        self.assertEqual(self.node.widget().content(), card)
        for w in (card.default_btn, card.rgb, card.steps["scale"][1], card.swatches[-1]):
            self.assertTrue(card.rect().contains(QtCore.QRect(w.mapTo(card, QtCore.QPoint()), w.size())))
        card.gallery.scrollToBottom()
        self.assertGreater(card.gallery.verticalScrollBar().value(), 0)

    def test_swatches_fill_each_grid_cell(self):
        for button, rgb in zip(self.card.swatches, library.data.PALETTE):
            image = button.grab().toImage()
            # A grab at fractional DPI can include a partially covered final pixel.
            ratio = image.devicePixelRatio()
            w, h = int(button.width() * ratio), int(button.height() * ratio)
            expected = QtGui.QColor.fromRgbF(*rgb).name()
            # Probe the four straight edges, away from the rounded corners.
            for x, y in ((0, h//2), (w-1, h//2), (w//2, 0), (w//2, h-1), (w//2, h//2)):
                self.assertEqual(image.pixelColor(x, y).name(), expected, button.accessibleName())

    def test_axes_and_actions(self):
        card = self.card
        card.soft.click()
        self.assertFalse(card.radius.isEnabled())
        params = self.click(card.create_btn, "create")
        self.assertTrue(params["soft"])
        self.assertEqual(params["create_options"], {"ctrl": True, "grp": True, "offset": False})
        self.assertEqual(params["driver"], "none")
        self.assertTrue(self.click(card.replace_btn, "replace")["shapes"])
        self.click(card.copy_btn, "capture")
        self.assertEqual(len(self.click(card.paste_btn, "paste")["shapes"]), 6)
        for k, axis in (("scale", "XYZ"), ("offset", "X"), ("rotate", "Z")):
            params = self.click(card.steps[k][0], k)
            self.assertEqual(params["axis"], axis)
            self.assertLess(params["value"], 0)
        card.groups["mirror"].buttons()[1].click()
        card.groups["space"].buttons()[0].click()
        params = self.click(card.mirror_btn, "mirror")
        self.assertEqual((params["axis"], params["space"]), ("Y", "self"))
        self.click(card.merge_btn, "merge")
        card.outliner.click()
        self.assertTrue(self.click(card.swatches[9], "color")["outliner"])
        self.click(card.copy_color_btn, "copy_color")
        self.assertEqual(self.click(card.paste_color_btn, "color")["color"]["index"], 13)
        self.assertEqual(self.click(card.default_btn, "width")["value"], -1)

    def test_group_drivers_without_curve(self):
        card = self.card
        card.ctrl.click()
        card.offset.click()
        self.assertFalse(card.radius.isEnabled() or card.soft.isEnabled())
        card.gallery.setCurrentRow(-1)
        group = card.groups["driver"]
        self.assertTrue(group.exclusive())
        self.assertEqual([b.text() for b in group.buttons()], ["无", "t/r/s", "p/s", "OPM", "child"])
        self.assertEqual(card.offset.text(), "Offset")
        self.assertTrue(all(b.toolTip() for b in group.buttons()))
        self.assertIn("offsetParentMatrix", group.buttons()[3].toolTip())
        for button, mode in zip(group.buttons(), ("none", "prs", "parent_scale", "matrix", "child")):
            self.assertTrue(button.isEnabled())
            button.click()
            params = self.click(card.create_btn, "create")
            self.assertEqual(params["create_options"], {"ctrl": False, "grp": True, "offset": True})
            self.assertEqual(params["driver"], mode)
            self.assertFalse({"shapes", "soft", "radius"}.intersection(params))
            self.assertIn("套组", self.log.messages[-1])
        card.grp.click()
        card.offset.click()
        card.create_btn.click()
        self.assertIn("至少勾选", self.log.messages[-1])
        self.assertEqual(len(self.client.calls), 5)
        card.ctrl.click()
        self.assertTrue(card.radius.isEnabled() and card.soft.isEnabled())
        self.assertEqual(card.choice("driver"), "child")

    def test_width_tenths_and_default(self):
        slider = self.card.width_slider
        self.assertEqual((slider.minimum(), slider.maximum(), slider.singleStep()), (10, 100, 1))
        QtTest.QTest.keyClick(slider, QtCore.Qt.Key_Right)
        self.assertEqual(self.wait()[1]["value"], 1.1)
        self.assertEqual(self.card.width_label.text(), "1.1")
        slider.setSliderDown(True)
        slider.setValue(36)
        self.assertEqual(len(self.client.calls), 1)
        self.assertEqual(self.card.width_label.text(), "3.6")
        slider.setSliderDown(False)
        self.assertEqual(self.wait()[1]["value"], 3.6)
        self.assertEqual(self.click(self.card.default_btn, "width")["value"], -1)
        self.assertEqual(slider.value(), 10)
        self.assertEqual(self.card.width_label.text(), "默认")

    def test_picker_is_single_window_inside_zoomed_canvas(self):
        self.canvas.setGeometry(30, 40, 710, 680)
        self.node.setPos(1740, -1650)
        initial = self.card.custom_color
        for zoom, accept in ((1.15, False), (.72, True)):
            self.canvas.resetTransform()
            self.canvas.scale(zoom, zoom)
            center = self.node.mapToScene(self.node.boundingRect().center())
            self.canvas.centerOn(center if not accept else center + QtCore.QPointF(320, 200))
            self.app.processEvents()
            viewport = self.canvas.viewport()
            before = len(self.canvas.scene().items())
            observed = []

            def inspect():
                dialog = self.app.activeModalWidget()
                if isinstance(dialog, W.QColorDialog):
                    observed.append((dialog.graphicsProxyWidget(), dialog.parentWidget(), dialog.frameGeometry(),
                                     len(self.canvas.scene().items()), dialog.testOption(W.QColorDialog.DontUseNativeDialog)))
                    dialog.setCurrentColor(QtGui.QColor("#336699"))
                    if accept:
                        dialog.accept()
                    else:
                        QtTest.QTest.keyClick(dialog, QtCore.Qt.Key_Escape)
                elif dialog:
                    dialog.reject()

            point = self.node.mapToScene(self.node.subWidgetRect(self.card.rgb).center())
            QtCore.QTimer.singleShot(35, inspect)
            QtTest.QTest.mouseClick(viewport, QtCore.Qt.LeftButton, pos=self.canvas.mapFromScene(point))
            self.assertEqual(len(observed), 1)
            proxy, parent, frame, item_count, qt_picker = observed[0]
            self.assertIsNone(proxy)
            self.assertIs(parent, self.canvas.window())
            self.assertTrue(qt_picker)
            self.assertEqual(item_count, before)
            bounds = QtCore.QRect(viewport.mapToGlobal(QtCore.QPoint()), viewport.size())
            self.assertTrue(bounds.contains(frame), (frame, bounds))
            if not accept:
                expected = viewport.mapToGlobal(self.canvas.mapFromScene(center))
                self.assertLessEqual((frame.center()-expected).manhattanLength(), 4)
                self.assertEqual(self.card.custom_color, initial)
                self.assertFalse(self.client.calls)
            else:
                op, params = self.wait()
                self.assertEqual(op, "color")
                self.assertEqual(len(self.client.calls), 1)
                self.assertTrue(params["color"]["rgb_mode"])
                for actual, expected in zip(params["color"]["rgb"], (.2, .4, .6)):
                    self.assertAlmostEqual(actual, expected, places=5)

    def test_picker_fits_small_viewport(self):
        self.canvas.resize(398, 344)
        self.canvas.centerOn(self.node)
        self.app.processEvents()
        viewport = self.canvas.viewport()
        bounds = QtCore.QRect(viewport.mapToGlobal(QtCore.QPoint()), viewport.size())
        observed = []

        def inspect():
            window = self.app.activeModalWidget()
            picker = window.findChild(W.QColorDialog) if window else None
            scroll = window.findChild(W.QScrollArea) if window else None
            if picker and scroll:
                observed.append((bounds.contains(window.frameGeometry()), picker.isWindow(),
                                 scroll.verticalScrollBar().maximum(), scroll.horizontalScrollBar().maximum()))
                picker.setCurrentColor(QtGui.QColor("#ee4433"))
                picker.accept()
            elif window:
                window.reject()

        QtCore.QTimer.singleShot(30, inspect)
        self.card.rgb.click()
        self.assertEqual(len(observed), 1)
        fits, separate, vertical, horizontal = observed[0]
        self.assertTrue(fits)
        self.assertFalse(separate)
        self.assertGreater(min(vertical, horizontal), 0)
        self.assertEqual(self.wait()[0], "color")
        self.assertEqual(self.card.custom_color.name(), "#ee4433")

    def test_files(self):
        source = self.folder / "球.cs"
        source.write_text('setAttr ".cc" -type "nurbsCurve" 1 2 0 no 3 3 0 1 2 3 1 0 0 1 1 0 0 0 0; error "ignored";',encoding="ascii")
        ctrl = self.folder / "ring.json"
        ctrl.write_text(json.dumps([dict(points=[1,0,0,0,1,0,0,0,1], knot=[0,1,2,3],
                                         degree=1, periodic=True)]))
        bad = self.folder / "bad.json"
        bad.write_text("[null]")
        self.card.import_files([source, ctrl, bad])
        self.assertEqual(len(self.card.store.items), 27)
        self.assertTrue(any("bad.json" in x for x in self.log.messages))
        key = self.card.gallery.key()
        doc = self.card.store.items[key]
        self.assertEqual(doc["shapes"][0]["points"][-1], [1,0,0])
        self.assertEqual(library.Library().items[key], doc)
        self.assertEqual(self.client.calls, [])
        with self.assertRaises(ValueError):
            self.card.store.delete(library.BUILTIN/"01.json")
        path = self.folder/"导出.json"
        with patch.object(W.QFileDialog, "getSaveFileName", return_value=(str(path),"")):
            self.card._export()
        self.assertEqual(library.read(path), doc)
        self.card.store.delete(key)
        self.assertFalse(key.exists())

    def test_save_angle_overwrite(self):
        with patch.object(W.QInputDialog, "getText", return_value=("手腕", True)):
            self.card._save()
            self.wait()
        key = self.card.gallery.key()
        self.assertEqual(library.read(key)["name"], "手腕")
        dialog = preview.AngleDialog(self.card, library.read(key))
        dialog.auto.setChecked(False)
        dialog.spins[2].setValue(36)
        self.card._store(dialog.doc, key)
        self.assertEqual(library.read(key)["preview"]["rotation"][2], 36)
        with patch.object(self.card, "_confirm", return_value=True):
            self.card._save(key)
            self.wait()
        self.assertEqual(len(self.card.store.items), 26)
        self.assertEqual(library.read(key)["preview"]["rotation"][2], 36)

    def test_context_inside_scaled_canvas(self):
        gallery = self.card.gallery
        self.canvas.scale(.85, .85)
        self.app.processEvents()
        local = gallery.visualItemRect(gallery.item(2)).center()
        pos = self.canvas.mapFromScene(self.node.mapToScene(
            QtCore.QPointF(gallery.viewport().mapTo(self.node.widget(), local))))
        event = QtGui.QContextMenuEvent(QtGui.QContextMenuEvent.Mouse, pos, self.canvas.viewport().mapToGlobal(pos))
        def close_menu():
            for widget in W.QApplication.allWidgets():
                if isinstance(widget, W.QMenu):
                    widget.close()
        QtCore.QTimer.singleShot(25, close_menu)
        self.canvas.contextMenuEvent(event)
        self.assertEqual(gallery.currentRow(), 2)

    def test_gallery_wheel_double_click(self):
        gallery = self.card.gallery
        viewport = self.canvas.viewport()
        pos = self.canvas.mapFromScene(self.node.mapToScene(
            QtCore.QPointF(gallery.viewport().mapTo(self.node.widget(), gallery.viewport().rect().center()))))
        initial = self.canvas.transform()
        for modifiers, delta in ((QtCore.Qt.NoModifier, -120), (QtCore.Qt.ControlModifier, 120)):
            event = QtGui.QWheelEvent(QtCore.QPointF(pos), QtCore.QPointF(viewport.mapToGlobal(pos)),
                                      QtCore.QPoint(), QtCore.QPoint(0, delta), QtCore.Qt.NoButton,
                                      modifiers, QtCore.Qt.NoScrollPhase, False)
            self.app.sendEvent(viewport, event)
            self.app.processEvents()
            self.assertEqual(self.canvas.transform(), initial)
            if modifiers == QtCore.Qt.NoModifier:
                self.assertGreater(gallery.verticalScrollBar().value(), 0)
        self.assertEqual(gallery.columns, 4)
        gallery.scrollToTop()
        self.app.processEvents()
        point = gallery.visualItemRect(gallery.item(1)).center()
        QtTest.QTest.mouseClick(gallery.viewport(), QtCore.Qt.LeftButton, pos=point)
        self.assertEqual(self.client.calls, [])
        QtTest.QTest.mouseDClick(gallery.viewport(), QtCore.Qt.LeftButton, pos=point)
        op, params = self.wait()
        self.assertEqual(op, "create")
        self.assertEqual(params["shapes"][0]["form"], "periodic")

    def test_invalid_shapes(self):
        base = library.read(library.BUILTIN / "02.json")["shapes"][0]
        for values in ({"degree": -1}, {"form":"other"}, {"points":[]}, {"knots":[0]*len(base["knots"])},
                       {"weights":[0]}, {"points":[[0,0,float("inf")]]+base["points"][1:]}):
            with self.assertRaises(ValueError):
                library.data.curve(dict(base, **values))


if __name__ == "__main__":
    result = unittest.main(exit=False, verbosity=2).result
    print(f"PASS {result.testsRun-len(result.failures)-len(result.errors)} / {result.testsRun}")
    sys.exit(0 if result.wasSuccessful() else 1)
