
"""Offline worker tests with signed synthetic assets and isolated home directories."""
import contextlib
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch, Mock

import desktop_boot as boot
import update_engine as u
import update_manager as m
from test_updates import Fake, TEST_KEY
from release_identity import pub


@unittest.skipUnless(os.name=="nt","Windows ABI guard")
class HandoffTests(unittest.TestCase):
    def setUp(self):
        d=tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.home=Path(d.name).resolve()
        self.h=self.home
        for p in (patch.object(u,"BASE_VERSION","0.13.0"),
                  patch.object(u,"PUBLISHER_KEY",pub(TEST_KEY)),
                  patch.object(boot,"HOME",self.home),
                  patch.object(boot,"probe",return_value=True)):
            p.start();self.addCleanup(p.stop)
        self.fake=Fake(self.home,"0.14.0")
        self.assertEqual(m.download_verified(self.home,self.fake),("pending","0.14.0"))
        self.a=u.meta(u.inspect_release(self.fake))
        u.set_policy(self.home,True)
    def queue(self,phase):
        s=self.home/"private-state";s.mkdir(exist_ok=True)
        self.db=s/"state.db"
        with contextlib.closing(sqlite3.connect(self.db)) as c:
            c.executescript("CREATE TABLE IF NOT EXISTS jobs(phase TEXT);DELETE FROM jobs;"
                            "CREATE TABLE IF NOT EXISTS state(cursor TEXT);DELETE FROM state;"
                            "INSERT INTO state VALUES('synthetic cursor');")
            c.execute("INSERT INTO jobs VALUES(?)",(phase,));c.commit()
        return self.db.read_bytes()
    def spawn(self,resume=True):
        proc=Mock(pid=os.getpid())
        proc.poll.return_value=None
        def ready(home, token):
            u.put(home/u.CACHE/m.INSTALL_READY,dict(pid=proc.pid,token=token))
            return proc
        with patch.object(m,"_spawn_with_parent_handle",side_effect=ready) as p:
            self.assertTrue(m.spawn_handoff(self.home,resume))
            p.assert_called_once()
        return m._install_record(self.home)
    def worker(self,j, *, wait=True, restart="healthy", fetch=None):
        with patch.object(m,"_wait_parent",return_value=wait), \
             patch.object(m,"official_get",return_value=fetch or self.fake), \
             patch.object(m,"_restart",return_value=restart) as r:
            code=m.handoff_worker(self.home,j["token"],123)
            return code,r
    def test_claim_only_when_opted_in_and_idle(self):
        self.queue("queued")
        with patch.object(m,"_spawn_with_parent_handle") as p:
            self.assertFalse(m.spawn_handoff(self.home,True))
            p.assert_not_called()
        self.queue("mail_unknown")
        u.set_policy(self.home,False)
        self.assertFalse(m.should_attempt(self.home,"0.14.0"))
        u.request_once(self.home)
        self.spawn()
        self.assertFalse(m.should_attempt(self.home,"0.14.0"))
    def test_true_abi_install_preserves_unknown_and_cursor(self):
        old=self.queue("wx_unknown")
        j=self.spawn()
        calls=[]
        def fetch(endpoint,binary=False):
            calls.append(endpoint);return self.fake(endpoint,binary)
        code,r=self.worker(j,fetch=fetch)
        self.assertEqual(code,0)
        self.assertEqual(calls,["","/releases/latest"])
        self.assertEqual(u.current(self.home),self.a)
        self.assertEqual(self.db.read_bytes(),old)
        r.assert_called_once()
        self.assertEqual(r.call_args.args[2],self.a)
    def test_old_gui_lock_refuses_without_network_or_launch(self):
        j=self.spawn()
        fetch=Mock(side_effect=AssertionError("shouldn't fetch"))
        with boot.guard(self.home):
            code,r=self.worker(j,fetch=fetch)
        self.assertEqual(code,3)
        fetch.assert_not_called();r.assert_not_called()
        self.assertFalse(u.current(self.home))
    def test_missing_worker_ready_keeps_gui_open(self):
        proc=Mock(pid=123)
        proc.poll.return_value=2
        with patch.object(m,"_spawn_with_parent_handle",return_value=proc):
            self.assertFalse(m.spawn_handoff(self.home,True))
        self.assertEqual(m._install_record(self.home)["reason"],"worker_start")
        self.assertTrue((self.home/u.CACHE/"pending.json").exists())
    def test_real_inherited_handle_waits_for_parent_exit(self):
        # No relay or production launch: a real parent/child pair uses the
        # actual Windows inherited SYNCHRONIZE handle. The child records when
        # it starts and when the real parent exits.
        parent_code = """
import os,sys,time
from pathlib import Path
from unittest.mock import patch
import update_manager as m
home=Path(sys.argv[1])
child_code = (
    'import sys;from pathlib import Path;'
    'sys.path.insert(0,'+repr(str(Path(m.__file__).resolve().parent))+');'
    'import os,update_manager as m;'
    'h=Path(sys.argv[1]);(h/"ready-marker").write_text(str(os.getpid()));'
    'result=m._wait_parent(int(sys.argv[3]));os.chdir(Path(m.__file__).resolve().parent);'
    '(h/"exit-marker").write_text(str(result))'
)
with patch.object(m,"_HANDOFF_CODE",child_code),patch.object(m,"_pythonw",return_value=Path(sys.executable).with_name("pythonw.exe")):
    p=m._spawn_with_parent_handle(home,"synthetic")
    (home/"launcher-marker").write_text(str(p.pid))
    deadline=time.monotonic()+8
    while not (home/"ready-marker").exists() and time.monotonic()<deadline:
        if p.poll() is not None:raise RuntimeError("child exited early")
        time.sleep(.03)
    assert m._spawned_pid(int((home/"ready-marker").read_text()),p.pid)
    assert not (home/"exit-marker").exists()
"""
        r=subprocess.run([sys.executable,"-E","-B","-c",parent_code,str(self.home)],
                         cwd=Path(m.__file__).resolve().parent,
                         capture_output=True,timeout=12)
        self.assertEqual(r.returncode,0,r.stderr.decode(errors="replace"))
        deadline=time.monotonic()+8
        marker=self.home/"exit-marker"
        while time.monotonic()<deadline:
            if marker.exists() and marker.read_text()=="True":break
            time.sleep(.03)
        self.assertTrue(marker.exists())
        self.assertEqual(marker.read_text(),"True")
        # The venv redirector itself may retain the test CWD until its actual
        # child exits. Wait for that exact launcher to finish normally.
        import win32api,win32event,pywintypes
        launcher=int((self.home/"launcher-marker").read_text())
        try:
            h=win32api.OpenProcess(0x100000,False,launcher)
        except pywintypes.error as e:
            if e.winerror != 87:raise
        else:
            try:self.assertEqual(win32event.WaitForSingleObject(h,8000),0)
            finally:h.Close()
    def test_parent_not_exited_never_launch(self):
        j=self.spawn()
        code,r=self.worker(j,wait=False)
        self.assertEqual(code,3);r.assert_not_called()
        self.assertEqual(m._install_record(self.home)["reason"],"exit_timeout")
    def test_unfinished_job_race_leaves_DB_unchanged(self):
        j=self.spawn();old=self.queue("queued")
        f=Mock(side_effect=AssertionError("shouldn't fetch"))
        _,r=self.worker(j,fetch=f)
        self.assertFalse(u.current(self.home))
        self.assertEqual(self.db.read_bytes(),old)
        f.assert_not_called()
        r.assert_called_once()
        self.assertEqual(r.call_args.args[3],"deferred")
    def test_rate_limit_restarts_old_keeps_verified_zip(self):
        j=self.spawn()
        f=Mock(side_effect=m.FetchError("github_rate_limited",123))
        _,r=self.worker(j,fetch=f)
        self.assertFalse(u.current(self.home))
        self.assertTrue(u.opt_in(self.home))
        self.assertFalse((self.home/u.CACHE/"pending.json").exists())
        self.assertTrue((self.home/u.CACHE/(self.a["digest"]+".zip")).exists())
        self.assertGreater(m.CheckWindow(self.home).remaining(),100)
        self.assertEqual(r.call_args.args[3],"deferred")
    def test_stale_official_candidate_refuses_install(self):
        j=self.spawn()
        f=Fake(self.home,"0.14.1")
        _,r=self.worker(j,fetch=f)
        self.assertFalse(u.current(self.home))
        self.assertFalse(u.opt_in(self.home))
        self.assertFalse((self.home/u.CACHE/"pending.json").exists())
        self.assertEqual(r.call_args.args[3],"failed")
    def test_replacement_crash_rolls_back_only_once(self):
        old=self.queue("done")
        j=self.spawn()
        with patch.object(m,"_wait_parent",return_value=True), \
             patch.object(m,"official_get",return_value=self.fake), \
             patch.object(m,"_restart",side_effect=["crashed","healthy"]) as r:
            m.handoff_worker(self.home,j["token"],123)
        self.assertEqual(r.call_count,2);self.assertFalse(u.current(self.home))
        self.assertFalse(u.opt_in(self.home));self.assertEqual(self.db.read_bytes(),old)
    def test_unverified_live_replacement_is_never_rolled_back(self):
        j=self.spawn()
        _,r=self.worker(j,restart="unverified")
        r.assert_called_once()
        self.assertEqual(u.current(self.home),self.a)
    def test_restart_token_health_bound_to_expected_ptr_and_pid(self):
        j=self.spawn()
        u.activate(self.home,lambda p:True,get=self.fake)
        m._record_install(self.home,j,"restarting",until=time.time()+30,
                          expected=self.a,pid=os.getpid())
        with patch.dict(os.environ,{m.INSTALL_TOKEN:"wrong"}):
            self.assertFalse(m.restart_intent(self.home));m.mark_restart_healthy(self.home,True)
        self.assertFalse(m._restart_health(self.home,j))
        with patch.dict(os.environ,{m.INSTALL_TOKEN:j["token"]}):
            self.assertTrue(m.restart_intent(self.home));m.mark_restart_healthy(self.home,False)
            self.assertFalse(m._restart_health(self.home,j))
            m.mark_restart_healthy(self.home,True)
        self.assertTrue(m._restart_health(self.home,j))
        j["pid"]+=1
        self.assertFalse(m._restart_health(self.home,j))


if __name__=="__main__":
    unittest.main()
