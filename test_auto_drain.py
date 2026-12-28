"""Synthetic update-drain tests; no network, local DB or actual updater install."""
import sqlite3
import tempfile
import unittest
import threading
from pathlib import Path
from unittest.mock import Mock, patch
import native_desktop as nd
import relay_runtime as rr

class RelayStore:
    def __init__(self):
        self.c=sqlite3.connect(":memory:")
        self.c.execute("CREATE TABLE jobs(phase TEXT)")
        self.c.executemany("INSERT INTO jobs VALUES(?)",[("mailed",),("mail_unknown",)])
        self.cursor="initial"
        self.ingested=0
    def recover(self):pass
    def get(self,key):return self.cursor
    def ingest(self,*a):
        self.ingested+=1
        self.cursor="new"
        return 1

class UpdateDrainTests(unittest.TestCase):
    def test_finish_existing_jobs_do_not_commit_inflight_poll(self):
        s=RelayStore()
        drain=threading.Event();drained=threading.Event();stop=threading.Event()
        poll_started=threading.Event();return_poll=threading.Event()
        class WX:
            def poll(self,c):
                self_cursor=c
                assert self_cursor=="initial"
                poll_started.set()
                assert return_poll.wait(2)
                return {"get_updates_buf":"new"}
        def process(*args,**kwargs):
            if s.c.execute("SELECT 1 FROM jobs WHERE phase='mailed'").fetchone():
                self.assertTrue(poll_started.wait(2))
                drain.set()
                s.c.execute("UPDATE jobs SET phase='done' WHERE phase='mailed'")
                return_poll.set()
        with patch("core.process",side_effect=process),patch("core.notice_context",return_value=None):
            rr.run_relay(s,object,WX,{"owner":"synthetic","bot":"synthetic"},stop,
                cycle_seconds=.02,poll_gap=.01,drain=drain,drained=drained)
        self.assertTrue(drained.is_set())
        self.assertEqual(s.cursor,"initial")
        self.assertEqual(s.ingested,0)
        self.assertEqual(s.c.execute("SELECT phase FROM jobs ORDER BY rowid").fetchall(),[("done",),("mail_unknown",)])
        s.c.close()

    def test_cancel_drain_resumes_poll_without_touching_unknown(self):
        s=RelayStore()
        drain=threading.Event();drained=threading.Event();stop=threading.Event()
        drain.set()
        class WX:
            def poll(self,c):
                assert c=="initial"
                stop.set()
                return {"get_updates_buf":"new"}
        def process(*args,**kwargs):drain.clear()
        with patch("core.process",side_effect=process),patch("core.notice_context",return_value=None):
            rr.run_relay(s,object,WX,{"owner":"synthetic","bot":"synthetic"},stop,
                cycle_seconds=.02,poll_gap=.01,drain=drain,drained=drained)
        self.assertFalse(drained.is_set())
        self.assertEqual(s.c.execute("SELECT phase FROM jobs ORDER BY rowid").fetchall(),[("mailed",),("mail_unknown",)])
        s.c.close()

    def test_session_claim_and_ui_close_only_after_idle(self):
        with tempfile.TemporaryDirectory() as td, patch.object(nd,"Manager") as cls:
            mgr=cls.return_value;mgr.handoff_if_idle.return_value=True;mgr.install_requested.return_value=True
            session=nd.Session(Path(td)/"private-state")
            s={"busy_external":False,"error":"","counts":{"mailed":1}}
            with patch.object(nd.backend,"snapshot",return_value=s):
                session.command("prepare_auto_install")
                self.assertFalse(session.drain.is_set())
                s["counts"]={"mail_unknown":1};session.command("prepare_auto_install")
                self.assertTrue(session.drain.is_set())
                s["busy_external"]=True
                session.command("commit_auto_install");mgr.handoff_if_idle.assert_not_called()
                s["busy_external"]=False
                session.command("commit_auto_install");mgr.handoff_if_idle.assert_called_once_with(False)
                self.assertTrue(session.install_committed)
    def test_running_drain_never_claims_until_listener_releases_lock(self):
        with tempfile.TemporaryDirectory() as td, patch.object(nd,"Manager") as cls:
            mgr=cls.return_value;mgr.handoff_if_idle.return_value=True;mgr.install_requested.return_value=True
            session=nd.Session(Path(td)/"private-state")
            session.running=True;session.active="run"
            s={"busy_external":True,"error":"","counts":{"mailed":1}}
            with patch.object(nd.backend,"snapshot",return_value=s):
                session.command("prepare_auto_install")
                self.assertTrue(session.drain.is_set())
                session.command("commit_auto_install");mgr.handoff_if_idle.assert_not_called()
                session.running=False;session.active=""
                s["busy_external"]=False;s["counts"]={"wx_unknown":1}
                session.command("commit_auto_install");mgr.handoff_if_idle.assert_called_once_with(True)
    def test_prepare_refused_when_user_operation_active(self):
        with tempfile.TemporaryDirectory() as td,patch.object(nd,"Manager") as cls:
            mgr=cls.return_value;mgr.install_requested.return_value=True
            session=nd.Session(Path(td)/"private-state")
            session.active="oauth"
            with patch.object(nd.backend,"snapshot",return_value={"busy_external":True,"counts":{}}):
                session.command("prepare_auto_install")
                self.assertFalse(session.drain.is_set());mgr.handoff_if_idle.assert_not_called()
    def test_optout_cancels_drain_and_lets_existing_listener_continue(self):
        with tempfile.TemporaryDirectory() as td,patch.object(nd,"Manager") as cls:
            mgr=cls.return_value;mgr.install_requested.return_value=True
            session=nd.Session(Path(td)/"private-state")
            session.active="run";session.running=True
            s={"busy_external":True,"counts":{"mailed":1}}
            with patch.object(nd.backend,"snapshot",return_value=s):
                session.command("prepare_auto_install")
                mgr.install_requested.return_value=False
                session.install_state(s)
                self.assertFalse(session.drain.is_set())
                self.assertFalse(session.cancel.is_set())
                mgr.handoff_if_idle.assert_not_called()

    def test_user_quit_clears_drain_before_stop_no_relaunch(self):
        with tempfile.TemporaryDirectory() as td,patch.object(nd,"Manager") as cls:
            mgr=cls.return_value;mgr.install_requested.return_value=True
            session=nd.Session(Path(td)/"private-state")
            session.active="run";session.running=True
            s={"busy_external":True,"counts":{"mailed":1}}
            with patch.object(nd.backend,"snapshot",return_value=s):
                session.command("prepare_auto_install")
                session.command("abort_auto_install")
                session.command("stop")
                self.assertTrue(session.cancel.is_set())
                self.assertFalse(session.drain.is_set())
                self.assertFalse(session.install_resume or session.resume_after_drain)
                session.active="";session.running=False
                s["counts"]={};s["busy_external"]=False
                session.command("commit_auto_install")
                mgr.handoff_if_idle.assert_not_called()

    def test_user_stop_during_drain_prevents_listener_resume(self):
        with tempfile.TemporaryDirectory() as td,patch.object(nd,"Manager") as cls:
            mgr=cls.return_value;mgr.install_requested.return_value=True
            mgr.handoff_if_idle.return_value=True
            session=nd.Session(Path(td)/"private-state")
            session.running=True;session.active="run"
            s={"busy_external":True,"counts":{"mailed":1}}
            with patch.object(nd.backend,"snapshot",return_value=s):
                session.command("prepare_auto_install")
                session.drained.set()
                session.command("stop")
                self.assertFalse(session.install_resume or session.resume_after_drain)
                self.assertTrue(session.cancel.is_set())
                session.running=False;session.active=""
                s["busy_external"]=False;s["counts"]={}
                # Later auto-install can run when paused, but may not reopen
                # the listener because the explicit user stop wins.
                session.install_retry=0
                session.command("prepare_auto_install")
                session.command("commit_auto_install")
                mgr.handoff_if_idle.assert_called_once_with(False)

    def test_commit_handoff_is_cutoff_for_cancellation(self):
        with tempfile.TemporaryDirectory() as td,patch.object(nd,"Manager") as cls:
            mgr=cls.return_value;mgr.install_requested.return_value=True
            mgr.handoff_if_idle.return_value=True
            session=nd.Session(Path(td)/"private-state")
            with patch.object(nd.backend,"snapshot",return_value={"busy_external":False,"counts":{}}):
                session.command("prepare_auto_install")
                session.command("commit_auto_install")
                session.command("abort_auto_install")
                session.command("stop")
                self.assertTrue(session.install_committed)
                mgr.handoff_if_idle.assert_called_once_with(False)

if __name__=="__main__":unittest.main()
