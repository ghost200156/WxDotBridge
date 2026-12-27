"""Synthetic tests only; never opens an OAuth session or actual mailbox."""
import base64
import unittest
from copy import deepcopy
from email.message import EmailMessage
from email import policy
from unittest.mock import Mock

from core import BridgeError
from mail import Mail, _header_map, _reply_ok, _validate_client, _plain_reply, SCOPES

RID="a"*32
OWNER="owner@example.com"
DOT="dot@assistant.example"
SENT_MID="<original@example.com>"
SUBJ="[WXD:"+RID+"]"
AUTH="mx.google.com; dkim=pass header.i=@assistant.example; dmarc=pass (p=REJECT sp=REJECT dis=NONE) header.from=assistant.example"

def headers(reply=False):
    data=(
      [("From","Helper <"+DOT+">"),("To",OWNER),("Subject","Re: "+SUBJ),("Message-ID","<answer@assistant.example>"),
       ("References",SENT_MID),("In-Reply-To",SENT_MID),("Authentication-Results",AUTH)]
      if reply else [("From",OWNER),("To",DOT),("Subject",SUBJ),("Message-ID",SENT_MID)]
    )
    return [{"name":k,"value":v} for k,v in data]

def row(reply=False):
    return {"id":"in" if reply else "out","threadId":"thread","labelIds":["INBOX" if reply else "SENT"],
            "payload":{"headers":headers(reply)},"sizeEstimate":300}

def raw_reply(h=None,body="你好，收到！\n\nOn Yesterday wrote:\n> original prompt"):
    msg=EmailMessage()
    for item in h if h is not None else headers(True):
        msg[item["name"]]=item["value"]
    msg.set_content(body)
    return {
      "id":"in","threadId":"thread","labelIds":["INBOX"],
      "raw":base64.urlsafe_b64encode(msg.as_bytes(policy=policy.SMTP)).decode("ascii")
    }

