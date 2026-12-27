"""Bounded fairness and synthetic pressure: no real IO/credentials."""
import time,unittest
from core import Store,process
from demo import event,NOW

class FakeMail:
    def __init__(self):self.sent=[];self.queries=[];self.ready=set()
    def send(self,rid,body):
        if rid in self.sent:raise AssertionError("duplicate SMTP operation")
        self.sent.append(rid);return "thread-"+rid,"sent-"+rid
    def reply(self,j):
        rid=j["rid"];self.queries.append(rid)
        if rid in self.ready:return "fake-reply-"+rid,"synthetic answer"
        return None
class FakeWx:
    def __init__(self):self.sent=[]
    def send(self,ctx,body,rid):
        if rid in self.sent:raise AssertionError("duplicate WX operation")
        self.sent.append(rid);return "wx_accepted_unconfirmed"

class PressureV04(unittest.TestCase):
    def fixture(self,count):
        s=Store(":memory:",str.encode,bytes.decode);self.addCleanup(s.c.close)
        s.activate_natural("local-fixture",NOW-10_000,enable=True)
        msgs=[event(message_id=f"synthetic-{i}",create_time_ms=NOW-5_000+i,
               item_list=[{"type":1,"text_item":{"text":"synthetic request"}}]) for i in range(count)]
        batch={"get_updates_buf":"fake-cursor","msgs":msgs}
        self.assertEqual(s.ingest(batch,"demo-owner","demo-bot",NOW),count)
        self.assertEqual(s.ingest(batch,"demo-owner","demo-bot",NOW),0)
        return s,batch
    def test_rotation_prevents_late_waiting_reply_starvation(self):
        s,_=self.fixture(41);m=FakeMail();w=FakeWx()
        process(s,m,w,lambda:NOW,read_mail=False)
        last=m.sent[-1];m.ready.add(last);cursor=[]
        for _ in range(6):
            before=len(m.queries)
            process(s,m,w,lambda:NOW,send_mail=False,read_budget=8,read_cursor=cursor,wx_budget=2)
            self.assertLessEqual(len(m.queries)-before,8)
            if last in w.sent:break
        self.assertEqual(w.sent,[last]);self.assertIn(last,m.queries)
        self.assertEqual(len(s.rows("mailed")),40)
    def test_256_synthetic_requests_bounded_exact_once(self):
        s,batch=self.fixture(256);m=FakeMail();w=FakeWx()
        cursor=[];rounds=0;start=time.perf_counter()
        while s.rows("queued") or s.rows("mailed") or s.rows("reply_ready"):
            rounds+=1;self.assertLessEqual(rounds,100)
            sent_before=len(m.sent)
            process(s,m,w,lambda:NOW,send_mail=True,read_mail=False,send_budget=4,wx_budget=8)
            self.assertLessEqual(len(m.sent)-sent_before,4)
            m.ready.update(m.sent)
            query_before=len(m.queries)
            process(s,m,w,lambda:NOW,send_mail=False,read_budget=16,read_cursor=cursor,wx_budget=8)
            self.assertLessEqual(len(m.queries)-query_before,16)
        elapsed=time.perf_counter()-start
        self.assertEqual(len(m.sent),256);self.assertEqual(len(w.sent),256)
        self.assertEqual(len(s.rows("wx_accepted_unconfirmed")),256)
        self.assertEqual(s.ingest(batch,"demo-owner","demo-bot",NOW),0)
        process(s,m,w,lambda:NOW)
        self.assertEqual(len(m.sent),256);self.assertEqual(len(w.sent),256)
        print(f"Synthetic pressure: 256 unique tasks, {rounds} bounded passes, {elapsed*1000:.0f}ms local-only; 0 duplicate sends")
