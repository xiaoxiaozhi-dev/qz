"""Max card direct-send routing and the strict receiver contract."""
import os
from pathlib import Path
import sys
import shutil
import unittest
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6 import QtWidgets
from plugins.max.skin_weights.transfer import format_send, send_weights
from ui.plugin_loader import scan


class MaxSkinSendTests(unittest.TestCase):
    def test_target_identity_and_single_write(self):
        for destination in ("maya", "blender"):
            with self.subTest(destination=destination):
                requests = []
                original = {"mesh": 17, "skin": 23}
                source = {"mesh": "source", "name": "source", "vertices": 3, "skinning_method": 0}
                original["name"] = "source"

                def target_call(action, **params):
                    requests.append(action)
                    if action == "skin_weights_target_transfer":
                        self.assertEqual(params["timeout"], 605 if destination == "blender" else 30)
                        self.assertEqual(params["source"], {"name": "source", "vertices": 3})
                        self.assertEqual(params.get("follow_source_skinning"), True if destination == "maya" else None)
                        return {"ok": True, "data": original}
                    self.assertEqual(action, "skin_weights_receive_transfer")
                    self.assertEqual(params["timeout"], 605)
                    self.assertEqual(params["target"], original)
                    self.assertEqual(params["source"], source)
                    self.assertEqual((Path(params["directory"]) / "mesh-0.weights").read_bytes(), b"weights")
                    self.addCleanup(shutil.rmtree, params["directory"], ignore_errors=True)
                    exchanged.append(Path(params["directory"]))
                    return {"ok": False, "error": "timeout"}

                def source_call(action, **params):
                    requests.append(action)
                    self.assertEqual(action, "skin_weights_export_direct_max")
                    self.assertEqual((params["timeout"], params["execution_timeout"]), (605, 600))
                    self.assertEqual(params.get("destination"), "maya" if destination == "maya" else None)
                    (Path(params["directory"]) / "mesh-0.weights").write_bytes(b"weights")
                    return {"ok": True, "data": source}

                exchanged = []
                result = send_weights(Mock(connected=True, call=source_call),
                                      Mock(connected=True, call=target_call), "send_" + destination)
                self.assertFalse(result["ok"])
                self.assertIn("再决定是否重发", result["error"])
                self.assertTrue((exchanged[0] / "mesh-0.weights").is_file())
                self.assertEqual(requests, ["skin_weights_export_direct_max", "skin_weights_target_transfer",
                                            "skin_weights_receive_transfer"])

    def test_maya_reports_actual_changes_and_no_op(self):
        data = dict(operation="send_maya", target_shape="|source|sourceShape", vertices=3,
                    skinning_method=2, changed_weight_vertices=0, changed_dq_vertices=0,
                    method_changed=False, created_skin=False, added_bones=0)
        self.assertIn("已与 Max 一致", format_send(dict(ok=True, data=data))[0][1])
        data.update(changed_dq_vertices=1, method_changed=True)
        message = format_send(dict(ok=True, data=data))[0][1]
        self.assertIn("普通权重变化 0 点", message)
        self.assertIn("DQ 权重变化 1 点", message)
        self.assertIn("已切换为融合权重", message)

    def test_buttons_dispatch_independent_directions(self):
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        info = next(p for p in scan(str(ROOT / "plugins")) if p.key == ("max", "skin_weights"))
        card = info.load_factory()(Mock(), Mock())
        self.addCleanup(card.close)
        self.assertEqual([button.text() for button in card.send_buttons.values()],
                         ["发送权重到 Maya", "发送权重到 Blender"])
        card._start = Mock()
        for operation, button in card.send_buttons.items():
            button.click()
            card._start.assert_called_with(operation)
        app.processEvents()


if __name__ == "__main__":
    unittest.main()
