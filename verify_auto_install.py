"""Credential-free independent WPF auto-install QA (Windows only).

Runs a real compiled WPF Shell with a production Session and actual Windows
mutex/file locks on a fresh disposable home. Only update transport and the
listener's remote endpoint work are simulated. No real account or live state.
"""
from __future__ import annotations
import contextlib
import ctypes
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import time
import traceback
from unittest.mock import Mock,patch

import native_desktop as nd
import desktop_boot as boot
import update_engine as u

def verify_ui(mode):
    assert mode in ("idle","unknown","busy","tray","disable","active","stop","quit")
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    Shell=nd.load_ui()
    import clr,System
    clr.AddReference("PresentationFramework")
    clr.AddReference("PresentationCore")
    from System.Windows import Application,WindowState,RoutedEventArgs
    from System.Windows.Controls import Button
    from System.Windows.Threading import DispatcherTimer
    from System.Windows.Media import PixelFormats,VisualTreeHelper
    from System.Windows.Media.Imaging import RenderTargetBitmap
    from System.Windows.Interop import WindowInteropHelper

    def offline(*args,**kwargs):
        raise AssertionError("No real network in test")
    with tempfile.TemporaryDirectory(prefix="wxd-auto-test-") as tmp, \
         patch("socket.socket.connect",side_effect=offline), \
         patch("socket.getaddrinfo",side_effect=offline):
        home=Path(tmp).resolve()
        base=home/"private-state"
        base.mkdir()
        config={"owner_email":"fixture@gmail.com","dot_email":"sample@fixture.dotmail.com"}
        (base/"config.json").write_text(json.dumps(config),encoding="utf8")
        with nd.exclusive(base):
            store=nd.backend.Store(base/"state.db",*nd.backend.dpapi())
            # Unknown delivery is final for installation, never retried.
            # A mailed task is NOT final, even if locally idle.
            phase="mailed" if mode=="busy" else "wx_unknown" if mode=="unknown" else "done"
            with store.tx():
                store.c.execute("INSERT INTO jobs(rid,dedup,created,phase) VALUES (?,?,?,?)",
                                ("0"*32,"synthetic",1000,phase))
                store.put("cursor","synthetic-cursor")
                if mode in ("active","stop","quit"):
                    for k,v in (("enabled","yes"),("mail_transport","app-password"),("gmail_app_password","SYNTHETIC"),("wx_binding","SYNTHETIC"),("chat_policy","natural"),("enabled_since","1000")):
                        store.put(k,v)
            store.c.close()
        original=(base/"state.db").read_bytes()
        session=nd.Session(base)
        active_mode=mode in ("active","stop","quit")
        entered=threading.Event()
        release_drain=threading.Event()
        def fake_action(action,*,emit,cancel,base,drain=None,drained=None,**kw):
            assert action=="run" and base==session.base
            with nd.exclusive(base):
                emit("running",True);entered.set()
                while not cancel.wait(.03):
                    if drain.is_set() and release_drain.is_set():
                        drained.set();return
        if active_mode:
            action_patch=patch.object(nd.backend,"action",side_effect=fake_action)
            action_patch.start()
        requested=threading.Event()
        handoffs=[]
        actions=[]
        def handoff(resume_listener=False):
            # Worker handoff is mocked, but queue/lock/desktop gate is real.
            with u.idle(home) as idle:
                assert idle,"GUI tried to hand off busy queue"
            assert not nd.backend.busy(base)
            handoffs.append(bool(resume_listener))
            return True
        session.updates.install_requested=requested.is_set
        session.updates.handoff_if_idle=handoff
        session.updates.begin=Mock()
        get_view=session.updates.view
        def view():
            v=get_view()
            v.update(update_enabled=requested.is_set(),update_pending="0.14.1")
            return v
        session.updates.view=view
        def call_command(action,rid):
            actions.append(str(action))
            return session.command(str(action),str(rid))
        shell=Shell(System.Func[System.String,System.String](session.read),
                    System.Action[System.String,System.String](call_command),False)
        session.window=shell
        failures=[]
        snapshots=[]
        started=time.monotonic()
        ready=False
        requested_at=None
        fallback_close=False
        stop_requested=False
        quit_requested=False
        timer=DispatcherTimer()
        timer.Interval=System.TimeSpan.FromMilliseconds(100)
        def advance(*_):
            nonlocal ready,requested_at,fallback_close,stop_requested,quit_requested
            try:
                assert time.monotonic()-started < 20, ("timeout",mode,actions[-10:])
                surface=shell.FindName("Surface")
                if not ready and surface.ActualWidth>20 and surface.ActualHeight>20:
                    hwnd=WindowInteropHelper(shell).Handle.ToInt64()
                    dpi=ctypes.windll.user32.GetDpiForWindow(ctypes.c_void_p(hwnd))
                    assert dpi>=96
                    # WPF vector/layout renders sharply at both dimensions.
                    for scale in (1,2):
                        bitmap=RenderTargetBitmap(round(surface.ActualWidth*scale),
                                                  round(surface.ActualHeight*scale),
                                                  96*scale,96*scale,PixelFormats.Pbgra32)
                        bitmap.Render(surface)
                        snapshots.append((bitmap.PixelWidth,bitmap.PixelHeight))
                    assert snapshots[1][0]>=2*snapshots[0][0]-1
                    assert snapshots[1][1]>=2*snapshots[0][1]-1
                    print(f"real hwnd dpi={dpi}, 100/200% render sizes={snapshots}",flush=True)
                    if mode=="tray":
                        shell.WindowState=WindowState.Minimized
                    if active_mode:
                        session.command("run")
                        assert entered.wait(2)
                    if mode!="disable":
                        requested.set()
                    ready=True
                    requested_at=time.monotonic()
                    shell.RefreshSoon()
                if ready and active_mode and session.drain.is_set():
                    assert nd.backend.busy(base)
                    assert not handoffs
                    if mode=="active":
                        release_drain.set()
                    elif mode=="stop" and not stop_requested:
                        main=shell.FindName("MainAction")
                        if main.IsEnabled and main.IsVisible:
                            stop_requested=True
                            main.RaiseEvent(RoutedEventArgs(Button.ClickEvent))
                    elif mode=="quit" and not quit_requested:
                        quit_requested=True
                        shell.Dispatcher.BeginInvoke(System.Action(shell.Close))
                if mode=="quit" and quit_requested and shell.OwnedWindows.Count:
                    dialog=shell.OwnedWindows[0]
                    body=dialog.Content.Child.Children
                    buttons=body[body.Count-1].Children
                    buttons[buttons.Count-1].RaiseEvent(RoutedEventArgs(Button.ClickEvent))
                if ready and time.monotonic()-requested_at>3 and mode in ("busy","disable","stop"):
                    if mode=="stop":
                        assert stop_requested and session.cancel.is_set() and not session.active
                        assert not session.drain.is_set()
                    assert not handoffs, (mode,handoffs)
                    assert (base/"state.db").read_bytes()==original
                    fallback_close=True
                    timer.Stop()
                    Application.Current.Shutdown()
            except BaseException:
                failures.append(traceback.format_exc())
                timer.Stop()
                session.cancel.set()
                Application.Current.Shutdown()
        timer.Tick+=advance
        timer.Start()
        # Hold real original bootstrap mutex for the entire window lifetime.
        with boot.guard(home) as held:
            assert held
            with boot.guard(home) as again:assert not again
            try:
                shell.Run(False)
            finally:
                timer.Stop()
                session.cancel.set()
                if session.worker:session.worker.join(5)
                if active_mode:action_patch.stop()
        if failures:raise AssertionError(failures[0])
        assert ready
        assert (base/"state.db").read_bytes()==original
        with boot.guard(home) as released:assert released
        if mode in ("idle","unknown","tray","active"):
            assert handoffs==[mode=="active"], (mode,actions,handoffs)
            assert "prepare_auto_install" in actions and "commit_auto_install" in actions
            assert not fallback_close
        elif mode=="quit":
            assert quit_requested and not handoffs and session.cancel.is_set()
            assert "abort_auto_install" in actions
        else:
            assert fallback_close and not handoffs
        print("PASS",mode,"actual WPF and true mutex release; DB byte identical",flush=True)

if __name__=="__main__":
    verify_ui(sys.argv[1])
