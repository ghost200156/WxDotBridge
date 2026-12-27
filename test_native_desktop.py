"""WPF controller tests with only temporary, synthetic local data."""
from pathlib import Path
import json,tempfile,threading,unittest
from unittest.mock import patch,Mock
from core import Store,BridgeError
from bridge import dpapi,exclusive,fingerprint,millis
import native_desktop as nd

CONFIG={"owner_email":"fixture@gmail.com","dot_email":"fixture@unit.dotmail.com"}
BINDING={"owner":"demo-owner","bot":"demo-bot","token":"invalid-example"}
RID="f"*32

class NativeTests(unittest.TestCase):
    def setUp(self):
        root=tempfile.TemporaryDirectory(dir=".")
        self.addCleanup(root.cleanup)
        self.base=Path(root.name).resolve()/"fixture"
        self.client=nd.Session(self.base)
        for target in ("socket.getaddrinfo","socket.socket.connect"):
            block=patch(target,side_effect=AssertionError("offline only"))
            block.start(); self.addCleanup(block.stop)

    def setup_config(self):
        nd.setup(self.base,lambda *_:"\n".join(CONFIG.values()),self.client.cancel)

    def prepare(self):
        self.setup_config()
        s=Store(self.base/"state.db",*dpapi())
        with s.tx():
            s.put("mail_transport","app-password")
            s.put("gmail_app_password","placeholder-not-a-password")
            s.put("wx_binding",json.dumps(BINDING))
        s.activate_natural(fingerprint(CONFIG,BINDING),millis(),enable=True)
        return s

    def invoke(self,name,rid=""):
        self.client.command(name,rid)
        self.client.worker.join(3)
        self.assertFalse(self.client.worker.is_alive())
        return json.loads(self.client.read("all"))

    def test_first_open_and_decline_have_no_side_effects(self):
        self.assertTrue(json.loads(self.client.read("all"))["fresh"])
        self.client.ask=lambda *_:None
        self.invoke("setup")
        self.assertFalse(self.base.exists())
        for fake in ("same@gmail.com\nsame@gmail.com","me@gmail.com\nother@example.org"):
            with self.assertRaises(BridgeError):nd.setup(self.base,lambda *_:fake,self.client.cancel)
        self.assertFalse(self.base.exists())
        self.setup_config()
        with self.assertRaisesRegex(BridgeError,"config_exists"):self.setup_config()

    def test_read_omits_sensitive_values_and_categories_partition(self):
        s=self.prepare()
        with s.tx():
            for i,p in enumerate(nd.backend.PHASES):
                s.c.execute("INSERT INTO jobs(rid,dedup,created,phase,body,ctx) VALUES(?,?,?,?,?,?)",
                    (f"{i:032x}",str(i),millis(),p,"secret-body","secret-context"))
        s.c.close()
        raw=self.client.read("all")
        for hidden in (*CONFIG.values(),*BINDING.values(),"placeholder-not-a-password","secret-body","secret-context"):
            self.assertNotIn(hidden,raw)
        items=[]
        for category in nd.CATEGORIES-{"all"}:
            rows=json.loads(self.client.read(category))["rows"]
            items.extend(r["phase"] for r in rows)
            if category=="review":self.assertIn("wx_accepted_unconfirmed",items)
        self.assertCountEqual(items,nd.backend.PHASES)
        with self.assertRaises(ValueError):self.client.read("x")
        self.assertEqual(self.invoke("gmail")["messages"],[nd.ERRORS["operation_denied"]])

    def test_marker_and_external_lock_block_mutation(self):
        s=self.prepare();s.c.close()
        marker=self.base/"marker";marker.touch()
        with patch.object(nd,"MARKER",marker):
            self.assertTrue(json.loads(self.client.read("all"))["error"])
            with self.assertRaises(BridgeError):nd.check_location(self.base)
        with exclusive(self.base):
            self.assertTrue(self.invoke("disable")["busy"])
        self.assertTrue(json.loads(self.client.read("all"))["enabled"])

    def test_wrong_identity_and_rejected_consent(self):
        s=self.prepare()
        with s.tx():s.put("identity","different")
        s.c.close()
        with patch("relay_runtime.run_relay") as relay:
            self.assertIn("身份",self.invoke("run")["messages"][0])
            relay.assert_not_called()
        self.invoke("disable")
        s=Store(self.base/"state.db",*dpapi())
        with s.tx():s.put("identity",fingerprint(CONFIG,BINDING))
        s.c.close()
        self.client.ask=lambda *_:"incorrect"
        self.assertFalse(self.invoke("enable")["enabled"])

    def test_stop_cannot_cancel_inflight_and_unknown_is_not_replayed(self):
        s=self.prepare()
        with s.tx():
            for rid,phase in [(RID,"queued"),("1"*32,"mail_sending"),("2"*32,"wx_sending")]:
                s.c.execute("INSERT INTO jobs(rid,dedup,created,phase) VALUES(?,?,?,?)",(rid,rid,millis(),phase))
        s.c.close()
        started=threading.Event(); released=threading.Event()
        def poll(cursor):
            started.set();released.wait(2)
            return {"get_updates_buf":"synthetic","msgs":[]}
        wx=Mock();wx.poll.side_effect=poll
        with patch("weixin.WX",return_value=wx),patch.object(nd.backend,"mailbox",return_value=Mock()),patch("core.process"):
            self.client.command("run")
            self.assertTrue(started.wait(2))
            self.client.command("cancel_job",RID)
            self.client.command("stop")
            self.assertTrue(json.loads(self.client.read("all"))["stopping"])
            self.assertTrue(nd.backend.busy(self.base))
            released.set()
            self.client.worker.join(3)
            wx.send.assert_not_called()
        self.assertFalse(nd.backend.busy(self.base))
        self.assertEqual(self.invoke("cancel_job",RID)["counts"],{"cancelled":1,"wx_unknown":1,"mail_unknown":1})
        self.assertEqual(self.invoke("cancel_job","2"*32)["messages"],[nd.ERRORS["job_not_cancellable"]])
        self.assertEqual(self.invoke("disable")["counts"],{"cancelled":1,"wx_unknown":1,"mail_unknown":1})

    def test_cooldown_is_visible_and_durable(self):
        s=self.prepare()
        nd.backend.persist_pause(s)
        s.c.close()
        self.assertGreater(self.invoke("disable")["cooldown"],3590)
        with patch("weixin.pair") as pair:
            self.assertGreater(self.invoke("pair")["cooldown"],3590)
            pair.assert_not_called()

    def test_diagnostic_and_error_redaction(self):
        example="private-exception-contents"
        with patch("local_diagnostics.network_check",return_value={"smtp":{"status":example,"route":example,"elapsed_ms":9}}):
            out=self.invoke("diagnose")
            self.assertNotIn(example,str(out))
            self.assertIn("9 ms",out["diagnostic"])
        with patch("local_diagnostics.network_check",side_effect=ValueError(example)):
            self.assertNotIn(example,str(self.invoke("diagnose")))
        self.assertFalse(self.base.exists())

if __name__=="__main__":unittest.main()
