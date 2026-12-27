"""Synthetic v0.3 network classification/batching tests; no sockets or credentials."""
import errno
import imaplib
import smtplib
import ssl
import unittest
from unittest.mock import Mock,patch

from appmail import AppMail, MODE, _message_id
from core import BridgeError,PreSendNetworkError,ReadNetworkError,RetryableNetworkError
from gmail_net import Route,proxy_connect
from test_appmail import CFG,FAKE,RID,JOB,DOT,fixture,literal

class AppMailV03Tests(unittest.TestCase):
    def setUp(self):
        self.m=AppMail(CFG,None,password=FAKE,verify=False)
        patcher=patch("appmail.route_for",return_value=None)
        patcher.start();self.addCleanup(patcher.stop)

    def test_pre_send_transient_and_verify(self):
        for error in [TimeoutError(),ConnectionResetError(),ssl.SSLEOFError(),
                      smtplib.SMTPServerDisconnected("Connection unexpectedly closed"),
                      BridgeError("gmail_proxy_connection_failed")]:
            for command in [lambda:self.m.send(RID,"body"),self.m.verify]:
                with self.subTest(error=type(error),command=command),patch("appmail.smtp_client",side_effect=error):
                    with self.assertRaises(PreSendNetworkError):command()

    def test_pre_send_fail_closed(self):
        for error in [ssl.SSLCertVerificationError(),ssl.SSLError(),
                      smtplib.SMTPAuthenticationError(535,b"rejected"),
                      smtplib.SMTPServerDisconnected("please run connect first"),
                      OSError(errno.EINVAL,"invalid"),
                      BridgeError("gmail_proxy_rejected"),BridgeError("gmail_local_proxy_required")]:
            with self.subTest(error=type(error)),patch("appmail.smtp_client",side_effect=error):
                with self.assertRaises(BridgeError) as got:self.m.send(RID,"body")
                self.assertNotIsInstance(got.exception,RetryableNetworkError)

    def test_login_interruption_and_never_retry_after_send(self):
        with patch("appmail.smtp_client") as connect:
            connect.return_value.login.side_effect=TimeoutError()
            with self.assertRaises(PreSendNetworkError):self.m.send(RID,"body")
            connect.return_value.send_message.assert_not_called()
        for error in [TimeoutError(),ConnectionResetError(),PreSendNetworkError("synthetic"),ReadNetworkError("synthetic"),
                      smtplib.SMTPAuthenticationError(535,b"rejected")]:
            with self.subTest(error=type(error)),patch("appmail.smtp_client") as connect:
                connect.return_value.send_message.side_effect=error
                with self.assertRaises(BridgeError) as got:self.m.send(RID,"body")
                self.assertNotIsInstance(got.exception,RetryableNetworkError)
                connect.return_value.send_message.assert_called_once()

    def test_proxy_eof_and_invalid_config_remain_distinct(self):
        sock=Mock()
        sock.recv.return_value=b""
        route=Route("socks5","127.0.0.1",7890)
        with patch("gmail_net.socket.create_connection",return_value=sock):
            with self.assertRaisesRegex(BridgeError,"gmail_proxy_connection_failed"):
                proxy_connect(route,"smtp.gmail.com",465,20)
        with patch("gmail_net.socket.create_connection",side_effect=ValueError):
            with self.assertRaisesRegex(BridgeError,"gmail_proxy_invalid_connection"):
                proxy_connect(route,"smtp.gmail.com",465,20)

    def connection(self):
        c=Mock()
        c.login.return_value=("OK",[b""])
        c.select.return_value=("OK",[b"2"])
        return c

    def test_imap_reads_and_fail_closed(self):
        for error in [TimeoutError(),ssl.SSLEOFError(),ConnectionResetError(),
                      imaplib.IMAP4.abort("command: UID => socket error: EOF"),
                      BridgeError("gmail_proxy_connection_failed")]:
            with self.subTest(error=type(error)),patch("appmail.imap_client",side_effect=error),patch("appmail.smtp_client"):
                with self.assertRaises(ReadNetworkError):self.m.reply(JOB)
                with self.assertRaises(ReadNetworkError):self.m.verify()
        for error in [ssl.SSLCertVerificationError(),imaplib.IMAP4.error("invalid credentials"),
                      imaplib.IMAP4.abort("unexpected response: b'MALFORMED'"),
                      imaplib.IMAP4.abort("socket error: unterminated line: b'bad'"),
                      BridgeError("gmail_local_proxy_required")]:
            with self.subTest(error=type(error)),patch("appmail.imap_client",side_effect=error):
                with self.assertRaises(BridgeError) as got:self.m.reply(JOB)
                self.assertNotIsInstance(got.exception,RetryableNetworkError)
        c=self.connection()
        c.uid.side_effect=TimeoutError()
        with patch("appmail.imap_client",return_value=c):
            with self.assertRaises(ReadNetworkError):list(self.m.reply_batch([JOB]))

    def test_batch_strict_queries_and_connection_reuse(self):
        c=self.connection()
        rid2="b"*32
        job2={**JOB,"rid":rid2,"sent_id":_message_id(CFG["owner_email"],rid2)}
        good=fixture()
        bad=fixture(rid=rid2,changes={"From":"other@unit.dotmail.com"})
        c.uid.side_effect=[("OK",[b"10"]),literal(good,header=True),literal(good),
                           ("OK",[b"11"]),literal(bad,uid=b"11",header=True)]
        with patch("appmail.imap_client",return_value=c) as connect:
            values=list(self.m.reply_batch([JOB,job2]))
            self.assertEqual(values[0][0],JOB)
            self.assertEqual(values[0][1][0],"10")
            self.assertEqual(values[1],(job2,None))
            connect.assert_called_once()
            c.select.assert_called_once_with("INBOX",readonly=True)
            search1,head1,body1,search2,head2=[x.args for x in c.uid.call_args_list]
            for q,j in [(search1,JOB),(search2,job2)]:
                self.assertEqual(q,("SEARCH",None,"FROM",'"'+DOT+'"',"HEADER","Subject",
                                    '"[WXD:'+j["rid"]+']"',"HEADER","In-Reply-To",'"'+j["sent_id"]+'"'))
            self.assertIn("BODY.PEEK[HEADER.FIELDS",head1[-1]);self.assertIn("BODY.PEEK[]",body1[-1])
            self.assertIn("BODY.PEEK[HEADER.FIELDS",head2[-1]);c.close.assert_not_called()
            c.store.assert_not_called();c.logout.assert_not_called()
            self.m.close();c.logout.assert_called_once()

    def test_empty_cancel_and_chunking(self):
        with patch("appmail.imap_client") as connect:
            self.assertEqual([],list(self.m.reply_batch([])))
            self.assertEqual([],list(self.m.reply_batch([JOB],stop=lambda:True)))
            connect.assert_not_called()
        first,second=self.connection(),self.connection()
        for c in (first,second):c.uid.return_value=("OK",[b""])
        with patch("appmail.imap_client",side_effect=[first,second]) as connect:
            self.assertEqual(31,len(list(self.m.reply_batch([JOB]*31))))
            self.assertEqual(connect.call_count,2)
            self.assertEqual(first.uid.call_count,30);self.assertEqual(second.uid.call_count,1)
            self.m.close();first.logout.assert_called_once();second.logout.assert_called_once()
        c=self.connection()
        c.uid.return_value=("OK",[b""])
        stopped=False
        with patch("appmail.imap_client",return_value=c) as connect:
            gen=self.m.reply_batch([JOB,JOB],stop=lambda:stopped)
            self.assertEqual((JOB,None),next(gen))
            stopped=True
            self.assertEqual([],list(gen))
            connect.assert_called_once();c.uid.assert_called_once();c.logout.assert_called_once()

    def test_cancel_between_search_and_header(self):
        c=self.connection()
        stopped=False
        def search(*args):
            nonlocal stopped
            stopped=True
            return ("OK",[b"10"])
        c.uid.side_effect=search
        with patch("appmail.imap_client",return_value=c):
            self.assertEqual([],list(self.m.reply_batch([JOB],stop=lambda:stopped)))
            c.uid.assert_called_once();c.logout.assert_called_once()

    def test_cross_cycle_reuse_expiry_idle(self):
        a,b=self.connection(),self.connection()
        a.uid.return_value=b.uid.return_value=("OK",[b""])
        with patch("appmail.imap_client",side_effect=[a,b]) as connect,patch("appmail.time.monotonic",return_value=100.0) as clock:
            for _ in range(4):
                self.assertEqual([(JOB,None)],list(self.m.reply_batch([JOB])))
            connect.assert_called_once();a.logout.assert_not_called()
            clock.return_value=130.0
            self.assertEqual([(JOB,None)],list(self.m.reply_batch([JOB])))
            self.assertEqual(connect.call_count,2);a.logout.assert_called_once()
            self.assertEqual([],list(self.m.reply_batch([])))
            b.logout.assert_called_once()
            self.m.close()
            b.logout.assert_called_once()

    def test_batch_count_cap_and_cached_loss(self):
        a,b=self.connection(),self.connection()
        a.uid.return_value=b.uid.return_value=("OK",[b""])
        with patch("appmail.imap_client",side_effect=[a,b]) as connect:
            for _ in range(8):list(self.m.reply_batch([JOB]))
            connect.assert_called_once();a.logout.assert_called_once()
            list(self.m.reply_batch([JOB]))
            self.assertEqual(connect.call_count,2)
            b.uid.side_effect=ConnectionResetError()
            with self.assertRaises(ReadNetworkError):list(self.m.reply_batch([JOB]))
            b.logout.assert_called_once();self.assertIsNone(self.m._session)

    def test_early_generator_close_and_active_guard(self):
        a=self.connection();a.uid.return_value=("OK",[b""])
        with patch("appmail.imap_client",return_value=a):
            g=self.m.reply_batch([JOB,JOB])
            self.assertEqual((JOB,None),next(g))
            with self.assertRaises(BridgeError):list(self.m.reply_batch([JOB]))
            g.close();a.logout.assert_called_once()
            self.assertIsNone(self.m._session)

if __name__=="__main__":unittest.main()

