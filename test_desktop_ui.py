"""Synthetic native-window tests: no live credential access or network."""
import copy,threading,time,tkinter as tk,unittest
from unittest.mock import patch
from desktop import Desktop
from desktop_state import model,demo_snapshot,safe_code,error_text,recent_rows,sanitize_diagnostic,diagnostic_clipboard,sanitize_runtime,runtime_model
from core import BridgeError,Store,process
from demo import DemoMail,DemoWx,event,NOW
import weixin

class ModelTests(unittest.TestCase):
    def test_all_statuses(self):
        s=demo_snapshot();self.assertEqual(model(s)["primary"],"连接设置")
        s.update(gmail=True,wechat=True);self.assertEqual(model(s)["primary"],"启用转发")
        s["enabled"]=True;self.assertEqual(model(s)["primary"],"开始监听")
        self.assertEqual(model(s,"run",False,False)["state"],"正在连接")
        self.assertEqual(model(s,"run",False,True)["state"],"监听中")
        self.assertEqual(model(s,"run",True)["state"],"正在安全停止")
        s["busy_external"]=True;self.assertFalse(model(s)["can_primary"])
        s["counts"]={"queued":2,"mailed":3,"reply_ready":4,"done":5,"wx_unknown":6}
        self.assertEqual([model(s)[k] for k in ("mail","reply","done","attention")],[2,7,5,6])
        self.assertNotIn("TOPSECRET",error_text(safe_code(RuntimeError("TOPSECRET"))))
    def test_runtime_status_allowlist(self):
        bad={"wechat":"SECRET","gmail":"backoff","retry_in":12,"received":True,
             "cycles":5,"retries":-8,"trace":"SECRET","last_poll_ms":"SECRET"}
        self.assertEqual(sanitize_runtime(bad),{"gmail":"backoff","retry_in":12,"cycles":5})
        labels=runtime_model(bad,True)
        self.assertIn("12",labels["runtime_retry"])
        self.assertIn("等待重连",labels["runtime_gmail"])
        self.assertNotIn("SECRET",str(labels))
        timing=runtime_model({"last_poll_ms":24000,"last_cycle_ms":80},True)["runtime_timing"]
        self.assertIn("HTTP 长轮询 24000 ms",timing)
        self.assertIn("队列处理轮次 80 ms",timing)
        self.assertNotIn("手机",timing)
        self.assertIn("不会再次发送",error_text("gmail_imap_read_network_interrupted"))
        self.assertIn("不要关闭证书验证",error_text("wechat_tls_verification_failed"))
        self.assertEqual(runtime_model(bad,False)["runtime_gmail"],"未开始")

    def test_diagnostic_redaction(self):
        rid="b"*32
        data=[{"rid":rid,"created_ms":None,"phase":"queued","mail_ms":"SECRET","retries":True,"body":"SECRET"}]
        clean=recent_rows(data)
        self.assertEqual(clean[0]["rid"],rid)
        self.assertIsNone(clean[0]["mail_ms"])
        diag={"smtp":{"status":"ok","route":"direct","elapsed_ms":30,"secret":"SECRET"},"imap":{"status":"SECRET","route":"SECRET","elapsed_ms":False}}
        msg=diagnostic_clipboard({"owner":"SECRET","dot":"SECRET","counts":{"queued":1}},{"wechat":"SECRET"},diag)
        self.assertNotIn("SECRET",msg)
        self.assertNotIn(rid,msg)
        self.assertIn("30 ms",msg)
    def test_pause_prevents_later_send(self):
        s=Store(":memory:",str.encode,bytes.decode)
        try:
            s.configure("mock",NOW-10_000)
            s.ingest({"get_updates_buf":"next","msgs":[event()]},"demo-owner","demo-bot",NOW)
            m=DemoMail();w=DemoWx()
            process(s,m,w,lambda:NOW,stop=lambda:True)
            self.assertEqual(m.sent,[]);self.assertEqual(len(s.rows("queued")),1)
        finally:s.c.close()

