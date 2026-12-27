"""Independent synthetic requests, reversed arrival and mismatched parent fixtures."""
import json, sqlite3, unittest
from unittest.mock import Mock,patch
from appmail import AppMail,MODE,_message_id
from test_appmail import CFG,FAKE,fixture,literal
from core import Store,process
from demo import NOW,event
from native_desktop import local_check_summary
from desktop_state import recent_rows
from task_metrics import read_recent

class MatchingTests(unittest.TestCase):
    def test_out_of_order_isolation_and_local_summary(self):
        store=Store(":memory:",str.encode,bytes.decode);self.addCleanup(store.c.close)
        store.activate_natural("offline",NOW-10000,enable=True)
        data=[event(message_id=100+i,create_time_ms=NOW-2000+i,context_token="synthetic-context-"+str(i),item_list=[{"type":1,"text_item":{"text":"question "+str(i)}}]) for i in range(3)]
        self.assertEqual(store.ingest({"get_updates_buf":"fake","msgs":data},"demo-owner","demo-bot",NOW),3)
        jobs=store.rows("queued");mail=AppMail(CFG,None,password=FAKE,verify=False)
        self.addCleanup(mail.close)
        s=Mock();s.send_message.return_value={}
        wx=Mock();wx.send.return_value="done"
        # Provider is mocked at SMTP/IMAP boundaries; actual AppMail builds IDs,
        # parses and validates full headers, and actual Store persists phases.
        with patch("socket.socket.connect",side_effect=AssertionError("offline only")),patch("socket.getaddrinfo",side_effect=AssertionError("offline only")),patch("appmail.route_for",return_value=None),patch("appmail.smtp_client",return_value=s):
            process(store,mail,wx,lambda:NOW,read_mail=False)
            self.assertEqual(s.send_message.call_count,3)
            for j in jobs:
                sent=store.c.execute("SELECT sent_id FROM jobs WHERE rid=?",(j["rid"],)).fetchone()[0]
                self.assertEqual(sent,_message_id(CFG["owner_email"],j["rid"]))
            self.assertEqual([r["reply_matched"] for r in read_recent(store.c)],[False]*3)
            mails={j["rid"]:fixture(rid=j["rid"],body="answer "+str(i)) for i,j in enumerate(jobs)}
            # First round: request 2 arrives ahead of requests 0/1. For request
            # 0, IMAP's coarse search returns another actual request's reply.
            c=Mock();c.select.return_value=("OK",[b"3"]);c.login.return_value=("OK",[b""])
            c.uid.side_effect=[("OK",[b"1"]),literal(mails[jobs[2]["rid"]],uid=b"1",header=True),("OK",[b""]),("OK",[b"3"]),literal(mails[jobs[2]["rid"]],uid=b"3",header=True),literal(mails[jobs[2]["rid"]],uid=b"3")]
            with patch("appmail.imap_client",return_value=c):
                process(store,mail,wx,lambda:NOW+50,send_mail=False)
            self.assertEqual(wx.send.call_count,1)
            a=wx.send.call_args.args
            self.assertEqual((a[0],a[1],a[2]),("synthetic-context-2","answer 2",jobs[2]["rid"]))
            states={r["rid"]:r for r in read_recent(store.c)}
            self.assertTrue(states[jobs[2]["rid"]]["reply_matched"])
            self.assertFalse(states[jobs[1]["rid"]]["reply_matched"])
            self.assertFalse(states[jobs[0]["rid"]]["reply_matched"])
            # Two valid independent replies arrive later. Reprocessing must
            # not replay the completed task or resend original SMTP messages.
            c.uid.side_effect=[("OK",[b"4"]),literal(mails[jobs[0]["rid"]],uid=b"4",header=True),literal(mails[jobs[0]["rid"]],uid=b"4"),("OK",[b"5"]),literal(mails[jobs[1]["rid"]],uid=b"5",header=True),literal(mails[jobs[1]["rid"]],uid=b"5")]
            process(store,mail,wx,lambda:NOW+100,send_mail=False)
            process(store,mail,wx,lambda:NOW+120)
            self.assertEqual(s.send_message.call_count,3)
            self.assertEqual(wx.send.call_count,3)
            self.assertCountEqual([(c.args[0],c.args[1],c.args[2]) for c in wx.send.call_args_list],[(f"synthetic-context-{i}",f"answer {i}",j["rid"]) for i,j in enumerate(jobs)])
            safe=recent_rows(read_recent(store.c))
            for r in safe:
                self.assertTrue(r["reply_matched"])
                self.assertEqual(r["input_kind"],"unknown")
            raw=json.dumps(safe)
            for forbidden in ("synthetic-context","answer ","question ",CFG["owner_email"],CFG["dot_email"]):self.assertNotIn(forbidden,raw)
    def test_legacy_or_notice_cannot_claim_reply_match(self):
        c=sqlite3.connect(":memory:");self.addCleanup(c.close)
        c.execute("create table jobs(rid TEXT PRIMARY KEY,created INTEGER,phase TEXT,thread TEXT)")
        rows=[("a"*32,NOW,"done",None),("b"*32,NOW,"mailed",None),("c"*32,NOW,"done","notice-v1")]
        c.executemany("insert into jobs values (?,?,?,?)",rows)
        rows={r["rid"]:r for r in read_recent(c)}
        self.assertIsNone(rows["a"*32]["reply_matched"])
        self.assertIs(rows["b"*32]["reply_matched"],False)
        self.assertIsNone(rows["c"*32]["reply_matched"])
        self.assertEqual(rows["c"*32]["input_kind"],"notice")
        raw=recent_rows([dict(rid="a"*32,phase="done",reply_matched="private",input_kind="private")])[0]
        self.assertIsNone(raw["reply_matched"])
        self.assertEqual(raw["input_kind"],"unknown")
    def test_local_self_check_remediation(self):
        s={"gmail":False,"wechat":False,"enabled":False,"owner":"owner-hidden","dot":"dot-hidden"}
        states=[local_check_summary(s,True,"",False,False),
                local_check_summary(s,False,"",False,False),
                local_check_summary({**s,"gmail":True},False,"",False,False),
                local_check_summary({**s,"gmail":True,"wechat":True},False,"",False,False),
                local_check_summary({**s,"gmail":True,"wechat":True,"enabled":True,"chat_policy":"natural"},False,"",False,False)]
        for expected,actual in zip(("设置邮箱","授权","扫码","启用","开始监听"),states):self.assertIn(expected,actual)
        for msg in states:
            self.assertNotIn("owner-hidden",msg);self.assertNotIn("dot-hidden",msg)
if __name__=="__main__":unittest.main()
