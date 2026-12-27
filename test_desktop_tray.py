"""Tray tests using mock Win32 calls. No desktop window, icon, or network."""
import threading
import unittest
from unittest.mock import Mock, patch
import desktop_tray as mod


@unittest.skipIf(mod.G is None, "requires Windows pywin32 constants")
class TrayTests(unittest.TestCase):
    def setUp(self):
        self.restore = Mock()
        self.quit = Mock()
        self.tray = mod.Tray(self.restore, self.quit)
        self.g = Mock(wraps=mod.G)
        for n in ("NIM_ADD", "NIM_DELETE", "NIF_ICON", "NIF_MESSAGE", "NIF_TIP"):
            setattr(self.g, n, getattr(mod.G, n))
        for name in ("Shell_NotifyIcon", "CreatePopupMenu", "AppendMenu", "SetForegroundWindow",
                     "GetCursorPos", "TrackPopupMenu", "DestroyMenu", "PostMessage", "DestroyWindow",
                     "PostQuitMessage", "DefWindowProc", "RegisterClass", "CreateWindow",
                     "RegisterWindowMessage", "LoadIcon", "PumpMessages", "UnregisterClass", "IsWindow"):
            setattr(self.g, name, Mock())
        self.g.GetCursorPos.return_value = (20, 20)
        self.g.CreatePopupMenu.return_value = 456
        self.g.CreateWindow.return_value = 123
        self.g.IsWindow.return_value = True
        self.g.RegisterWindowMessage.return_value = 12000
        self.p = patch.object(mod, "G", self.g)
        self.p.start()
        self.addCleanup(self.p.stop)

    def test_click_and_menu(self):
        c = mod.C
        self.tray._dispatch(123, c.WM_APP + 1, 1, c.WM_LBUTTONUP)
        self.restore.assert_called_once()
        self.g.TrackPopupMenu.return_value = 101
        self.tray._dispatch(123, c.WM_APP + 1, 1, c.WM_RBUTTONUP)
        self.quit.assert_called_once()
        self.g.DestroyMenu.assert_called_once_with(456)

    def test_restore_after_explorer_restart_failure(self):
        self.tray._taskbar = 12000
        self.tray._data = (123, 1)
        self.tray._icon = True
        self.g.Shell_NotifyIcon.side_effect = RuntimeError
        self.tray._dispatch(123, 12000, 0, 0)
        self.restore.assert_called_once()
        self.assertFalse(self.tray._icon)

    def test_worker_start_stop_removes_only_own_icon(self):
        stop_pump = threading.Event()
        self.g.PumpMessages.side_effect = lambda: stop_pump.wait(5)
        self.g.PostMessage.side_effect = lambda *args: stop_pump.set()
        with patch.object(mod.win32api, "GetModuleHandle", return_value=22):
            self.assertTrue(self.tray.start())
            self.tray.stop()
            self.assertFalse(self.tray._thread.is_alive())
        self.g.Shell_NotifyIcon.assert_any_call(self.g.NIM_DELETE, (123, 1))
        self.assertEqual(self.g.Shell_NotifyIcon.call_count, 2)
        self.g.UnregisterClass.assert_called_once()
        self.quit.assert_not_called()
        self.restore.assert_not_called()

    def test_fail_open(self):
        self.g.Shell_NotifyIcon.side_effect = OSError
        with patch.object(mod.win32api, "GetModuleHandle", return_value=22):
            self.assertFalse(self.tray.start())
        self.assertFalse(self.tray._icon)
        self.g.PumpMessages.assert_not_called()


if __name__ == "__main__":
    unittest.main()