class NativeTests(unittest.TestCase):
    def setUp(self):
        self.root=tk.Tk();self.root.withdraw()
        self.state=demo_snapshot();self.calls=[];self.prompts=[]
        def fake_dialog(title,text,**kw):
            self.prompts.append((title,kw.get("secret")))
            return "synthetic0000000" if kw.get("password") else ("1234" if kw.get("secret") else kw.get("expected"))
        def fake_action(name,*,emit,ask,cancel,password=None,rid=None):
            self.calls.append(name)
            if name=="gmail":
                if password!="synthetic0000000":raise BridgeError("invalid_app_password_format")
                self.state.update(gmail=True,mode="app-password")
                emit("progress","synthetic0000000") # must never surface raw worker text
            elif name=="pair":
                if ask("confirm",{"text":"OWN","expected":"OWN"})!="OWN":raise BridgeError("cancelled")
                ask("qr",{"content":"SYNTHETIC-TEST-QR"})
                if ask("pin",{"text":"PIN"})!="1234":raise BridgeError("cancelled")
                if ask("confirm",{"text":"BIND","expected":"BIND"})!="BIND":raise BridgeError("cancelled")
                ask("clear_qr",{});self.state["wechat"]=True
            elif name=="enable":
                if ask("confirm",{"text":"核对","expected":self.state["dot"]})!=self.state["dot"]:raise BridgeError("not_confirmed")
                self.state["enabled"]=True
            elif name=="run":
                emit("running","raw secret should not appear")
                emit("runtime",{"wechat":"online","gmail":"backoff","retry_in":3,"cycles":4,"trace":"SYNTHETIC-PRIVATE","received":"SYNTHETIC-PRIVATE"})
                cancel.wait(2.5)
            elif name=="disable":self.state["enabled"]=False
            elif name=="diagnose":emit("diagnostic",{"smtp":{"route":"direct","status":"ok","elapsed_ms":10,"secret":"SECRET"}})
            elif name=="cancel_job":self.cancelled_rid=rid
        self.d=Desktop(self.root,lambda:copy.deepcopy(self.state),fake_action,smoke=True,dialog_fn=fake_dialog)
    def tearDown(self):
        if self.d.cancel:self.d.cancel.set()
        self.d.destroy()
    def until(self,predicate,timeout=3.0):
        end=time.monotonic()+timeout
        while time.monotonic()<end:
            self.root.update();self.d.handle_events();self.d.refresh();self.d.render()
            if predicate():return
            time.sleep(.01)
        self.fail("UI synthetic operation timeout")
    def test_four_pages_and_hidden_credentials_through_run_stop(self):
        for page in ("home","connect","tasks","help","connect"):
            self.d.switch(page);self.root.update_idletasks()
        self.d.gmail();self.until(lambda:self.d.active is None)
        self.assertEqual(self.calls,["gmail"])
        self.assertIn(("授权 Gmail 应用密码",True),self.prompts)
        self.assertIn("已授权",self.d.value("gmail").get())
        self.d.begin("pair");self.until(lambda:self.d.active is None)
        self.assertTrue(self.state["wechat"]);self.assertIsNone(self.d.qr_window)
        self.assertTrue(any(t=="输入微信 PIN" and is_secret for t,is_secret in self.prompts))
        self.d.primary();self.until(lambda:self.d.active is None)
        self.assertTrue(self.state["enabled"])
        self.d.primary();self.until(lambda:self.d.running)
        self.assertEqual(self.d.value("state").get(),"监听中")
        self.until(lambda:self.d.value("runtime_gmail").get()=="等待重连")
        self.assertIn("3",self.d.value("runtime_retry").get())
        self.assertNotIn("SYNTHETIC-PRIVATE"," ".join(v.get() for v in self.d.vars.values()))
        self.assertNotIn("SYNTHETIC-PRIVATE"," ".join(self.d.entries))
        self.d.primary();self.until(lambda:self.d.active is None)
        self.assertEqual(self.d.value("state").get(),"已启用 · 未启动")
        self.assertEqual(self.d.value("runtime_gmail").get(),"未开始")
        self.d.begin("disable");self.until(lambda:self.d.active is None)
        self.assertFalse(self.state["enabled"])
        self.assertEqual(self.calls,["gmail","pair","enable","run","disable"])
        self.assertNotIn("synthetic0000000","\n".join(self.d.entries))
        self.assertNotIn("raw secret","\n".join(self.d.entries))
    def test_opt_in_start_requires_ready_enabled_unlocked(self):
        self.assertFalse(self.d.start_listener_if_ready())
        self.state.update(gmail=True,wechat=True)
        self.assertFalse(self.d.start_listener_if_ready())
        self.state["enabled"]=True
        self.state["busy_external"]=True
        self.assertFalse(self.d.start_listener_if_ready())
        self.state["busy_external"]=False;self.state["error"]="synthetic_error"
        self.assertFalse(self.d.start_listener_if_ready())
        self.state["error"]=""
        self.assertTrue(self.d.start_listener_if_ready())
        self.until(lambda:self.d.running)
        self.d.stop();self.until(lambda:self.d.active is None)
        self.assertEqual(self.calls,["run"])
    def test_recent_filter_cancel_and_diagnostic(self):
        rid="a"*32;sent="b"*32;filters=[]
        def recent(**kw):
            filters.append(kw["category"])
            return [{"rid":rid,"created_ms":123,"phase":"queued"},{"rid":sent,"created_ms":456,"phase":"mailed"}] if kw["category"]=="all" else [{"rid":sent,"created_ms":456,"phase":"mailed"}]
        self.d.recent_fn=recent;self.d.switch("tasks")
        t=self.d.recent_tree
        self.assertEqual(t.item(rid,"values")[0],rid[-8:])
        t.selection_set(sent);self.d.update_cancel_button()
        self.assertFalse(self.d.cancel_selected_job())
        t.selection_set(rid);self.d.update_cancel_button()
        with patch("desktop.messagebox.askyesno",return_value=True):
            self.assertTrue(self.d.cancel_selected_job())
        self.until(lambda:self.d.active is None)
        self.assertEqual(self.cancelled_rid,rid)
        self.d.filter_recent("submitted");self.assertEqual(t.get_children(),(sent,))
        self.assertTrue(self.d.begin("diagnose"));self.until(lambda:self.d.active is None)
        self.assertIn("10 ms",self.d.value("diagnostic").get())
        self.assertNotIn("SECRET",self.d.value("diagnostic").get())
    def test_cli_lock_blocks_ui(self):
        self.state["busy_external"]=True;self.d.refresh();self.d.render()
        self.assertFalse(self.d.begin("run"));self.assertEqual(self.calls,[])
