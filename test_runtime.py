"""Deterministic concurrency tests, only local synthetic objects."""
import threading,time,unittest
from unittest.mock import patch
import core
from relay_runtime import run_relay,NetworkError,SessionPaused
B=dict(owner="fixture-owner",bot="fixture-bot")

class Store:
    def __init__(self):
        self.owner=threading.get_ident();self.cursor="initial";self.ingested=0
    def check(self):assert threading.get_ident()==self.owner
    def recover(self):self.check()
    def get(self,k):self.check();return self.cursor
    def ingest(self,b,o,w,now):
        self.check();self.ingested+=1;self.cursor=b["get_updates_buf"];return 1

class TestRuntime(unittest.TestCase):
    def test_reply_during_long_poll_and_cursor_ack(self):
        s=Store();stop=threading.Event();entered=threading.Event();replied=threading.Event();seen=[]
        class WX:
            def poll(self,c):
                seen.append(c)
                if len(seen)==1:
                    entered.set()
                    if not replied.wait(.7):raise AssertionError("Gmail processing blocked by poll")
                    return {"get_updates_buf":"committed"}
                # No access to Store here; verify cursor supplied by committed ACK.
                assert c=="committed"
                stop.set();return {}
        def process(*args,**kw):
            self.assertTrue(entered.wait(.7));replied.set()
        t=time.monotonic()
        with patch.object(core,"process",side_effect=process):
            run_relay(s,object,WX,B,stop,cycle_seconds=.02,poll_gap=.01)
        self.assertEqual(seen,["initial","committed"]);self.assertEqual(s.ingested,1)
        self.assertLess(time.monotonic()-t,1.0)

    def test_ingest_failure_no_ack_no_second_poll(self):
        s=Store();stop=threading.Event();seen=[]
        s.ingest=lambda *a:(_ for _ in ()).throw(RuntimeError("synthetic DB failure"))
        class WX:
            def poll(self,c):seen.append(c);return {"get_updates_buf":"new"}
        with patch.object(core,"process"):
            with self.assertRaisesRegex(RuntimeError,"synthetic DB failure"):
                run_relay(s,object,WX,B,stop,poll_gap=0)
        self.assertEqual(seen,["initial"])

    def test_poll_backoff_budget_and_pause_priority(self):
        s=Store();stop=threading.Event();metrics=[];times=[]
        class WX:
            def poll(self,c):
                times.append(time.monotonic())
                if len(times)<3:raise NetworkError("synthetic")
                raise SessionPaused()
        with patch.object(core,"process"):
            with self.assertRaises(SessionPaused):
                run_relay(s,object,WX,B,stop,lambda k,p:metrics.append(p),cycle_seconds=.01,backoff_base=.02,backoff_cap=.04)
        self.assertEqual(len(times),3)
        self.assertGreaterEqual(times[2]-times[1],.035)
        self.assertEqual(metrics[-1]["retries"],2);self.assertEqual(metrics[-1]["wechat"],"stopped")

    def test_safe_mail_retry_then_unknown_fails_closed(self):
        s=Store();stop=threading.Event();entered=threading.Event();send_attempts=[]
        class SyntheticRetry(Exception):pass
        class WX:
            def poll(self,c):
                entered.wait(.7)
                return {}
        def process(*a,**kw):
            if not kw.get('send_mail'):return
            send_attempts.append(1)
            if len(send_attempts)==1:raise core.PreSendNetworkError('safe_test')
            # ambiguous write cannot be retried
            entered.set()
            raise RuntimeError("unknown write")
        with patch.object(core,"RetryableNetworkError",SyntheticRetry,create=True),patch.object(core,"process",side_effect=process):
            with self.assertRaisesRegex(RuntimeError,"unknown write"):
                run_relay(s,object,WX,B,stop,cycle_seconds=.01,backoff_base=.02,poll_gap=.01)
        self.assertEqual(len(send_attempts),2)

    def test_startup_retry_and_cancel(self):
        s=Store();stop=threading.Event();tries=[];release=threading.Event()
        class SyntheticRetry(Exception):pass
        class WX:
            def poll(self,c):release.wait(.8);return {}
        def mail():
            tries.append(1)
            if len(tries)==1:raise SyntheticRetry()
            return object()
        def process(*a,**kw):
            stop.set();release.set()
        with patch.object(core,"RetryableNetworkError",SyntheticRetry,create=True),patch.object(core,"process",side_effect=process):
            run_relay(s,mail,WX,B,stop,backoff_base=.02,poll_gap=.01)
        self.assertEqual(len(tries),2)

    def test_new_inbound_wakes_healthy_worker_without_waiting_cycle(self):
        s=Store();stop=threading.Event();first_cycle=threading.Event();poll_delivered=[];processed=[]
        class WX:
            def poll(self,c):
                if c=="initial":
                    if not first_cycle.wait(.8):raise AssertionError("worker did not initialize")
                    poll_delivered.append(time.monotonic())
                    return {"get_updates_buf":"new"}
                stop.wait(.9);return {}
        def process(*a,**kw):
            if s.ingested:
                processed.append(time.monotonic());stop.set()
            else:first_cycle.set()
        with patch.object(core,"process",side_effect=process):
            run_relay(s,object,WX,B,stop,cycle_seconds=3.,poll_gap=.01)
        self.assertEqual(s.ingested,1)
        self.assertTrue(processed)
        self.assertLess(processed[0]-poll_delivered[0],.6)

    def test_mock_latency_before_after(self):
        s=Store();stop=threading.Event()
        start=time.monotonic();ready=start+.05
        time.sleep(.40) # old loop waits for a long poll before checking Gmail again
        legacy=time.monotonic()-ready
        start=time.monotonic();ready=start+.05;delivered=[]
        class WX:
            def poll(self,c):
                time.sleep(.40)
                return {}
        def process(*a,**kw):
            if time.monotonic()>=ready and not delivered:
                delivered.append(time.monotonic()-ready);stop.set()
        with patch.object(core,"process",side_effect=process):
            run_relay(s,object,WX,B,stop,cycle_seconds=.02,poll_gap=.01)
        self.assertTrue(delivered)
        print(f"Mock ready-to-process delay: sequential {legacy*1000:.0f}ms, concurrent {delivered[0]*1000:.0f}ms")
        self.assertLess(delivered[0],legacy)

    def test_bounded_poll_budget(self):
        s=Store();stop=threading.Event();calls=[]
        class WX:
            def poll(self,c):
                calls.append(c)
                raise NetworkError("synthetic")
        with patch.object(core,"process"):
            with self.assertRaises(NetworkError):
                run_relay(s,object,WX,B,stop,backoff_base=.005,backoff_cap=.01,max_retries=2)
        self.assertEqual(calls,["initial"]*3)

    def test_concurrent_pause_takes_priority_over_send_error(self):
        s=Store();stop=threading.Event();entered=threading.Event();release=threading.Event()
        class WX:
            def poll(self,c):
                entered.set()
                if not release.wait(.8):raise AssertionError("test timeout")
                raise SessionPaused()
        def process(*a,**kw):
            self.assertTrue(entered.wait(.8));release.set()
            raise RuntimeError("ambiguous send result")
        with patch.object(core,"process",side_effect=process):
            with self.assertRaises(SessionPaused):
                run_relay(s,object,WX,B,stop)

    def test_retry_countdowns_independent(self):
        s=Store();stop=threading.Event();metrics=[];attempts=[]
        class WX:
            def poll(self,c):
                attempts.append(1)
                if len(attempts)==1:raise NetworkError("synthetic")
                stop.set()
                return {}
        with patch.object(core,"process"):
            run_relay(s,object,WX,B,stop,lambda k,p:metrics.append(p),
                      cycle_seconds=.01,backoff_base=1.12,backoff_cap=1.12)
        simultaneous=[m for m in metrics if m["wechat"]=="backoff" and m["gmail"]=="online"]
        self.assertTrue(any(m["wx_retry_in"]==2 for m in simultaneous))
        self.assertTrue(any(m["wx_retry_in"]==1 for m in simultaneous))
        self.assertTrue(all(m["retry_in"]==m["wx_retry_in"] for m in simultaneous))
        self.assertTrue(all(m["gmail_retry_in"]==0 for m in simultaneous))
        self.assertEqual(metrics[-1]["retry_in"],0)

    def test_mail_close_same_owner(self):
        s=Store();stop=threading.Event();release=threading.Event();closed=[]
        class M:
            def close(self):closed.append(threading.get_ident())
        class WX:
            def poll(self,c):release.wait(.7);return {}
        def processing(*a,**kw):stop.set();release.set()
        with patch.object(core,"process",side_effect=processing):
            run_relay(s,M,WX,B,stop)
        self.assertEqual(closed,[s.owner])

    def test_real_store_previous_reply_progresses_during_smtp_backoff(self):
        from demo import DemoWx, event
        from bridge import millis
        s=core.Store(":memory:",str.encode,bytes.decode)
        self.addCleanup(s.c.close)
        now=millis()
        s.activate_natural("fixture",now-10000,enable=True)
        msgs=[event(create_time_ms=now-1000),event(message_id="2",create_time_ms=now-1000)]
        s.ingest({"get_updates_buf":"cur","msgs":msgs},"demo-owner","demo-bot",now)
        ready,queued=s.rows("queued")
        s.phase(ready["rid"],"queued","mail_sending")
        s.phase(ready["rid"],"mail_sending","mailed",thread="thread",sent_id="mid")
        stopped=threading.Event();sent=[];attempts=[]
        class Mail:
            def send(self,rid,body):
                attempts.append(rid);raise core.PreSendNetworkError("fixture")
            def reply(self,row):return ("reply","safe reply")
        class WX:
            def poll(self,c):stopped.wait(.5);return {}
            def send(self,c,t,rid):sent.append(rid);stopped.set();return "done"
        run_relay(s,Mail,WX,dict(owner="demo-owner",bot="demo-bot"),stopped,backoff_base=.5,cycle_seconds=.01)
        self.assertEqual(attempts,[queued["rid"]])
        self.assertEqual(sent,[ready["rid"]])
        self.assertEqual(s.rows("queued")[0]["rid"],queued["rid"])
        self.assertEqual(s.ingest({"get_updates_buf":"cur","msgs":msgs},"demo-owner","demo-bot",millis()),0)

    def test_distinct_queued_write_during_imap_backoff(self):
        from demo import event
        from bridge import millis
        s=core.Store(":memory:",str.encode,bytes.decode);self.addCleanup(s.c.close)
        now=millis();s.activate_natural("fixture",now-10000,enable=True)
        first=event(create_time_ms=now-1000)
        s.ingest({"get_updates_buf":"cur","msgs":[first]},"demo-owner","demo-bot",now)
        original=s.rows("queued")[0]["rid"]
        s.phase(original,"queued","mail_sending");s.phase(original,"mail_sending","mailed",thread="t",sent_id="m")
        stopped=threading.Event();read_failed=threading.Event();sent=[];reads=[]
        class Mail:
            def reply(self,row):
                reads.append(row["rid"]);read_failed.set();raise core.ReadNetworkError("fixture")
            def send(self,rid,body):
                sent.append(rid);stopped.set();return "fresh-thread","fresh-id"
        class WX:
            def poll(self,c):
                if c=="cur":
                    if not read_failed.wait(.7):raise AssertionError("no read attempt")
                    return {"get_updates_buf":"next","msgs":[event(message_id="fresh",create_time_ms=now-1000)]}
                stopped.wait(.7);return {}
        run_relay(s,Mail,WX,dict(owner="demo-owner",bot="demo-bot"),stopped,backoff_base=.5,cycle_seconds=.01)
        self.assertEqual(len(sent),1);self.assertNotEqual(sent[0],original)
        self.assertEqual(reads,[original])
        self.assertEqual(len(s.rows("mailed")),2)
