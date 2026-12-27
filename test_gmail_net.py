"""Network routing tests; all socket operations mocked."""
import ssl,struct,unittest
from unittest.mock import Mock,patch
from core import BridgeError
from gmail_net import Route,parse_route,route_for,proxy_connect,tls_tunnel,smtp_client,imap_client

class FakeSocket:
    def __init__(self,data):
        self.data=bytearray(data);self.sent=[];self.closed=False
    def recv(self,n):
        # Arbitrary fragmentation, including one byte at a time.
        n=min(n,2,len(self.data));v=bytes(self.data[:n]);del self.data[:n];return v
    def sendall(self,data):self.sent.append(data)
    def settimeout(self,value):self.timeout=value
    def close(self):self.closed=True

class GmailNetTests(unittest.TestCase):
    def test_default_system_socks_and_direct_and_bypass(self):
        with patch("gmail_net.urllib.request.proxy_bypass",return_value=False), \
             patch("gmail_net.urllib.request.getproxies",return_value={"all":"socks5://127.0.0.1:43210","https":"http://127.0.0.1:1"}):
            self.assertEqual(route_for("smtp.gmail.com",465),Route("socks5","127.0.0.1",43210))
        with patch("gmail_net.urllib.request.proxy_bypass",return_value=False),patch("gmail_net.urllib.request.getproxies",return_value={}):
            self.assertIsNone(route_for("imap.gmail.com",993))
        with patch("gmail_net.urllib.request.proxy_bypass",return_value=True):
            self.assertIsNone(route_for("smtp.gmail.com",465))
        with patch("gmail_net.urllib.request.proxy_bypass",return_value=False),patch("gmail_net.urllib.request.getproxies",return_value={"https":"http://localhost:5533"}):
            self.assertEqual(route_for("imap.gmail.com",993),Route("http","127.0.0.1",5533))
    def test_proxy_boundaries(self):
        for value in ["http://evil.example:8888","https://127.0.0.1:123","socks5://user:secret@127.0.0.1:7890",
                      "socks5://127.0.0.1:7890/path","socks5://127.0.0.2:7890","socks5://127.0.0.1","http://localhost:99999"]:
            with self.subTest(value=value), self.assertRaises(BridgeError):parse_route(value)
        self.assertEqual(parse_route("socks5h://[::1]:7890"),Route("socks5","::1",7890))
        with patch("gmail_net.socket.create_connection") as conn:
            with self.assertRaises(BridgeError):proxy_connect(Route("socks5","127.0.0.1",7890),"evil.example",443,20)
            conn.assert_not_called()
    def test_socks_fixed_domain_and_no_auth(self):
        sock=FakeSocket(b"\x05\x00\x05\x00\x00\x01\x7f\x00\x00\x01\x10\x01")
        with patch("gmail_net.socket.create_connection",return_value=sock) as c:
            self.assertIs(proxy_connect(Route("socks5","127.0.0.1",9876),"smtp.gmail.com",465,20),sock)
            c.assert_called_once_with(("127.0.0.1",9876),timeout=20)
            domain=b"smtp.gmail.com"
            self.assertEqual(sock.sent,[b"\x05\x01\x00",b"\x05\x01\x00\x03"+bytes([len(domain)])+domain+struct.pack("!H",465)])
    def test_no_auth_and_rejection_fail_closed(self):
        for data in [b"\x05\x02",b"\x05\x00\x05\x01\x00\x01",b"",b"\x05\x00\x05\x00\x01\x01"]:
            sock=FakeSocket(data)
            with patch("gmail_net.socket.create_connection",return_value=sock),self.assertRaises(BridgeError):
                proxy_connect(Route("socks5","127.0.0.1",7890),"smtp.gmail.com",465,20)
            self.assertTrue(sock.closed)
    def test_http_connect_no_proxy_auth(self):
        sock=FakeSocket(b"HTTP/1.1 200 Connection established\r\nX-No: sample\r\n\r\n")
        with patch("gmail_net.socket.create_connection",return_value=sock):
            self.assertIs(proxy_connect(Route("http","127.0.0.1",7890),"imap.gmail.com",993,20),sock)
        self.assertIn(b"CONNECT imap.gmail.com:993 HTTP/1.1",sock.sent[0]);self.assertNotIn(b"Authorization",sock.sent[0])
        sock=FakeSocket(b"HTTP/1.1 407 Auth required\r\n\r\n")
        with patch("gmail_net.socket.create_connection",return_value=sock),self.assertRaises(BridgeError):
            proxy_connect(Route("http","127.0.0.1",7890),"imap.gmail.com",993,20)
        self.assertTrue(sock.closed)
    def test_tls_verifies_original_gmail_hostname(self):
        route=Route("socks5","127.0.0.1",7890);s=Mock()
        ctx=Mock(check_hostname=True,verify_mode=ssl.CERT_REQUIRED)
        with patch("gmail_net.proxy_connect",return_value=s):
            self.assertIs(tls_tunnel(route,"smtp.gmail.com",465,20,ctx),ctx.wrap_socket.return_value)
            ctx.wrap_socket.assert_called_once_with(s,server_hostname="smtp.gmail.com")
            ctx.wrap_socket.side_effect=ssl.SSLCertVerificationError(1,"fake cert")
            with self.assertRaisesRegex(BridgeError,"gmail_tls_verification_failed"):
                tls_tunnel(route,"smtp.gmail.com",465,20,ctx)
            s.close.assert_called_once()
        ctx.check_hostname=False
        with patch("gmail_net.proxy_connect") as c,self.assertRaises(BridgeError):
            tls_tunnel(route,"smtp.gmail.com",465,20,ctx)
        c.assert_not_called()
    def test_unproxied_original_library_uses_exact_tls_context(self):
        ctx=Mock()
        with patch("gmail_net.smtplib.SMTP_SSL") as s,patch("gmail_net.imaplib.IMAP4_SSL") as i:
            smtp_client(None,"smtp.gmail.com",465,timeout=20,context=ctx)
            imap_client(None,"imap.gmail.com",993,timeout=20,ssl_context=ctx)
            s.assert_called_once_with("smtp.gmail.com",465,timeout=20,context=ctx)
            i.assert_called_once_with("imap.gmail.com",993,ssl_context=ctx,timeout=20)
