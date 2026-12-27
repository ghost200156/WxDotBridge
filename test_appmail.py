"""All credentials and email fixtures synthetic. Socket constructors mocked."""
import contextlib
import io
import json
import re
import smtplib
import ssl
import unittest
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser, BytesHeaderParser
from unittest.mock import Mock,patch
import appmail
from appmail import AppMail, MODE, _message_id
from core import BridgeError, Store, process
from demo import DemoWx, NOW,event

OWNER="owner@gmail.com"
DOT="bot@unit.dotmail.com"
CFG=dict(owner_email=OWNER,dot_email=DOT)
FAKE="synthetic0000000"
RID="a"*32
PARENT=_message_id(OWNER,RID)
JOB={"rid":RID,"thread":MODE,"sent_id":PARENT}
AUTH="mx.google.com; dkim=pass header.i=@unit.dotmail.com; dmarc=pass header.from=unit.dotmail.com"

def fixture(rid=RID,changes=None,extra=None,body="答复成功\n\nOn Yesterday wrote:\n> 原问题"):
    m=EmailMessage(policy=policy.SMTP)
    pairs=[
        ("Delivered-To",OWNER),
        ("Received","from service.unit.dotmail.com by mx.google.com with ESMTPS id sample; Sun, 01 Jan 2023 00:00:00 +0000"),
        ("Received-SPF","pass"),
        ("Authentication-Results",AUTH),
        ("From",DOT),("To",OWNER),("Subject","Re: [WXD:"+rid+"]"),
        ("In-Reply-To",_message_id(OWNER,rid)),("References",_message_id(OWNER,rid)),
        ("Message-ID","<reply@unit.dotmail.com>")]
    for k,v in pairs:
        v=(changes or {}).get(k,v)
        if v is not None:m[k]=v
    for k,v in extra or []:m[k]=v
    m.set_content(body)
    return m.as_bytes()

def literal(raw,uid=b"10",header=False):
    part=raw.split(b"\r\n\r\n",1)[0]+b"\r\n\r\n" if header else raw
    marker=b"BODY[HEADER.FIELDS (FROM TO)]<0>" if header else b"BODY[]<0>"
    meta=b"1 (UID "+uid+b" RFC822.SIZE "+str(len(raw)).encode()+b" "+marker+b" {"+str(len(part)).encode()+b"}"
    return ("OK",[(meta,part),b")"])

