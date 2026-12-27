
import errno
import socket
import ssl
import unittest
from unittest.mock import patch
import urllib.error
from core import BridgeError
import weixin as wx

class WeixinNetworkClassificationTests(unittest.TestCase):
    def simulate(self,error,expected,label,*,retryable):
        with patch("weixin.urllib.request.build_opener") as factory:
            opener=factory.return_value
            opener.open.side_effect=error
            with self.assertRaises(expected) as caught:
                wx.request(wx.DEFAULT_BASE,"getupdates",body={"get_updates_buf":""},token="fixture-only")
            self.assertEqual(str(caught.exception),label)
            self.assertEqual(isinstance(caught.exception,wx.NetworkError),retryable)
            self.assertEqual(opener.open.call_count,1)
    def test_tls_errors_are_permanent(self):
        for error in (ssl.SSLCertVerificationError(1,"sensitive certificate details"),
                      ssl.SSLError(1,"sensitive SSL protocol details")):
            for wrapped in (error,urllib.error.URLError(error)):
                with self.subTest(type=type(error).__name__):
                    self.simulate(wrapped,BridgeError,"wechat_tls_failed",retryable=False)
    def test_invalid_dns_is_permanent(self):
        self.simulate(urllib.error.URLError(socket.gaierror(socket.EAI_NONAME,"private host")),BridgeError,"wechat_dns_failed",retryable=False)
    def test_transient_dns_timeout_and_reset(self):
        for error in (TimeoutError("private timeout"),ConnectionResetError("private reset"),
                      OSError(errno.ENETUNREACH,"private network"),
                      socket.gaierror(socket.EAI_AGAIN,"private DNS")):
            for wrapped in (error,urllib.error.URLError(error)):
                with self.subTest(type=type(error).__name__):
                    self.simulate(wrapped,wx.NetworkError,"wechat_network_failed",retryable=True)
    def test_unknown_os_or_url_error_is_permanent(self):
        for error in (OSError(errno.EINVAL,"private argument"),urllib.error.URLError("private reason")):
            self.simulate(error,BridgeError,"wechat_transport_failed",retryable=False)
    def test_auth_http_is_permanent(self):
        for code in (401,403):
            self.simulate(urllib.error.HTTPError(wx.DEFAULT_BASE,code,"private response",{},None),BridgeError,"wechat_http_failed",retryable=False)

if __name__=="__main__":unittest.main()
