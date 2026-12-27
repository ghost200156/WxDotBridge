"""Synthetic diagnostics and proxy deadline checks; no real network."""
import ssl
import threading
import unittest
from unittest.mock import Mock,patch
from core import BridgeError
from gmail_net import Route,proxy_connect
from local_diagnostics import network_check,offline_check,TARGETS

class DiagnosticsTests(unittest.TestCase):
    def test_fixed_services_no_credential_or_application_data(self):
        conn=Mock()
        route=Route("socks5","127.0.0.1",7890)
        with patch("local_diagnostics.route_for",return_value=route) as choose, \
             patch("local_diagnostics.tls_tunnel",return_value=conn) as tunnel, \
             patch("local_diagnostics._direct_tls",return_value=conn) as direct, \
             patch("appmail.AppMail") as app,patch("mail.Mail") as oauth:
            emit=Mock()
            result=network_check(emit=emit)
            self.assertEqual(list(result),["smtp","imap","wechat"])
            self.assertEqual([c.args for c in choose.call_args_list],[("smtp.gmail.com",465),("imap.gmail.com",993)])
            self.assertEqual([(c.args[1],c.args[2]) for c in tunnel.call_args_list],[("smtp.gmail.com",465),("imap.gmail.com",993)])
            self.assertEqual(direct.call_args.args[:2],("ilinkai.weixin.qq.com",443))
            for c in tunnel.call_args_list:
                self.assertLessEqual(c.args[3],4)
                self.assertTrue(c.args[4].check_hostname)
                self.assertEqual(c.args[4].verify_mode,ssl.CERT_REQUIRED)
            self.assertEqual(conn.close.call_count,3)
            self.assertTrue(all(x["status"]=="ok" for x in result.values()))
            self.assertEqual(emit.call_count,3)
            app.assert_not_called();oauth.assert_not_called()
            conn.send.assert_not_called();conn.sendall.assert_not_called();conn.recv.assert_not_called()

    def test_safe_error_categories(self):
        route=Route("http","127.0.0.1",7890)
        with patch("local_diagnostics.route_for",return_value=route), \
             patch("local_diagnostics.tls_tunnel",side_effect=[BridgeError("gmail_tls_verification_failed"),BridgeError("gmail_proxy_connection_timeout")]), \
             patch("local_diagnostics._direct_tls",side_effect=OSError("secret.fake:5001")):
            result=network_check()
            self.assertEqual([v["status"] for v in result.values()],["certificate_error","timeout","network_error"])
            self.assertNotIn("secret",repr(result))
            self.assertNotIn("7890",repr(result))

    def test_cancel_skips_remaining_endpoints(self):
        cancel=threading.Event()
        with patch("local_diagnostics.route_for",return_value=None),patch("local_diagnostics._direct_tls") as direct:
            def emit(name,result):cancel.set()
            r=network_check(cancel,emit)
            self.assertEqual(r["smtp"]["status"],"ok")
            self.assertEqual(r["imap"]["status"],"cancelled")
            self.assertEqual(r["wechat"]["status"],"cancelled")
            direct.assert_called_once()

    def test_offline_does_not_connect(self):
        with patch("local_diagnostics.route_status",return_value="direct"),patch("socket.socket") as sock,patch("socket.getaddrinfo") as dns:
            r=offline_check();self.assertEqual(r["gmail_route"],"direct")
            sock.assert_not_called();dns.assert_not_called()

    def test_deadline_bounds_fragmented_proxy(self):
        sock=Mock()
        sock.recv.side_effect=[b"\x05",b"\x00",b"\x05",b"\x00"]
        # Deadline expires during fragmented proxy handshake, without resetting full timeout.
        with patch("gmail_net.socket.create_connection",return_value=sock),patch("gmail_net.time.monotonic",side_effect=[0,0,0.9,1.1]):
            with self.assertRaisesRegex(BridgeError,"gmail_proxy_connection_timeout"):
                proxy_connect(Route("socks5","127.0.0.1",7890),"smtp.gmail.com",465,1.0)
            sock.close.assert_called_once()
            self.assertEqual(sock.recv.call_count,1)

if __name__=="__main__":unittest.main()

