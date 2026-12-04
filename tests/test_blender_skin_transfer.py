"""Blender direct send through the loaded card and its destination contract."""
import os
from pathlib import Path
import runpy
import shutil
import struct
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6 import QtCore, QtTest, QtWidgets

from blender_actions.skin_transfer_maya import _transfer_bones, _transfer_rows
from max_bridge.skin_transfer_names import SceneNames
from ui.plugin_loader import scan


OPERATIONS = runpy.run_path(str(ROOT / "plugins/blender/skin_weights/operations.py"))
SOURCE = dict(mesh="源网格", name="源网格", vertices=3, bone_names=["根骨. 1"])
TARGET = dict(name="Original", token="opaque", identity={"mesh": 5, "rig": 6})


class Bridge:
    connected = True

    def __init__(self, calls, host, *, missing=False, reply=None):
        self.calls, self.host, self.missing, self.reply = calls, host, missing, reply
        self.directory = None

    def call(self, action, **params):
        self.calls.append((self.host, action, params, threading.current_thread()))
        if action == "reload_actions":
            self.missing = False
        elif action == "skin_weights_target_transfer":
            assert params["source"] == {"name": SOURCE["name"], "vertices": SOURCE["vertices"]}
            if self.missing:
                return dict(ok=False, error=f"unknown action: {action}")
            return dict(ok=True, data=TARGET)
        elif action == "skin_weights_receive_transfer":
            assert params["source"] == SOURCE and params["target"] == TARGET
            self.directory = Path(params["directory"])
            assert self.directory.name.startswith("qz-skin-transfer-")
            assert {entry.suffix for entry in self.directory.iterdir()} == {".weights"}
            return self.reply or dict(ok=True, data=dict(name=TARGET["name"], vertices=SOURCE["vertices"]))
        elif action == "skin_weights_blender":
            assert params["op"] == "submit" and params["operation"] == "send_export"
            self.directory = Path(params["directory"])
            if self.reply:
                return dict(ok=True, data=dict(state="failed", error=self.reply))
            (self.directory / "mesh-0.weights").touch()
            return dict(ok=True, data=dict(state="done", data=SOURCE))
        return dict(ok=True)


