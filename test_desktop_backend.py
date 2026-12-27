import contextlib,json,tempfile,threading,unittest
from pathlib import Path
from unittest.mock import patch,Mock
import desktop_backend as d
from core import Store,BridgeError
from demo import DemoMail,DemoWx

CFG=dict(owner_email="test@gmail.com",dot_email="test@unit.dotmail.com")
BIND=dict(owner="demo-owner",bot="demo-bot",token="fake")
class Tests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(dir=".")
        self.base=Path(self.tmp.name)
        self.base.joinpath("config.json").write_text(json.dumps(CFG),encoding="utf8")
        self.events=[]
        self.cancel=threading.Event()
        self.p=patch.object(d,"dpapi",return_value=(str.encode,bytes.decode));self.p.start()
        self.addCleanup(self.p.stop)
        s=Store(self.base/"state.db",str.encode,bytes.decode);s.c.close()
    def tearDown(self):self.tmp.cleanup()
    def run_action(self,name,**kw):
        return d.action(name,emit=lambda k,t:self.events.append((k,t)),ask=kw.pop("ask",lambda k,p:p.get("expected")),cancel=self.cancel,base=self.base,**kw)
    def open(self):return Store(self.base/"state.db",str.encode,bytes.decode)
    def test_snapshot_flags_without_secret(self):
        s=self.open()
        with s.tx():
            s.put("gmail_app_password","never_decrypt")
            s.put("mail_transport","app-password")
            s.put("wx_binding","never_decrypt")
            s.put("enabled","yes")
        s.c.close()
        def decode(b):
            assert b!=b"never_decrypt"
            return b.decode()
        with patch.object(d,"dpapi",return_value=(str.encode,decode)):
            v=d.snapshot(self.base)
        self.assertTrue(v["gmail"] and v["wechat"] and v["enabled"])
    def test_gmail_requires_disabled(self):
        s=self.open()
        with s.tx():s.put("enabled","yes")
        s.c.close()
        with patch("appmail.AppMail") as m:
            with self.assertRaisesRegex(BridgeError,"disable_before_reauth"):self.run_action("gmail",password="synthetic0000000")
            m.assert_not_called()
    def test_gmail_and_local_revoke(self):
        fake="synthetic0000000"
        with patch("appmail.AppMail") as m:self.run_action("gmail",password=fake)
        m.assert_called_once()
        self.assertTrue(d.snapshot(self.base)["gmail"])
        self.assertFalse(any(fake in t for _,t in self.events))
        self.run_action("forget_gmail")
        self.assertFalse(d.snapshot(self.base)["gmail"])
    def test_bind_enable_and_run_cancel(self):
        with patch("weixin.pair",return_value=BIND):self.run_action("pair")
        self.assertTrue(d.snapshot(self.base)["wechat"])
        with patch.object(d,"mailbox") as m:
            with self.assertRaisesRegex(BridgeError,"not_confirmed"):
                self.run_action("enable",ask=lambda k,p:"wrong")
            m.assert_not_called()
            self.run_action("enable")
        self.assertTrue(d.snapshot(self.base)["enabled"])
        wx=Mock()
        def poll(cursor):
            self.cancel.set();return {"get_updates_buf":"next","msgs":[]}
        wx.poll.side_effect=poll
        with patch("weixin.WX",return_value=wx),patch.object(d,"mailbox",return_value=DemoMail()):
            self.run_action("run")
        self.assertEqual(wx.poll.call_count,1)
        self.assertTrue(d.snapshot(self.base)["enabled"])
        self.cancel.clear();self.run_action("forget_wechat")
        self.assertFalse(d.snapshot(self.base)["enabled"])
        self.assertFalse(d.snapshot(self.base)["wechat"])
    def test_other_instance_lock(self):
        with d.exclusive(self.base):
            self.assertTrue(d.snapshot(self.base)["busy_external"])
            with self.assertRaises(BridgeError):self.run_action("disable")
    def test_uncertain_state_preserved(self):
        s=self.open()
        with s.tx():
            s.c.execute("INSERT INTO jobs(rid,dedup,created,phase) VALUES('a','a',0,'mail_sending')")
        s.c.close()
        self.run_action("disable")
        self.assertEqual(d.snapshot(self.base)["counts"],{"mail_unknown":1})

    def test_recent_and_cancel_queued(self):
        import time
        rid="a"*32;s=self.open()
        with s.tx():s.c.execute("INSERT INTO jobs(rid,dedup,created,phase) VALUES(?,?,?,?)",(rid,rid,int(time.time()*1000),"queued"))
        s.c.close()
        rows=d.recent_tasks(self.base,category="pending")
        self.assertEqual(rows[0]["rid"],rid)
        self.assertEqual(set(rows[0]),{"rid","created_ms","phase","mail_ms","reply_ms","return_ms","total_ms","retries","reply_matched","input_kind"})
        self.assertIn(rows[0]["reply_matched"],(None,False))
        self.assertEqual(rows[0]["input_kind"],"unknown")
        self.run_action("cancel_job",rid=rid)
        with self.assertRaises(BridgeError):self.run_action("cancel_job",rid=rid)
        self.assertEqual(d.recent_tasks(self.base,category="closed")[0]["phase"],"cancelled")
    def test_diagnose_no_db_or_lock(self):
        result=dict(smtp=dict(route="direct",status="ok",elapsed_ms=1))
        with patch("local_diagnostics.network_check",return_value=result) as check,patch.object(d,"Store",side_effect=AssertionError("No Store allowed")),patch.object(d,"exclusive",side_effect=AssertionError("No lock allowed")):
            self.run_action("diagnose")
        check.assert_called_once_with(cancel=self.cancel)
        self.assertIn(("diagnostic",result),self.events)
