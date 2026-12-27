"""Natural private chat with explicit consent cutoff. Only synthetic data."""
import json,threading,tempfile,unittest
from pathlib import Path
from unittest.mock import patch,Mock
from core import Store,BridgeError,process
from demo import DemoMail,DemoWx,event,NOW
import desktop_backend as db

OWNER,BOT="demo-owner","demo-bot"
CUT=NOW-2000
def msg(text,id,ts=NOW-500,**changes):
    base=event(message_id=id,create_time_ms=ts,item_list=[{"type":1,"text_item":{"text":text}}])
    base.update(changes);return base
def batch(*items):return {"get_updates_buf":"cursor-after","msgs":list(items)}

class NaturalTests(unittest.TestCase):
    def store(self):
        s=Store(":memory:",str.encode,bytes.decode)
        self.addCleanup(s.c.close)
        s.configure("fixture",NOW-10000)
        with s.tx():s.put("enabled","yes")
        return s
    def test_migration_preserves_cursor_jobs_and_blocks_old_natural_text(self):
        s=self.store()
        before=msg("/dot 已授权任务","old-task",CUT-100)
        self.assertEqual(s.ingest({"get_updates_buf":"cursor-before","msgs":[before]},OWNER,BOT,NOW),1)
        old=s.rows("queued")[0]
        self.assertFalse(s.incoming_policy()[0])
        self.assertTrue(s.activate_natural("fixture",CUT))
        self.assertEqual(s.get("cursor"),"cursor-before")
        self.assertEqual(s.rows("queued")[0]["rid"],old["rid"])
        self.assertFalse(s.activate_natural("fixture",NOW)) # restart no later reset
        self.assertEqual(s.incoming_policy(),(True,CUT))
        first=msg("你好小牛马","new-1",CUT+1)
        second=msg("帮我解释线程池","new-2",CUT+5)
        incoming=batch(msg("旧自然消息","old-natural",CUT-1),msg("切换边界","edge",CUT),msg("/dot 旧未入队","old-not-queued",CUT-1),first,second,first)
        self.assertEqual(s.ingest(incoming,OWNER,BOT,NOW),2)
        m,w=DemoMail(),DemoWx()
        process(s,m,w,lambda:NOW)
        self.assertEqual([x[1] for x in m.sent],["已授权任务","你好小牛马","帮我解释线程池"])
        for rid,body in m.sent:m.replies[rid]=("mock-in-"+rid,"模拟回答")
        process(s,m,w,lambda:NOW)
        self.assertEqual(len(w.out),3)
        self.assertEqual(s.ingest(incoming,OWNER,BOT,NOW),0)
        process(s,m,w,lambda:NOW)
        self.assertEqual(len(w.out),3)

    def test_owner_group_nontext_quoted_and_expiry_rejected(self):
        s=self.store();s.activate_natural("fixture",CUT)
        bad=[msg("他人","x1",from_user_id="stranger"),msg("错机器人","x2",to_user_id="other"),
             msg("群聊","x3",group_id="group"),msg("机器人","x4",message_type=2),
             msg("转发","x5",forwarded=True),msg("图片","x6",item_list=[{"type":2,"image_item":{}}]),
             msg("引用","x7",item_list=[{"type":1,"text_item":{"text":"引用"},"ref_msg":{"title":"quote"}}]),
             msg("多项","x8",item_list=[{"type":1,"text_item":{"text":"x"}},{"type":1,"text_item":{"text":"y"}}]),
             msg("无context","x9",context_token=""),msg("无时间","x10",create_time_ms=None),
             msg("未来","x11",NOW+61000),msg("旧","x12",CUT-1),msg("撤回","x13",delete_time_ms=NOW),
             msg("  ","x14"),msg("生成中","x15",message_state=1)]
        self.assertEqual(s.ingest(batch(*bad),OWNER,BOT,NOW),0)
        self.assertEqual(s.ingest(batch(msg("/dot 也兼容","good",CUT+1)),OWNER,BOT,NOW),1)
        self.assertEqual(s.unseal(s.rows("queued")[0]["body"]),"也兼容")

    def test_old_mode_does_not_silently_expand_and_corrupt_cutoff_fails_closed(self):
        s=self.store()
        self.assertEqual(s.ingest(batch(msg("普通文字","old-mode")),OWNER,BOT,NOW),0)
        self.assertEqual(s.ingest(batch(msg("/dot 原命令","old-mode2")),OWNER,BOT,NOW),1)
        with self.assertRaises(BridgeError):s.activate_natural("wrong",CUT)
        with s.tx():s.put("chat_policy","natural")
        with self.assertRaisesRegex(BridgeError,"natural_chat_state_invalid"):s.ingest(batch(msg("test","bad-state")),OWNER,BOT,NOW)

    def test_new_enable_is_explicit_and_atomic(self):
        s=Store(":memory:",str.encode,bytes.decode);self.addCleanup(s.c.close)
        with self.assertRaisesRegex(BridgeError,"forwarding_disabled"):s.activate_natural("fixture",CUT)
        self.assertTrue(s.activate_natural("fixture",CUT,enable=True))
        self.assertEqual(s.get("enabled"),"yes")
        self.assertEqual(s.incoming_policy(),(True,CUT))
        self.assertEqual(s.get("identity"),"fixture")

    def test_backend_opt_in_only_preserves_existing_cursors_and_tasks(self):
        cfg={"owner_email":"fixture@gmail.com","dot_email":"fixture@unit.dotmail.com"}
        bind={"owner":OWNER,"bot":BOT,"base":"https://ilinkai.weixin.qq.com","token":"fake-only"}
        with tempfile.TemporaryDirectory(dir=".") as tmp,patch.object(db,"dpapi",return_value=(str.encode,bytes.decode)):
            base=Path(tmp);(base/"config.json").write_text(json.dumps(cfg),encoding="utf8")
            s=Store(base/"state.db",str.encode,bytes.decode)
            s.configure(db.fingerprint(cfg,bind),CUT-500)
            with s.tx():
                s.put("enabled","yes");s.put("wx_binding",json.dumps(bind));s.put("cursor","original")
                # Terminal evidence is retained and never resubmitted.
                s.c.execute("INSERT INTO jobs(rid,dedup,created,phase) VALUES('old','old',?,'wx_unknown')",(NOW-1000,))
            s.c.close()
            cancel=threading.Event();wx=Mock()
            def poll(cursor):
                self.assertEqual(cursor,"original");cancel.set();return batch()
            wx.poll.side_effect=poll
            with patch("weixin.WX",return_value=wx),patch.object(db,"mailbox",return_value=DemoMail()),patch.object(db,"millis",return_value=NOW):
                db.action("run",emit=lambda *a:None,ask=lambda *a:None,cancel=cancel,base=base)
                s=Store(base/"state.db",str.encode,bytes.decode)
                self.assertEqual(s.incoming_policy(),(False,CUT-500));s.c.close()
                cancel.clear()
                db.action("run",emit=lambda *a:None,ask=lambda *a:None,cancel=cancel,base=base,enable_natural_chat=True)
                s=Store(base/"state.db",str.encode,bytes.decode)
                self.assertEqual(s.incoming_policy(),(True,NOW))
                self.assertEqual(s.get("cursor"),"original")
                self.assertEqual(s.rows("wx_unknown")[0]["rid"],"old")
                s.c.close()
            self.assertEqual(wx.poll.call_count,2)
