import base64
import json
import unittest
from unittest.mock import patch, Mock
import urllib.error
import weixin as wx
from core import BridgeError

RID='a'*32
BIND={'owner':'mock-private-owner','bot':'mock-bot','base':wx.DEFAULT_BASE,'token':'fixture-only-never-use'}
CONFIRMED={'status':'confirmed','ilink_user_id':BIND['owner'],'ilink_bot_id':BIND['bot'],
           'baseurl':BIND['base'],'bot_token':BIND['token']}

class WeixinTests(unittest.TestCase):
    def test_origins(self):
        self.assertEqual(wx.allowed_base('https://ilinkai.weixin.qq.com:443/'),wx.DEFAULT_BASE)
        for bad in ('http://ilinkai.weixin.qq.com','https://ilinkai.weixin.qq.com.evil.test',
                    'https://weixin.qq.com@evil.test','https://evil.test/ilinkai.weixin.qq.com',
                    'https://ilinkai.weixin.qq.com:8443','https://ilinkai.weixin.qq.com/elsewhere',
                    'https://.weixin.qq.com','https://foo..weixin.qq.com',
                    'https://ilinkai.weixin.qq.com?q=a','https://ilinkai.weixin.qq.com#x'):
            with self.subTest(bad=bad):
                with self.assertRaises(BridgeError): wx.allowed_base(bad)

    def test_public_headers_without_token(self):
        poll_headers = wx.headers(post=False)
        for forbidden in ('X-WECHAT-UIN','Authorization','AuthorizationType'):
            self.assertNotIn(forbidden,poll_headers)
        h = wx.headers()
        self.assertNotIn('Authorization',h)
        self.assertEqual(h['AuthorizationType'],'ilink_bot_token')
        self.assertTrue(0 <= int(base64.b64decode(h['X-WECHAT-UIN'])) < 2**32)
        self.assertEqual(h['iLink-App-Id'],'bot')
        self.assertEqual(h['iLink-App-ClientVersion'],str((3<<16)|1))

    @patch('weixin.request')
    def test_poll_and_send_exact_owner(self, req):
        req.side_effect=[{'ret':0,'msgs':[],'get_updates_buf':'new'},{'ret':0}]
        client=wx.WX(BIND)
        self.assertEqual(client.poll('old')['get_updates_buf'],'new')
        self.assertEqual(req.call_args.kwargs['body']['get_updates_buf'],'old')
        client.send('ctx-1','模拟回复',RID)
        self.assertEqual(req.call_args.args,(wx.DEFAULT_BASE,'sendmessage'))
        payload=req.call_args.kwargs['body']
        self.assertEqual(payload['base_info']['bot_agent'],'WxDotBridge/0.1.0')
        self.assertEqual(payload['msg']['to_user_id'],BIND['owner'])
        self.assertEqual(payload['msg']['context_token'],'ctx-1')
        self.assertEqual(payload['msg']['client_id'],'wxd-'+RID)
        self.assertEqual(payload['msg']['item_list'],[{'type':1,'text_item':{'text':'模拟回复'}}])
        self.assertEqual(req.call_args.kwargs['token'],BIND['token'])

    @patch('weixin.request')
    def test_live_observed_retless_empty_poll_shape(self,req):
        # Structure only from valid real response; no authentic cursor or data.
        req.return_value={"msgs":[],"get_updates_buf":"synthetic-next","sync_buf":"synthetic-legacy"}
        client=wx.WX(BIND)
        self.assertEqual(client.poll(""),req.return_value)
        self.assertEqual(req.call_count,1)
        # Same schema with a synthetic message is allowed; core owns identity checks.
        req.return_value={"msgs":[{"message_id":"demo-id"}],"get_updates_buf":"synthetic-next"}
        self.assertEqual(len(client.poll("synthetic-old")["msgs"]),1)
        req.return_value={"errcode":0,"msgs":[],"get_updates_buf":"synthetic-next"}
        self.assertEqual(client.poll("")["errcode"],0)

    @patch('weixin.request')
    def test_poll_rejects_errors_or_unknown_envelopes(self,req):
        base={"msgs":[],"get_updates_buf":"synthetic-next"}
        for bad in ({**base,"ret":-2},{**base,"errcode":-3},{**base,"ret":None},
                    {**base,"errcode":"0"},{**base,"ret":False},{**base,"errmsg":"error"},
                    {},{"msgs":[]},{"get_updates_buf":"cursor"},
                    {"msgs":[],"get_updates_buf":""},{"msgs":[{}],"get_updates_buf":""},
                    {"msgs":"bad","get_updates_buf":"cursor"}):
            with self.subTest(keys=sorted(bad)):
                req.return_value=bad
                with self.assertRaises(BridgeError):wx.WX(BIND).poll("")
        req.return_value={**base,"errcode":-14}
        with self.assertRaises(wx.SessionPaused):wx.WX(BIND).poll("")

    @patch('weixin.request')
    def test_send_retless_valid_poll_is_still_not_send_ack(self,req):
        req.return_value={"msgs":[],"get_updates_buf":"synthetic-next"}
        with self.assertRaises(BridgeError):wx.WX(BIND).send("ctxt","hello",RID)
        self.assertEqual(req.call_count,1)

    @patch('weixin.request')
    def test_invalid_reply_no_requests(self, req):
        client=wx.WX(BIND)
        for args in (('', 'x', RID),('ctx','',RID),('ctx','中'*601,RID),('ctx','x','other')):
            with self.subTest(args=args):
                with self.assertRaises(BridgeError): client.send(*args)
        req.assert_not_called()

    @patch('weixin.request')
    def test_send_errors_not_retried(self, req):
        client=wx.WX(BIND)
        req.return_value={'errmsg':'sensitive remote value'} # Missing explicit success.
        with self.assertRaisesRegex(BridgeError,'^wechat_server_rejected_or_uncertain$'):
            client.send('ctx','hello',RID)
        self.assertEqual(req.call_count,1)
        req.side_effect=wx.NetworkError('wechat_network_failed')
        with self.assertRaises(wx.NetworkError):client.send('ctx','hello',RID)
        self.assertEqual(req.call_count,2)

    @patch('weixin.request')
    def test_pause_blocks_further_calls(self, req):
        req.return_value={'ret':0,'errcode':-14}
        client=wx.WX(BIND)
        with self.assertRaises(wx.SessionPaused):client.poll('')
        with self.assertRaises(wx.SessionPaused):client.send('ctx','hello',RID)
        self.assertEqual(req.call_count,1)

    @patch('weixin.time.sleep')
    @patch('weixin.getpass.getpass',return_value='123456')
    @patch('weixin.print_qr')
    @patch('weixin.request')
    @patch('builtins.input',side_effect=['OWN','BIND'])
    def test_pair_pin_cleaned_and_explicit_local_binding(self,inp,req,printer,pin,sleep):
        req.side_effect=[{'qrcode':'fake-qr-secret','qrcode_img_content':'fixture-qr'},
            {'status':'confirmed_but_need_verifycode'}, {'status':'scaned'}, CONFIRMED]
        self.assertEqual(wx.pair(),BIND)
        printer.assert_called_once_with('fixture-qr')
        self.assertEqual(inp.call_count,2)
        self.assertEqual(pin.call_count,1)
        calls=req.call_args_list
        self.assertEqual(calls[0].kwargs['body']['local_token_list'],[])
        self.assertEqual(calls[1].kwargs['query'],{'qrcode':'fake-qr-secret'})
        self.assertEqual(calls[2].kwargs['query'],{'qrcode':'fake-qr-secret','verify_code':'123456'})
        self.assertEqual(calls[3].kwargs['query'],{'qrcode':'fake-qr-secret'})
        self.assertTrue(all('token' not in item.kwargs for item in calls))

    @patch('weixin.print_qr')
    @patch('weixin.request')
    @patch('builtins.input',side_effect=['OWN','NO'])
    def test_pair_cancelled(self,inp,req,printer):
        req.side_effect=[{'qrcode':'test','qrcode_img_content':'test'},CONFIRMED]
        with self.assertRaisesRegex(BridgeError,'wechat_pair_cancelled'):wx.pair()

    @patch('weixin.print_qr')
    @patch('weixin.request')
    @patch('builtins.input',return_value='OWN')
    def test_pair_fail_closed_redirection_and_pin_lock(self,inp,req,printer):
        for bad in ({'status':'scaned_but_redirect','redirect_host':'evil.test'}, {'status':'verify_code_blocked'},
                    {'status':'binded_redirect'}, {'status':'expired'}, {'status':'confirmed','ilink_user_id':'missing-other-fields'}):
            with self.subTest(bad=bad):
                req.reset_mock(); req.side_effect=[{'qrcode':'test','qrcode_img_content':'test'},bad]
                with self.assertRaises(BridgeError):wx.pair()
                self.assertEqual(req.call_count,2)

    @patch('weixin.urllib.request.build_opener')
    def test_http_redirect_not_followed(self, factory):
        opener=factory.return_value
        opener.open.side_effect=urllib.error.HTTPError(wx.DEFAULT_BASE+'/ilink/bot/sendmessage',302,'bad',{},None)
        with self.assertRaisesRegex(BridgeError,'^wechat_http_failed$'):
            wx.request(wx.DEFAULT_BASE,'sendmessage',body={'x':'y'},token=BIND['token'])
        req=opener.open.call_args.args[0]
        self.assertEqual(req.full_url,wx.DEFAULT_BASE+'/ilink/bot/sendmessage')
        self.assertEqual(req.get_method(),'POST')
        self.assertEqual(json.loads(req.data),{'x':'y'})
        self.assertTrue(any(isinstance(x,wx._NoRedirect) for x in factory.call_args.args))
        self.assertEqual(opener.open.call_count,1)

if __name__=='__main__': unittest.main()
