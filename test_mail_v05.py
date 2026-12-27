"""v0.5 regression tests for long and unrenderable authenticated replies."""
import base64
import unittest
from unittest.mock import Mock,patch
from email.message import EmailMessage
from email import policy

from core import BridgeError
from mail import Mail,_plain_reply,LIMIT
from appmail import AppMail
from test_appmail import CFG,FAKE,JOB,fixture,literal
import test_mail as fixtures

class MailV05Tests(unittest.TestCase):
    def test_long_reply_not_silently_truncated_and_quotes_still_removed(self):
        text="long test line\n"*900+"TAIL_SHOULD_SURVIVE"
        msg=EmailMessage()
        msg.set_content(text+"\n\nOn Yesterday wrote:\n> do not relay original prompt")
        self.assertEqual(_plain_reply(msg.as_bytes(policy=policy.SMTP)),text)
        self.assertGreater(len(text),8000)
        with self.assertRaises(BridgeError):
            _plain_reply(b"Content-Type: text/plain\r\n\r\n"+b"a"*(LIMIT//2))

    def test_unrenderable_body_is_safe_rejection(self):
        for raw in (b"Content-Type: text/plain; charset=x-invalid\r\n\r\nabc",
                    b"Content-Type: text/plain; charset=utf-8\r\n\r\n\xff",
                    b"Content-Type: text/html\r\n\r\n<p>example</p>"):
            with self.subTest(raw=raw),self.assertRaises(BridgeError):
                _plain_reply(raw)

    def test_imap_skips_unrenderable_then_returns_valid(self):
        for bad in [fixture(body="bad candidate").replace(b'charset="utf-8"',b'charset="x-invalid"'),
                    fixture(body="bad candidate").replace(b"text/plain",b"text/html")]:
            with self.subTest(ctype=bad.split(b"Content-Type: ")[-1].split(b"\r\n")[0]):
                good=fixture(body="good candidate")
                c=Mock()
                c.login.return_value=("OK",[b""])
                c.select.return_value=("OK",[b"2"])
                c.uid.side_effect=[("OK",[b"10 11"]),literal(bad,b"10",True),
                                  literal(bad,b"10",False),literal(good,b"11",True),literal(good,b"11",False)]
                with patch("appmail.route_for",return_value=None),patch("appmail.imap_client",return_value=c):
                    app=AppMail(CFG,None,password=FAKE,verify=False)
                    self.assertEqual(("11","good candidate"),app.reply(JOB))
                    self.assertEqual(c.uid.call_count,5)
                    queries=[x.args for x in c.uid.call_args_list]
                    self.assertEqual(queries[1][1],b"10")
                    self.assertIn("BODY.PEEK[HEADER.FIELDS",queries[1][-1])
                    self.assertEqual(queries[3][1],b"11")
                    self.assertIn("BODY.PEEK[HEADER.FIELDS",queries[3][-1])
                    c.store.assert_not_called()

    def test_oauth_skips_unrenderable_then_returns_valid(self):
        for old,new in [(b'charset="utf-8"',b'charset="x-invalid"'),(b"text/plain",b"text/html")]:
            m=Mail.__new__(Mail);m.owner=fixtures.OWNER;m.dot=fixtures.DOT
            bad=fixtures.raw_reply(body="bad candidate")
            raw=base64.urlsafe_b64decode(bad["raw"])
            self.assertIn(old,raw)
            bad["raw"]=base64.urlsafe_b64encode(raw.replace(old,new)).decode("ascii")
            other={**fixtures.row(True),"id":"in2"}
            good={**fixtures.raw_reply(body="good candidate"),"id":"in2"}
            m._api=Mock(side_effect=[{"id":"thread","messages":[fixtures.row(),fixtures.row(True),other]},bad,good])
            self.assertEqual(("in2","good candidate"),m.reply({"thread":"thread","sent_id":"out","rid":fixtures.RID}))
            self.assertEqual([call.args for call in m._api.call_args_list],
                             [("GET","threads/thread"),("GET","messages/in"),("GET","messages/in2")])

if __name__=="__main__":unittest.main()