class TestMail(unittest.TestCase):
    def make_mail(self,metadata=None,reply=None):
        m=Mail.__new__(Mail)
        m.owner,m.dot=OWNER,DOT
        m._api=Mock(side_effect=[
          metadata if metadata is not None else {"id":"thread","messages":[row(),row(True)]},
          reply if reply is not None else raw_reply(),
        ])
        return m

    def test_send_shape(self):
        m=Mail.__new__(Mail)
        m.owner,m.dot=OWNER,DOT
        m._api=Mock(return_value={"threadId":"thread","id":"out"})
        self.assertEqual(("thread","out"),m.send(RID,"测试正文"))
        self.assertEqual(m._api.call_count,1)
        args,kwargs=m._api.call_args
        self.assertEqual(args,("POST","messages/send"))
        from email.parser import BytesParser
        msg=BytesParser(policy=policy.default).parsebytes(base64.urlsafe_b64decode(kwargs["payload"]["raw"]))
        self.assertEqual(str(msg["From"]),OWNER)
        self.assertEqual(str(msg["To"]),DOT)
        self.assertEqual(str(msg["Subject"]),SUBJ)
        self.assertEqual(msg.get_content().strip(),"测试正文")

    def test_positive_body_and_receipt(self):
        m=self.make_mail()
        self.assertEqual(("in","你好，收到！"),m.reply({"thread":"thread","sent_id":"out","rid":RID}))
        self.assertEqual(m._api.call_count,2)
        self.assertEqual(m._api.call_args_list[0].args,("GET","threads/thread"))
        self.assertEqual(m._api.call_args_list[1].args,("GET","messages/in"))

    def test_impostor_never_download_body(self):
        bad=[
          ("From","evil@assistant.example"),   # same domain, different mailbox
          ("To","stranger@example.com"),
          ("To","owner@example.com, stranger@example.com"),
          ("Subject","Re: [WXD:"+"b"*32+"]"),
          ("In-Reply-To","<unrelated@assistant.example>"),
          ("References","<wrong@example.com>"),
          ("Authentication-Results","evil.example; dmarc=pass header.from=assistant.example"),
          ("Authentication-Results","mx.google.com; dmarc=fail header.from=assistant.example"),
          ("Authentication-Results","mx.google.com; dmarc=pass header.from=evil.example"),
          ("Authentication-Results","mx.google.com; dmarc=pass header.from=assistant.example.evil.example"),
          ("Authentication-Results","mx.google.com; dmarc=fail header.from=assistant.example; dmarc=pass header.from=assistant.example"),
        ]
        for key,value in bad:
            with self.subTest(key=key,value=value):
                candidate=row(True)
                for h in candidate["payload"]["headers"]:
                    if h["name"]==key:
                        h["value"]=value
                m=self.make_mail({"id":"thread","messages":[row(),candidate]})
                self.assertIsNone(m.reply({"thread":"thread","sent_id":"out","rid":RID}))
                self.assertEqual(m._api.call_count,1)
        for key,value in [("Cc","stranger@example.com"),("Bcc","stranger@example.com"),("Authentication-Results",AUTH),
                          ("Sender","evil@example.com"),("Reply-To","evil@example.com"),("Auto-Submitted","auto-replied")]:
            with self.subTest(key=key):
                candidate=row(True)
                candidate["payload"]["headers"].append({"name":key,"value":value})
                m=self.make_mail({"id":"thread","messages":[row(),candidate]})
                self.assertIsNone(m.reply({"thread":"thread","sent_id":"out","rid":RID}))
                self.assertEqual(m._api.call_count,1)

    def test_exact_dotmail_organization_alignment_only(self):
        from mail import _auth_results
        address="bot@unit.dotmail.com"
        dmarc="dmarc=pass (p=REJECT sp=REJECT dis=NONE) header.from=dotmail.com"
        good="dkim=pass header.i=@dotmail.com header.s=synthetic header.b=fixture"
        other="dkim=pass header.i=@cloudflare-smtp.com header.s=synthetic"
        def check(parts,target=address):
            return _auth_results({"authentication-results":["mx.google.com; "+"; ".join(parts)]},target)
        self.assertTrue(check([good,other,dmarc]))
        for parts in ([other,dmarc],["dkim=fail header.i=@dotmail.com",dmarc],
                      ["dkim=pass header.i=@dotmail.com.attacker.example",dmarc],
                      ["dkim=pass ( claim header.i=@dotmail.com ) header.i=@evil.example",dmarc],
                      ["dkim=pass note=\"fake header.i=@dotmail.com \"",dmarc],
                      ["dkim=pass header.i=@dotmail.com header.i=@evil.example",dmarc],
                      [good,"dmarc=fail header.from=dotmail.com"],
                      [good,"dmarc=pass header.from=dotmail.com.evil.example"]):
            with self.subTest(parts=parts):self.assertFalse(check(parts))
        self.assertFalse(check([good,dmarc],"bot@dotmail.com.evil.example"))
        self.assertFalse(check([good,dmarc],"bot@unrelated.example"))
        dup="mx.google.com; "+good+"; "+dmarc
        self.assertFalse(_auth_results({"authentication-results":[dup,dup]},address))

    def test_scope_receipt_and_thread_defense(self):
        good=row()
        good["id"]="some-other-sent-id"
        m=self.make_mail({"id":"thread","messages":[good,row(True)]})
        self.assertIsNone(m.reply({"thread":"thread","sent_id":"out","rid":RID}))
        self.assertEqual(m._api.call_count,1)
        m=self.make_mail({"id":"unexpected","messages":[row(),row(True)]})
        with self.assertRaises(BridgeError):
            m.reply({"thread":"thread","sent_id":"out","rid":RID})
        self.assertEqual(m._api.call_count,1)
        m=self.make_mail(reply={**raw_reply(),"threadId":"unexpected"})
        with self.assertRaises(BridgeError):
            m.reply({"thread":"thread","sent_id":"out","rid":RID})
        self.assertEqual(m._api.call_count,2)

    def test_body_headers_reverified(self):
        h=headers(True)
        h[0]["value"]="evil@assistant.example"
        m=self.make_mail(reply=raw_reply(h))
        self.assertIsNone(m.reply({"thread":"thread","sent_id":"out","rid":RID}))

    def test_invalid_client(self):
        info={"client_id":"123.apps.googleusercontent.com","auth_uri":"https://accounts.google.com/o/oauth2/auth",
              "token_uri":"https://oauth2.googleapis.com/token"}
        self.assertEqual({"installed":info},_validate_client({"installed":info}))
        for bad in [{"web":info},{"installed":{**info,"token_uri":"https://bad.example"}},
                    {"installed":{**info,"auth_uri":"https://bad.example"}}]:
            with self.assertRaises(BridgeError):
                _validate_client(bad)
        self.assertEqual(len(SCOPES),2)
        self.assertTrue(all(s.endswith(("gmail.send","gmail.readonly")) for s in SCOPES))

    def test_non_text_body(self):
        m=EmailMessage()
        m.set_content("<p>hello</p>",subtype="html")
        with self.assertRaises(BridgeError):
            _plain_reply(m.as_bytes())

if __name__=="__main__":
    unittest.main()

