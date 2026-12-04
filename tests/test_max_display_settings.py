"""Exercise the Max card through discovery, Qt signals and bridge calls."""
import os
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6 import QtWidgets
from ui.plugin_loader import scan


class DisplaySettingsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def test_click_only_and_independent_writes(self):
        info = next(p for p in scan(str(ROOT / "plugins")) if p.key == ("max", "display_settings"))
        client = Mock()
        log = Mock()
        card = info.load_factory()(client, log)
        self.addCleanup(card.close)
        client.call.return_value = {"ok": False, "error": "offline"}

        def finish():
            deadline = time.monotonic() + 3
            while card._task is not None and time.monotonic() < deadline:
                self.app.processEvents()
                time.sleep(.001)
            self.assertIsNone(card._task)

        card.show()
        self.app.processEvents()
        self.assertEqual([box.text() for box in card.findChildren(QtWidgets.QCheckBox)],
                         ["黑色布线", "线框使用对象颜色", "明暗处理使用对象颜色",
                          "隐藏骨骼", "顶点颜色", "明暗处理", "DX 模式"])
        self.assertTrue(all(box.isEnabled() and not box.isChecked() for box in card.checks.values()))
        client.call.assert_not_called()
        client.call.return_value = {"ok": True, "data": {}}
        for key, box in card.checks.items():
            for enabled in (True, False):
                before = client.call.call_count
                box.click()
                finish()
                self.assertEqual(client.call.call_count, before + 1)
                self.assertTrue(all(item.isEnabled() for item in card.checks.values()))
                self.assertEqual(box.isChecked(), enabled)
                client.call.assert_called_with("display_settings_max", timeout=3, connect_timeout=1,
                                               option=key, enabled=enabled)
        client.call.return_value = {"ok": True, "data": {"error": "DX mode unavailable"}}
        card.checks["dx_mode"].click()
        finish()
        self.assertFalse(card.checks["dx_mode"].isChecked())
        log.error.assert_called_once()
        log.reset_mock()
        client.call.return_value = {"ok": False, "error": "offline"}
        card.checks["vertex_shaded"].click()
        finish()
        self.assertFalse(card.checks["vertex_shaded"].isChecked())
        log.error.assert_called_once()


if __name__ == "__main__":
    unittest.main()
