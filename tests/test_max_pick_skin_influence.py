"""Max shortcut ownership, keyset read-back, and modifier normalization."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from max_actions import pick_skin_influence as action
from max_actions._pick_skin_influence_hotkey import key_spec


class MaxSkinShortcutTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        directory = Path(folder.name)
        self.config = directory / 'settings' / 'pick.json'
        self.startup = directory / 'startup' / 'pick.ms'
        self.keyset = directory / 'MaxCustom.hsx'
        self.rt = Mock()
        self.rt.actionMan.getKeyboardFile.return_value = str(self.keyset)
        self.rt.actionMan.numActionTables = 0
        paths = patch.object(action, '_paths', return_value=(str(self.config), str(self.startup)))
        paths.start()
        self.addCleanup(paths.stop)
        runtime_module = patch.dict(sys.modules, {'pymxs': Mock(runtime=self.rt)})
        runtime_module.start()
        self.addCleanup(runtime_module.stop)
        runtime_slot = patch.object(sys, action._RUNTIME, None, create=True)
        runtime_slot.start()
        self.addCleanup(runtime_slot.stop)

        def update(rt, enabled, key):
            router = Mock(key=key, handle=42, conflict_cache=None) if enabled else None
            setattr(sys, action._RUNTIME, router)

        runtime = patch.object(action, '_runtime', side_effect=update)
        runtime.start()
        self.addCleanup(runtime.stop)

    def test_normalize_all_supported_modifiers_and_virtual_keys(self):
        self.assertEqual(key_spec('shift+ALT+Ctrl+f12'), ('Ctrl+Alt+Shift+F12', 0x7b, {16, 17, 18}))
        self.assertEqual(key_spec('s'), ('S', 83, set()))
        self.assertEqual(key_spec('0'), ('0', 48, set()))
        for invalid in ('Win+S', 'S,S', 'Shift+Shift+S', 'F13', '', 'S+'):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                key_spec(invalid)

    def test_stale_keyset_never_configures(self):
        with self.assertRaises(ValueError):
            action.configure(True, 'S', 'A different keyset')
        self.assertFalse(self.config.exists())
        self.assertFalse(self.startup.exists())
        action._runtime.assert_not_called()

    def test_configure_disable_uses_local_key_and_only_removes_own_loader(self):
        data = action.configure(True, 'F8', str(self.keyset))
        self.assertTrue(data['enabled'])
        self.assertEqual(data['keyset_label'], 'MaxCustom')
        self.assertTrue(self.startup.read_bytes().startswith(action._STARTUP_MARKER))
        result = action.configure(False, 'S', str(self.keyset))
        self.assertEqual((result['enabled'], result['key']), (False, 'F8'))
        self.assertFalse(self.startup.exists())
        self.assertTrue(self.config.exists())

    def test_refuses_foreign_startup(self):
        self.startup.parent.mkdir()
        self.startup.write_bytes(b'-- another tool\n')
        with self.assertRaises(ValueError):
            action.configure(True, 'S', str(self.keyset))
        self.assertEqual(self.startup.read_bytes(), b'-- another tool\n')
        self.assertFalse(self.config.exists())
        action._runtime.assert_not_called()

    def test_conflicts_check_only_skin_context_and_display_label(self):
        self.rt.actionMan.numActionTables = 3
        self.rt.actionMan.getActionTable.side_effect = [
            Mock(id=0, contextName='Main UI'), Mock(id=8, contextName='Editable Poly'),
            Mock(id=17, contextName='Skin')]
        self.keyset.write_text(
            '<MaxHotkeyTransformations Description="My shortcuts">'
            '<Assign_Hotkey Shortcut="S" Id="0-10"/>'
            '<Assign_Hotkey Shortcut="S" Id="8-2"/>'
            '<Assign_Hotkey Shortcut="Shift+Ctrl+S" Id="17-1"/>'
            '</MaxHotkeyTransformations>', encoding='utf-8')
        self.assertEqual(action._skin_conflict(self.rt, str(self.keyset), 'S'), '')
        self.rt.actionMan.getActionTable.side_effect = [
            Mock(id=0, contextName='Main UI'), Mock(id=8, contextName='Editable Poly'),
            Mock(id=17, contextName='Skin')]
        self.assertIn('Ctrl+Shift+S', action._skin_conflict(self.rt, str(self.keyset), 'Ctrl+Shift+S'))
        self.assertEqual(action.status()['keyset_label'], 'My shortcuts')


if __name__ == '__main__':
    unittest.main()