class AppMailTests(unittest.TestCase):
    def setUp(self):
        # Keep protocol mock tests deterministic regardless of the user's system proxy.
        route=patch("appmail.route_for",return_value=None)
        route.start();self.addCleanup(route.stop)

    def make(self):
        return AppMail(CFG,None,password=FAKE,verify=False)

    def connection(self,raw=None,uid=b"10"):
        raw=raw or fixture()
        c=Mock()
        c.login.return_value=("OK",[b""])
        c.select.return_value=("OK",[b"20"])
        c.uid.side_effect=[("OK",[uid]),literal(raw,uid,True),literal(raw,uid,False)]
        return c

    def test_smtp_fixed_tls_envelope_and_id(self):
        with patch("appmail.smtplib.SMTP_SSL") as conn:
            sock=conn.return_value
            sock.send_message.return_value={}
            self.assertEqual((MODE,PARENT),self.make().send(RID,"test text"))
            self.assertEqual(conn.call_args.args,("smtp.gmail.com",465))
            ctx=conn.call_args.kwargs["context"]
            self.assertTrue(ctx.check_hostname)
            self.assertEqual(ctx.verify_mode,ssl.CERT_REQUIRED)
            sock.login.assert_called_once_with(OWNER,FAKE)
            msg=sock.send_message.call_args.args[0]
            self.assertEqual(sock.send_message.call_args.kwargs,dict(from_addr=OWNER,to_addrs=[DOT]))
            self.assertEqual(str(msg["Subject"]),"[WXD:"+RID+"]")
            self.assertEqual(str(msg["Message-ID"]),PARENT)
            self.assertEqual(str(msg["From"]),OWNER)
            self.assertEqual(str(msg["To"]),DOT)

    def test_single_attempt_unknown(self):
        with patch("appmail.smtplib.SMTP_SSL") as conn:
            conn.return_value.send_message.side_effect=TimeoutError
            with self.assertRaisesRegex(BridgeError,"outcome_unknown"):
                self.make().send(RID,"text")
            self.assertEqual(conn.return_value.send_message.call_count,1)
        with patch("appmail.smtplib.SMTP_SSL") as conn:
            conn.return_value.login.side_effect=smtplib.SMTPAuthenticationError(535,b"not accepted")
            with self.assertRaisesRegex(BridgeError,"app_password_rejected"):
                self.make().send(RID,"text")
            conn.return_value.send_message.assert_not_called()

    def test_readonly_exact_search_then_peek(self):
        c=self.connection()
        with patch("appmail.imaplib.IMAP4_SSL",return_value=c) as conn:
            self.assertEqual(("10","答复成功"),self.make().reply(JOB))
            self.assertEqual(conn.call_args.args,("imap.gmail.com",993))
            self.assertTrue(conn.call_args.kwargs["ssl_context"].check_hostname)
            self.assertEqual(conn.call_args.kwargs["timeout"],appmail.TIMEOUT)
            c.select.assert_called_once_with("INBOX",readonly=True)
            self.assertEqual(c.uid.call_count,3)
            search,headers,body=[x.args for x in c.uid.call_args_list]
            self.assertEqual(search[0],"SEARCH")
            self.assertIn('"'+DOT+'"',search)
            self.assertIn('"[WXD:'+RID+']"',search)
            self.assertIn('"'+PARENT+'"',search)
            self.assertIn("BODY.PEEK[HEADER.FIELDS",headers[-1])
            self.assertIn("BODY.PEEK[]",body[-1])
            c.close.assert_not_called()
            c.store.assert_not_called()

    def test_impostors_get_headers_only(self):
        bad=[
            {"From":"bad@unit.dotmail.com"},
            {"To":"other@gmail.com"},
            {"To":OWNER+", other@gmail.com"},
            {"Subject":"Re: [WXD:"+"b"*32+"]"},
            {"In-Reply-To":"<other@example.com>"},
            {"References":"<other@example.com>"},
            {"Authentication-Results":"attacker.example; dmarc=pass header.from=unit.dotmail.com"},
            {"Authentication-Results":"mx.google.com; dmarc=fail header.from=unit.dotmail.com"},
            {"Authentication-Results":"mx.google.com; dmarc=pass header.from=other.dotmail.com"},
            {"Delivered-To":"other@gmail.com"},
            {"Received":None},
        ]
        for changes in bad:
            with self.subTest(keys=list(changes)):
                c=self.connection(fixture(changes=changes))
                with patch("appmail.imaplib.IMAP4_SSL",return_value=c):
                    self.assertIsNone(self.make().reply(JOB))
                    self.assertEqual(c.uid.call_count,2)
        for extra in [[("Cc","other@gmail.com")],[("Bcc","other@gmail.com")],
                      [("Sender","other@gmail.com")],[("Authentication-Results",AUTH)],
                      [("Auto-Submitted","auto-replied")]]:
            with self.subTest(extra=extra[0][0]):
                c=self.connection(fixture(extra=extra))
                with patch("appmail.imaplib.IMAP4_SSL",return_value=c):
                    self.assertIsNone(self.make().reply(JOB))
                    self.assertEqual(c.uid.call_count,2)

    def test_real_observed_dotmail_organization_auth_shape(self):
        auth="mx.google.com; dkim=pass header.i=@dotmail.com header.s=fixture; dkim=pass header.i=@cloudflare-smtp.com header.b=fixture; spf=pass smtp.mailfrom=fixture.example; dmarc=pass (p=REJECT sp=REJECT dis=NONE) header.from=dotmail.com"
        c=self.connection(fixture(changes={"Authentication-Results":auth}))
        with patch("appmail.imaplib.IMAP4_SSL",return_value=c):
            self.assertEqual(("10","答复成功"),self.make().reply(JOB))
            self.assertEqual(c.uid.call_count,3)
        for changes in ({"From":"other@unit.dotmail.com"},{"In-Reply-To":"<unrelated@example.com>"},{"Subject":"Re: other"},
                        {"Authentication-Results":"mx.google.com; dkim=pass header.i=@cloudflare-smtp.com; dmarc=pass header.from=dotmail.com"},
                        {"Authentication-Results":"mx.google.com; dkim=pass (header.i=@dotmail.com) header.i=@evil.example; dmarc=pass header.from=dotmail.com"},
                        {"Received":None}):
            with self.subTest(keys=list(changes)):
                c=self.connection(fixture(changes={"Authentication-Results":auth,**changes}))
                with patch("appmail.imaplib.IMAP4_SSL",return_value=c):
                    self.assertIsNone(self.make().reply(JOB))
                    self.assertEqual(c.uid.call_count,2)

    def test_full_body_reverified(self):
        c=self.connection()
        c.uid.side_effect=[("OK",[b"10"]),literal(fixture(),header=True),literal(fixture(changes={"From":"bad@unit.dotmail.com"}))]
        with patch("appmail.imaplib.IMAP4_SSL",return_value=c):
            self.assertIsNone(self.make().reply(JOB))
            self.assertEqual(c.uid.call_count,3)

    def test_invalid_uid_or_receipt_no_body(self):
        with patch("appmail.imaplib.IMAP4_SSL") as conn:
            with self.assertRaises(BridgeError):self.make().reply({**JOB,"sent_id":"fake"})
            conn.assert_not_called()
        c=self.connection()
        c.uid.side_effect=[("OK",[b"10"]),literal(fixture(),uid=b"99",header=True)]
        with patch("appmail.imaplib.IMAP4_SSL",return_value=c):
            with self.assertRaises(BridgeError):self.make().reply(JOB)
        self.assertEqual(c.uid.call_count,2)

    def test_login_hidden_format_and_store(self):
        s=Store(":memory:",str.encode,bytes.decode)
        try:
            with patch("appmail.sys.stdin.isatty",return_value=False),patch("appmail.getpass.getpass") as prompt:
                with self.assertRaises(BridgeError):appmail.login(CFG,s)
                prompt.assert_not_called()
            with patch("appmail.sys.stdin.isatty",return_value=True),patch("appmail.sys.stdout.isatty",return_value=True),\
                    patch("appmail.getpass.getpass",return_value="syn t he tic 0000000") as prompt,patch.object(AppMail,"verify") as verify,contextlib.redirect_stdout(io.StringIO()) as out:
                # redirect_stdout replaces isatty; allow it explicitly for the synthetic test.
                out.isatty=lambda: True
                appmail.login(CFG,s)
                self.assertNotIn(FAKE,out.getvalue())
                prompt.assert_called_once()
                verify.assert_called_once()
            self.assertEqual(s.get("mail_transport"),"app-password")
            rec=json.loads(s.get("gmail_app_password"))
            self.assertEqual(rec["password"],FAKE)
            with self.assertRaises(BridgeError):AppMail({**CFG,"owner_email":"another@gmail.com"},s,verify=False)
            with self.assertRaises(BridgeError):AppMail({**CFG,"dot_email":"bad@example.com"},s,verify=False)
        finally:s.c.close()

    def test_engine_mock_e2e_and_replay(self):
        store=Store(":memory:",str.encode,bytes.decode)
        try:
            store.configure("synthetic",NOW-10000)
            incoming={"get_updates_buf":"next","msgs":[event()]}
            store.ingest(incoming,"demo-owner","demo-bot",NOW)
            rid=store.rows("queued")[0]["rid"]
            m=self.make();w=DemoWx()
            answer=fixture(rid=rid)
            c=self.connection(answer)
            with patch("appmail.smtplib.SMTP_SSL") as sm,patch("appmail.imaplib.IMAP4_SSL",return_value=c):
                sm.return_value.send_message.return_value={}
                process(store,m,w,lambda:NOW)
                self.assertEqual(len(w.out),1)
                self.assertEqual(w.out[0][1],"答复成功")
                self.assertEqual(store.ingest(incoming,"demo-owner","demo-bot",NOW),0)
                process(store,m,w,lambda:NOW)
                self.assertEqual(len(w.out),1)
                self.assertEqual(sm.return_value.send_message.call_count,1)
        finally:store.c.close()
