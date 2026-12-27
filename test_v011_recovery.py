"""Offline v0.11 recovery tests with no network, real accounts or credentials."""
import queue, threading, time, unittest
from unittest.mock import patch
import core
from bridge import millis
from relay_runtime import run_relay, retry_eligible
from weixin import NetworkError, SessionPaused

B={"owner":"fixture","bot":"fixture"}
QUEUED="a"*32
UNKNOWN="b"*32

class Recovery(unittest.TestCase):
    def setUp(self):
        self.s=core.Store(":memory:",str.encode,bytes.decode)
        self.s.configure("fixture-identity",millis()-1000)
        self.stop=threading.Event()
        self.metrics=[]
        self.events=[]
        self.addCleanup(self.s.c.close)
    def seed(self,rid,phase,created=None,body=b"fixture",ctx=b"fixture"):
        with self.s.tx():
            self.s.c.execute("INSERT INTO jobs(rid,dedup,created,phase,body,ctx) VALUES(?,?,?,?,?,?)",
                             (rid,rid,millis() if created is None else created,phase,body,ctx))
    def emit(self,kind,value):
        (self.metrics if kind=="runtime" else self.events).append(value)
    def wx(self):
        stop=self.stop
        class WX:
            def poll(self,cursor):
                stop.wait(.02)
                return {"get_updates_buf":cursor or ""}
        return WX
    def schedule(self,mail,**kw):
        return run_relay(self.s,mail,self.wx(),B,self.stop,self.emit,
                         cycle_seconds=.02,poll_gap=.01,**kw)

    def test_retry_eligibility_only_unattempted_payload_and_window(self):
        now=millis()
        for n,phase in enumerate(("queued","mail_unknown","wx_unknown","mail_sending","done","mailed",
                                   "media_queued","file_reply_ready","expired","cancelled","wx_accepted_unconfirmed"),1):
            rid=f"{n:032x}";self.seed(rid,phase,now)
            self.assertEqual(retry_eligible(self.s,rid,now),phase=="queued")
        for n,created,body in ((20,now-core.WINDOW*1000,b"a"),(21,now+1,b"a"),(22,now,None)):
            rid=f"{n:032x}";self.seed(rid,"queued",created,body)
            self.assertFalse(retry_eligible(self.s,rid,now))
        self.assertFalse(retry_eligible(self.s,"untrusted SQL-like data",now))

    def test_manual_wake_pre_send_only_preserves_unknown(self):
        self.seed(QUEUED,"queued")
        self.seed(UNKNOWN,"mail_unknown",body=None,ctx=None)
        requests=queue.Queue(maxsize=1)
        calls=[]
        class Mail:
            def send(inner,rid,body):
                calls.append(rid)
                if len(calls)==1:
                    requests.put_nowait(QUEUED)
                    raise core.PreSendNetworkError("offline")
                self.stop.set()
                return ("fixture-thread","fixture-mail")
            def reply(inner,j):return None
        start=time.monotonic()
        self.schedule(Mail,retry_requests=requests,continuous_recovery=True,
                      backoff_base=2.,backoff_cap=2.)
        self.assertLess(time.monotonic()-start,1.5)
        self.assertEqual(calls,[QUEUED,QUEUED])
        self.assertIn("retry_wake_requested",self.events)
        self.assertEqual(self.s.c.execute("SELECT phase FROM jobs WHERE rid=?",(UNKNOWN,)).fetchone()[0],"mail_unknown")
        self.assertEqual(self.s.c.execute("SELECT phase FROM jobs WHERE rid=?",(QUEUED,)).fetchone()[0],"mailed")

    def test_unsafe_manual_request_does_not_accelerate(self):
        self.seed(UNKNOWN,"mail_unknown",body=None,ctx=None)
        requests=queue.Queue(maxsize=1);requests.put_nowait(UNKNOWN)
        def process(*args,**kw):self.stop.set()
        with patch.object(core,"process",side_effect=process):
            self.schedule(object,retry_requests=requests,continuous_recovery=True)
        self.assertIn("retry_not_safe",self.events)
        self.assertEqual(self.s.c.execute("SELECT phase FROM jobs WHERE rid=?",(UNKNOWN,)).fetchone()[0],"mail_unknown")

    def test_continuous_typed_retry_exceeds_old_budget_and_recovers(self):
        calls=[]
        def mail():
            calls.append(1)
            if len(calls)<5:raise core.PreSendNetworkError("offline")
            return object()
        with patch.object(core,"process",side_effect=lambda *a,**k:self.stop.set()):
            self.schedule(mail,continuous_recovery=True,max_retries=1,backoff_base=.004,backoff_cap=.008)
        self.assertEqual(len(calls),5)
        self.assertEqual(self.metrics[-1]["retries"],4)
        self.assertGreaterEqual(self.metrics[-1]["reconnects"],1)

    def test_continuous_does_not_retry_fatal_or_pause(self):
        calls=[]
        def mail():
            calls.append(1)
            raise core.BridgeError("auth-not-retryable")
        with self.assertRaisesRegex(core.BridgeError,"auth-not-retryable"):
            self.schedule(mail,continuous_recovery=True,max_retries=1)
        self.assertEqual(calls,[1])

    def test_continuous_wx_poll_returns_after_extended_outage_but_obeys_pause(self):
        calls=[]
        class WX:
            def poll(inner,cursor):
                calls.append(cursor)
                if len(calls)<=4:raise NetworkError("offline")
                raise SessionPaused()
        with patch.object(core,"process"):
            with self.assertRaises(SessionPaused):
                run_relay(self.s,object,WX,B,self.stop,self.emit,
                          continuous_recovery=True,max_retries=1,backoff_base=.004,backoff_cap=.008)
        self.assertEqual(len(calls),5)
        self.assertFalse(any(t.name=="wx-read-poll" for t in threading.enumerate()))

    def test_route_change_closes_old_session_and_unsupported_waits(self):
        calls=[];closed=[];n=0
        class Mail:
            def __init__(inner):calls.append(threading.get_ident())
            def close(inner):closed.append(threading.get_ident())
        def route():
            nonlocal n
            n+=1
            if n==1:return ("direct",123)
            if n<=4:return ("unsupported",None)
            return ("socks5",234)
        def process(*args,**kw):
            if n<=4 and n>1:
                self.assertFalse(kw["send_mail"]);self.assertFalse(kw["read_mail"])
            if n>=5 and len(calls)==2:self.stop.set()
        with patch.object(core,"process",side_effect=process):
            self.schedule(Mail,route_probe=route,route_interval=.01,continuous_recovery=True)
        self.assertEqual(len(calls),2)
        self.assertGreaterEqual(len(closed),2)
        self.assertEqual(set(calls+closed),{threading.get_ident()})
        self.assertEqual(self.metrics[-1]["route_changes"],2)

    def test_long_gap_reopens_without_second_poller(self):
        opened=[];closed=[];run=[]
        class Mail:
            def __init__(inner):opened.append(1)
            def close(inner):closed.append(1)
        def process(*args,**kw):
            run.append(1)
            self.assertLessEqual(sum(t.name=="wx-read-poll" for t in threading.enumerate()),1)
            if len(run)==1:time.sleep(.04)
            elif len(opened)>1:self.stop.set()
        with patch.object(core,"process",side_effect=process):
            self.schedule(Mail,continuous_recovery=True,resume_gap=.025)
        self.assertEqual(len(opened),2)
        self.assertGreaterEqual(self.metrics[-1]["wake_recoveries"],1)
        self.assertFalse(any(t.name=="wx-read-poll" for t in threading.enumerate()))

if __name__=="__main__":unittest.main()
