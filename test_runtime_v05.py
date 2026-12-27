"""Detached synthetic regression tests for v0.5 stop/pause boundaries."""
import threading,time,unittest,json
from unittest.mock import patch
from bridge import millis
from core import Store,BridgeError
import core
import relay_runtime as runtime
import desktop_backend as backend
from weixin import SessionPaused
import test_desktop_backend as old

class RuntimeV05(unittest.TestCase):
    def test_pause_written_before_mail_close_and_emit_failure(self):
        s=Store(":memory:",str.encode,bytes.decode);self.addCleanup(s.c.close)
        cancelled=threading.Event();poll_entered=threading.Event();pause_release=threading.Event()
        writes=[];closed=[]
        class WX:
            def poll(self,c):
                poll_entered.set();pause_release.wait(.7)
                raise SessionPaused()
        class Mail:
            def close(self):
                self.expected_write=bool(writes);closed.append(self.expected_write)
        def process(*a,**kw):
            self.assertTrue(poll_entered.wait(.7))
            pause_release.set()
            deadline=time.monotonic()+1
            while not kw["stop"]():
                if time.monotonic()>deadline:raise AssertionError("pause didn't stop work")
                time.sleep(.002)
        def record():
            backend.persist_pause(s);writes.append(s.get("wx_pause_until"))
        def emit(k,p):
            if p["gmail"]=="stopped":raise RuntimeError("synthetic UI closed")
        with patch.object(core,"process",side_effect=process):
            with self.assertRaises(SessionPaused):
                runtime.run_relay(s,Mail,WX,{"owner":"demo","bot":"demo"},cancelled,emit,on_pause=record)
        self.assertTrue(closed==[True])
        self.assertEqual(len(writes),1)
        self.assertGreaterEqual(int(writes[0]),millis()+3_599_000)

    def test_late_poll_pause_after_cancel_persists_and_joins(self):
        s=Store(":memory:",str.encode,bytes.decode);self.addCleanup(s.c.close)
        cancel=threading.Event();started=threading.Event();release=threading.Event();completed=threading.Event()
        class WX:
            def poll(self,c):
                started.set();release.wait(.7);completed.set();raise SessionPaused()
        def process(*a,**kw):
            self.assertTrue(started.wait(.7));cancel.set();release.set()
        calls=[]
        def record():
            self.assertTrue(completed.is_set());calls.append(1);backend.persist_pause(s)
        with patch.object(core,"process",side_effect=process):
            with self.assertRaises(SessionPaused):
                runtime.run_relay(s,object,WX,{"owner":"demo","bot":"demo"},cancel,on_pause=record)
        self.assertEqual(calls,[1])
        self.assertFalse(any(t.name=="wx-read-poll" for t in threading.enumerate()))

    def test_pause_never_shortens(self):
        s=Store(":memory:",str.encode,bytes.decode);self.addCleanup(s.c.close)
        future=millis()+9_000_000
        with s.tx():s.put("wx_pause_until",str(future))
        backend.persist_pause(s)
        self.assertEqual(int(s.get("wx_pause_until")),future)

class PairV05(old.Tests):
    def test_pair_pause_preserved_even_when_clear_qr_fails(self):
        def ask(k,p):
            if k=="clear_qr":raise RuntimeError("synthetic dialog closed")
            return p.get("expected")
        with patch("weixin.pair",side_effect=SessionPaused()) as pair:
            with self.assertRaises(SessionPaused):self.run_action("pair",ask=ask)
            s=self.open()
            try:pause=int(s.get("wx_pause_until"))
            finally:s.c.close()
            with self.assertRaisesRegex(BridgeError,"wechat_session_paused_1h"):self.run_action("pair")
            pair.assert_called_once()
        self.run_action("disable")
        self.run_action("forget_wechat")
        s=self.open()
        try:self.assertEqual(int(s.get("wx_pause_until")),pause)
        finally:s.c.close()
