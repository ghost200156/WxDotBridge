"""Cross-layer offline checks for long replies and CLI safety boundaries."""
from email.message import EmailMessage
from pathlib import Path
from unittest.mock import patch
import time,unittest
from core import Store,process,fragment_reply,digest
from demo import event,NOW
from mail import _plain_reply
import bridge,weixin

class SyntheticMail:
    def __init__(self,raw):self.sent=set();self.raw=raw;self.reads=0
    def send(self,rid,body):
        if rid in self.sent:raise AssertionError("duplicate SMTP")
        self.sent.add(rid);return "thread-"+rid,"sent-"+rid
    def reply(self,j):self.reads+=1;return "reply-"+j["rid"],_plain_reply(self.raw)
class SyntheticWx:
    def __init__(self):self.sent={}
    def send(self,ctx,body,rid):
        if rid in self.sent:raise AssertionError("duplicate WX")
        if not 0<len(body.encode("utf8"))<=1800:raise AssertionError("invalid fragment")
        self.sent[rid]=body;return "done"

class IntegrationV05(unittest.TestCase):
    def setUp(self):
        self.s=Store(":memory:",str.encode,bytes.decode)
        self.addCleanup(self.s.c.close)
        self.s.activate_natural("synthetic-identity",NOW-10000,enable=True)
    def fixture(self,count):
        msgs=[event(message_id="fixture-"+str(i),create_time_ms=NOW-5000+i,item_list=[{"type":1,"text_item":{"text":"synthetic request"}}]) for i in range(count)]
        batch={"get_updates_buf":"fixture-cursor","msgs":msgs}
        self.assertEqual(self.s.ingest(batch,"demo-owner","demo-bot",NOW),count)
        return batch
    def test_email_long_text_to_bounded_512_fragments(self):
        sample=("0123456789"*1300)+"完整回复😀END"
        msg=EmailMessage();msg.set_content(sample)
        raw=msg.as_bytes()
        self.assertEqual(_plain_reply(raw),sample)
        expected=fragment_reply(sample)
        self.assertEqual(len(expected),8)
        self.assertIn("END",expected[-1])
        batch=self.fixture(64)
        m=SyntheticMail(raw);w=SyntheticWx()
        cursor=[];passes=0;start=time.perf_counter()
        while any(self.s.has_phase(p) for p in ("queued","mailed","reply_ready")):
            oldm,oldw,oldr=len(m.sent),len(w.sent),m.reads
            process(self.s,m,w,lambda:NOW,send_budget=4,read_budget=16,wx_budget=8,read_cursor=cursor)
            self.assertLessEqual(len(m.sent)-oldm,4)
            self.assertLessEqual(len(w.sent)-oldw,8)
            self.assertLessEqual(m.reads-oldr,16)
            passes+=1;self.assertLessEqual(passes,100)
        elapsed_ms=(time.perf_counter()-start)*1000
        self.assertEqual((len(m.sent),len(w.sent)),(64,512))
        done=self.s.rows("done")
        self.assertEqual(len(done),64)
        for j in done:
            self.assertEqual((j["fragment_count"],j["fragment_next"]),(8,8))
            self.assertIsNone(j["body"]);self.assertIsNone(j["ctx"])
            for i,part in enumerate(expected):
                rid=digest("wx-fragment-v1",j["rid"],i,8)[:32]
                self.assertEqual(w.sent[rid],part)
        self.assertEqual(self.s.ingest(batch,"demo-owner","demo-bot",NOW),0)
        process(self.s,m,w,lambda:NOW)
        self.assertEqual((len(m.sent),len(w.sent)),(64,512))
        print(f"Multipart pressure: 64 email replies, 512 uniquely acknowledged synthetic WX fragments, {passes} bounded passes, {elapsed_ms:.0f}ms local-only; no duplicate")
    def test_cli_disable_does_not_mislabel_uncertain_writes(self):
        self.fixture(3)
        j=self.s.rows("queued")
        self.s.phase(j[0]["rid"],"queued","mail_sending")
        self.s.phase(j[1]["rid"],"queued","wx_sending")
        bridge.live("disable",Path(".synthetic-not-used"),self.s)
        self.assertEqual(len(self.s.rows("mail_unknown")),1)
        self.assertEqual(len(self.s.rows("wx_unknown")),1)
        self.assertEqual(len(self.s.rows("disabled")),1)
        for phase in ("mail_unknown","wx_unknown","disabled"):
            re=self.s.rows(phase)[0]
            self.assertIsNone(re["body"]);self.assertIsNone(re["ctx"])
        self.assertEqual(self.s.get("enabled"),"no")
    def test_cli_pair_pause_persists_and_prevents_second_pair(self):
        base=Path(".synthetic-not-used")
        bridge.live("disable",base,self.s)
        c={"owner_email":"owner@example.test","dot_email":"synthetic@dotmail.com"}
        with patch("bridge.config",return_value=c),patch("weixin.pair",side_effect=weixin.SessionPaused()) as pair:
            with self.assertRaises(weixin.SessionPaused):bridge.live("pair",base,self.s)
            self.assertGreaterEqual(int(self.s.get("wx_pause_until")),bridge.millis()+3599000)
            with self.assertRaisesRegex(Exception,"wechat_session_paused_1h"):bridge.live("pair",base,self.s)
            pair.assert_called_once()