class BlenderSkinTransferTests(unittest.TestCase):
    def test_directions_and_timeouts(self):
        for host in ("maya", "max"):
            with self.subTest(host=host):
                calls = []
                target = Bridge(calls, host, missing=True)
                result = OPERATIONS["run_send"](Bridge(calls, "blender"), target, f"send_{host}")
                self.assertTrue(result["ok"], result)
                self.assertEqual([action for _, action, _, _ in calls],
                                 ["skin_weights_blender", "skin_weights_target_transfer", "reload_actions",
                                  "skin_weights_target_transfer", "skin_weights_receive_transfer"])
                self.assertEqual(calls[-1][2]["timeout"], 605)
                self.assertEqual(calls[-1][2].get("execution_timeout"), 600 if host == "max" else None)
                self.assertEqual(calls[1][2].get("execution_timeout"), 25 if host == "max" else None)
                self.assertFalse(target.directory.exists())

    def test_stop_before_write_and_no_retry(self):
        calls = []
        blender = Bridge(calls, "blender")
        target = Bridge(calls, "max")
        target.connected = False
        result = OPERATIONS["run_send"](blender, target, "send_max")
        self.assertIn("Max 未连接", result["error"])
        self.assertFalse(calls)
        target.connected = True
        blender.reply = "保留体积"
        result = OPERATIONS["run_send"](blender, target, "send_max")
        self.assertIn("保留体积", result["error"])
        self.assertEqual(calls[-1][1], "skin_weights_blender")
        self.assertFalse(blender.directory.exists())
        for error, retained in (("场景缺少骨骼", False), ("timeout: 已开始", True),
                                ("unknown action: skin_weights_receive_transfer", False)):
            calls.clear()
            blender.reply = None
            target.reply = dict(ok=False, error=error)
            result = OPERATIONS["run_send"](blender, target, "send_max")
            if retained:
                self.addCleanup(shutil.rmtree, target.directory, True)
                self.assertIn("请先确认 Max 权重结果", result["error"])
            self.assertIn(error, result["error"])
            self.assertEqual(len([call for call in calls if call[1] == "skin_weights_receive_transfer"]), 1)
            self.assertEqual(target.directory.exists(), retained)

    def test_real_card_clicks_both_destinations(self):
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        calls, logs = [], []
        plugin = next(info for info in scan(str(ROOT / "plugins")) if info.key == ("blender", "skin_weights"))
        log = SimpleNamespace(info=lambda message: logs.append((message, threading.current_thread())))
        card = plugin.load_factory()(Bridge(calls, "blender"), log)
        self.addCleanup(card.close)
        card.set_dcc_clients({host: Bridge(calls, host) for host in ("maya", "max")})
        card.inf_lab.setText("3")
        card.show()
        app.processEvents()
        self.assertIs(card.send_maya_btn.parent(), card.send_max_btn.parent())
        self.assertLess(card.send_maya_btn.y(), card.send_max_btn.y())
        for name, button in (("Maya", card.send_maya_btn), ("Max", card.send_max_btn)):
            QtTest.QTest.mouseClick(button, QtCore.Qt.LeftButton)
            self.assertFalse(card.check_btn.isEnabled())
            self.assertFalse(card.send_maya_btn.isEnabled())
            self.assertFalse(card.send_max_btn.isEnabled())
            deadline = time.monotonic() + 5
            while not button.isEnabled() and time.monotonic() < deadline:
                app.processEvents()
                time.sleep(.01)
            self.assertTrue(button.isEnabled())
            self.assertIn(f"发送权重到 {name} 完成", logs[-2][0])
            self.assertEqual(card.inf_lab.text(), "3")
        self.assertTrue(all(thread != threading.main_thread() for *_, thread in calls))
        self.assertTrue(all(thread == threading.main_thread() for _, thread in logs))

    def test_reverse_escaping_and_dense_validation(self):
        encoded = "FBXASC230FBXASC160FBXASC185FBXASC233FBXASC170FBXASC168FBXASC046FBXASC0321"
        plain = "根骨. 1"
        for source, target in ((plain, encoded), (encoded, plain)):
            self.assertEqual(_transfer_bones([SimpleNamespace(name=target)], [source]), [target])
        with self.assertRaisesRegex(ValueError, "无法唯一匹配"):
            _transfer_bones([SimpleNamespace(name=name) for name in (encoded, plain)], [plain])
        with self.assertRaisesRegex(ValueError, "同一根"):
            _transfer_bones([SimpleNamespace(name=plain)], [plain, encoded])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "mesh-0.weights"
            path.write_bytes(struct.pack("<4d", .25, .625, 0., 1.))
            groups = _transfer_rows(path, 2, ["A", "B"])
            self.assertEqual({name: dict(group.items()) for name, group in groups.items()},
                             {"A": {.25: [0]}, "B": {.625: [0], 1.: [1]}})
            for row in ((0., 0.), (float("nan"), 1.), (1., 1e-100)):
                path.write_bytes(struct.pack("<2d", *row))
                with self.assertRaises(ValueError):
                    _transfer_rows(path, 1, ["A", "B"])
            with self.assertRaisesRegex(ValueError, "尺寸不匹配"):
                _transfer_rows(path, 2, ["A", "B"])

    def test_model_name_prefers_namespace_and_does_not_guess_numeric_suffix(self):
        models = SceneNames([("rig:Body Mesh", 1), ("Body Mesh", 2), ("Dress.001", 3), ("L-set", 4)])
        self.assertEqual(models.require("|group|rig:BodyFBXASC032Mesh", "模型"), 1)
        self.assertEqual(models.require("BodyFBXASC032Mesh", "模型"), 2)
        self.assertEqual(models.require("LFBXASC045set", "模型"), 4)
        with self.assertRaisesRegex(ValueError, "无法唯一匹配"):
            models.require("other:BodyFBXASC032Mesh", "模型")
        with self.assertRaisesRegex(ValueError, "场景缺少模型"):
            models.require("Dress", "模型")


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(BlenderSkinTransferTests)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    print(f"PASS {result.testsRun - len(result.failures) - len(result.errors)} / {result.testsRun}")
    sys.exit(not result.wasSuccessful())
