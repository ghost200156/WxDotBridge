"""No actual shortcuts or desktop changes, just local synthetic fixtures."""
import pathlib,tempfile,unittest
from unittest.mock import Mock
from create_shortcut import create_shortcut,ShortcutError
class TestShortcut(unittest.TestCase):
    def test_optional_shortcut_only_launches_gui_and_refuses_override(self):
        with tempfile.TemporaryDirectory(dir=".") as d:
            r=pathlib.Path(d).resolve()
            scripts=r/".venv"/"Scripts";scripts.mkdir(parents=True)
            (scripts/"pythonw.exe").write_bytes(b"synthetic not executable")
            (r/"desktop.py").write_text("# fixture")
            shell=Mock();shortcut=Mock()
            def build(dest):
                shortcut.Save.side_effect=lambda:pathlib.Path(dest).write_bytes(b"synthetic shortcut")
                return shortcut
            shell.CreateShortcut.side_effect=build
            dispatch=Mock(return_value=shell)
            path=create_shortcut(r,dispatch)
            self.assertEqual(path.parent,r)
            self.assertIn("desktop.py",shortcut.Arguments)
            self.assertNotIn("--start-listener",shortcut.Arguments)
            self.assertEqual(shortcut.WorkingDirectory,str(r))
            self.assertEqual(path.read_bytes(),b"synthetic shortcut")
            with self.assertRaises(ShortcutError):create_shortcut(r,dispatch)
            dispatch.assert_called_once()
