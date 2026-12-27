"""Small native Windows notification-area helper.  No service or auto-start.

Callbacks run on the tray worker; schedule them onto Tk's event queue.
If Explorer is unavailable, start() returns False: keep the taskbar window.
"""
import threading
import uuid

try:
    import win32api
    import win32con as C
    import win32gui as G
except ImportError:
    win32api = C = G = None


class Tray:
    def __init__(self, on_restore, on_quit):
        self._on_restore = on_restore
        self._on_quit = on_quit
        self._ready = threading.Event()
        self._stopping = threading.Event()
        self._thread = None
        self._hwnd = None
        self._icon = False
        self._taskbar = 0
        self._data = None

    def start(self):
        if G is None:
            return False
        if self._thread is not None:
            return self._ready.is_set() and self._icon and self._thread.is_alive()
        self._thread = threading.Thread(target=self._worker, name="wx-tray", daemon=True)
        self._thread.start()
        if self._ready.wait(3) and self._icon and self._thread.is_alive():
            return True
        self.stop()
        return False

    def available(self):
        # Explorer recreation may have failed after the initial successful start.
        return bool(self._icon and not self._stopping.is_set() and self._thread and self._thread.is_alive())

    def stop(self):
        self._stopping.set()
        hwnd = self._hwnd
        if hwnd is not None:
            try:
                G.PostMessage(hwnd, C.WM_CLOSE, 0, 0)
            except Exception:
                pass
        if self._thread and self._thread != threading.current_thread():
            self._thread.join(0.5)

    def _add(self):
        G.Shell_NotifyIcon(G.NIM_ADD, self._data)
        self._icon = True

    def _remove(self):
        if self._icon:
            try:
                G.Shell_NotifyIcon(G.NIM_DELETE, (self._hwnd, 1))
            except Exception:
                pass
            self._icon = False

    @staticmethod
    def _safe_callback(callback):
        try:
            callback()
        except Exception:
            # Worker must remain responsive even if the primary UI is closing.
            pass

    def _menu(self, hwnd):
        menu = G.CreatePopupMenu()
        try:
            G.AppendMenu(menu, C.MF_STRING, 100, "打开控制面板 (&O)")
            G.AppendMenu(menu, C.MF_SEPARATOR, 0, "")
            G.AppendMenu(menu, C.MF_STRING, 101, "退出 (&X)")
            try:
                G.SetForegroundWindow(hwnd)
            except Exception:
                pass
            x, y = G.GetCursorPos()
            choice = G.TrackPopupMenu(
                menu, C.TPM_RETURNCMD | C.TPM_RIGHTBUTTON, x, y, 0, hwnd, None
            )
            if choice == 100:
                self._safe_callback(self._on_restore)
            elif choice == 101:
                self._safe_callback(self._on_quit)
        finally:
            G.DestroyMenu(menu)
            G.PostMessage(hwnd, C.WM_NULL, 0, 0)

    def _dispatch(self, hwnd, msg, wp, lp):
        if msg == C.WM_APP + 1:
            # Legacy notification callback format (no NIM_SETVERSION).
            if lp in (C.WM_LBUTTONUP, C.WM_LBUTTONDBLCLK):
                self._safe_callback(self._on_restore)
            elif lp == C.WM_RBUTTONUP:
                try:
                    self._menu(hwnd)
                except Exception:
                    self._safe_callback(self._on_restore)
            return 0
        if self._taskbar and msg == self._taskbar:
            # Recreate after Explorer restart. Return to visible UI on failure.
            if not self._stopping.is_set():
                try:
                    self._icon = False
                    self._add()
                except Exception:
                    self._safe_callback(self._on_restore)
            return 0
        if msg == C.WM_CLOSE:
            self._remove()
            G.DestroyWindow(hwnd)
            return 0
        if msg == C.WM_DESTROY:
            self._remove()
            G.PostQuitMessage(0)
            return 0
        return G.DefWindowProc(hwnd, msg, wp, lp)

    def _worker(self):
        instance = None
        name = "WxDotBridgeTray_" + uuid.uuid4().hex
        registered = False
        try:
            instance = win32api.GetModuleHandle(None)
            wc = G.WNDCLASS()
            wc.hInstance = instance
            wc.lpszClassName = name
            wc.lpfnWndProc = self._dispatch
            G.RegisterClass(wc)
            registered = True
            self._taskbar = G.RegisterWindowMessage("TaskbarCreated")
            # Top-level hidden window receives Explorer broadcasts.
            self._hwnd = G.CreateWindow(name, name, 0, 0, 0, 0, 0, 0, 0, instance, None)
            hicon = G.LoadIcon(0, C.IDI_APPLICATION)
            self._data = (
                self._hwnd, 1, G.NIF_ICON | G.NIF_MESSAGE | G.NIF_TIP,
                C.WM_APP + 1, hicon, "小牛马 · 微信消息桥"
            )
            if self._stopping.is_set():
                return
            self._add()
            self._ready.set()
            if not self._stopping.is_set():
                G.PumpMessages()
        except Exception:
            if self._icon and not self._stopping.is_set():
                self._safe_callback(self._on_restore)
        finally:
            self._remove()
            hwnd = self._hwnd
            self._hwnd = None
            if hwnd is not None:
                try:
                    if G.IsWindow(hwnd):
                        G.DestroyWindow(hwnd)
                except Exception:
                    pass
            if registered:
                try:
                    G.UnregisterClass(name, instance)
                except Exception:
                    pass
            self._ready.set()
