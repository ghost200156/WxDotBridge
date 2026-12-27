"""Text-only Tencent iLink client. No unofficial desktop hooks or cross-account access.
Protocol reference: https://github.com/Tencent/openclaw-weixin/blob/main/docs/protocol_zh_CN.md
The documented client behavior is not a complete server compatibility contract.
"""
from __future__ import annotations
import base64
import getpass
import json
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
import ssl
import errno
import socket
from core import BridgeError

DEFAULT_BASE = 'https://ilinkai.weixin.qq.com'
CHANNEL_VERSION = '3.0.1/WxDotBridge-0.1.0'
BOT_AGENT = 'WxDotBridge/0.1.0'
APP_VERSION = str((3 << 16) | 1)
MAX_RESPONSE = 2 * 1024 * 1024

class SessionPaused(BridgeError):
    """Session pause required by Tencent; do not retry during the interval."""
    def __init__(self):
        super().__init__('wechat_session_paused_1h')

class NetworkError(BridgeError):
    pass

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

def allowed_base(value):
    # Only TLS with a trusted Tencent Weixin host, port 443, and origin-only URLs.
    if not isinstance(value, str) or len(value) > 256 or not re.fullmatch(r'https://[a-z0-9.-]+(?::443)?/?', value, flags=re.I):
        raise BridgeError('wechat_invalid_api_origin')
    try:
        parsed = urllib.parse.urlsplit(value)
        host = parsed.hostname
        if (not host or not host.endswith('.weixin.qq.com') or '..' in host or
                not re.fullmatch(r'(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+weixin\.qq\.com', host) or
                parsed.port not in (443, None) or parsed.username or parsed.password or
                parsed.path not in ('', '/') or parsed.query or parsed.fragment):
            raise ValueError
    except ValueError:
        raise BridgeError('wechat_invalid_api_origin') from None
    return 'https://' + host

def safe_string(value, maxlen):
    return isinstance(value, str) and 0 < len(value) <= maxlen and not any(ord(c) < 32 or ord(c) == 127 for c in value)

def headers(token=None, *, post=True):
    out = {'iLink-App-Id': 'bot', 'iLink-App-ClientVersion': APP_VERSION,
           'Accept': 'application/json', 'User-Agent': BOT_AGENT}
    if post:
        out.update({'Content-Type': 'application/json', 'AuthorizationType': 'ilink_bot_token',
                    'X-WECHAT-UIN': base64.b64encode(str(secrets.randbits(32)).encode('ascii')).decode('ascii')})
    if token is not None:
        if not safe_string(token, 16384) or not token.isascii() or re.search(r'\s', token):
            raise BridgeError('wechat_invalid_token')
        out['Authorization'] = 'Bearer ' + token
    return out

_TRANSIENT_ERRNOS = {
    errno.ECONNRESET, errno.ECONNREFUSED, errno.ECONNABORTED, errno.ETIMEDOUT,
    errno.ENETDOWN, errno.ENETUNREACH, errno.EHOSTUNREACH, errno.EPIPE,
    # Windows WSA equivalent codes may be exposed via errno or winerror.
    10050, 10051, 10053, 10054, 10060, 10061, 10065,
}

def _network_failure(exc):
    """Classify precisely, never use untrusted error text or bypass TLS."""
    reason=exc.reason if isinstance(exc,urllib.error.URLError) else exc
    if isinstance(reason,ssl.SSLError):
        # Includes certificate errors and deterministic protocol failures.
        return BridgeError("wechat_tls_failed")
    if isinstance(reason,socket.gaierror):
        if reason.errno in (socket.EAI_AGAIN,11002):
            return NetworkError("wechat_network_failed")
        return BridgeError("wechat_dns_failed")
    if isinstance(reason,(TimeoutError,ConnectionError)):
        return NetworkError("wechat_network_failed")
    if isinstance(reason,OSError) and (reason.errno in _TRANSIENT_ERRNOS or getattr(reason,"winerror",None) in _TRANSIENT_ERRNOS):
        return NetworkError("wechat_network_failed")
    # Unknown reasons (including strings) are not proven transient.
    return BridgeError("wechat_transport_failed")

def request(base, endpoint, *, body=None, query=None, token=None, timeout=15):
    # Do not use ambient HTTP proxies, follow redirects, or disable TLS validation.
    origin = allowed_base(base)
    if endpoint not in ('get_bot_qrcode', 'get_qrcode_status', 'getupdates', 'sendmessage'):
        raise BridgeError('wechat_invalid_endpoint')
    url = origin + '/ilink/bot/' + endpoint
    if query:
        url += '?' + urllib.parse.urlencode(query)
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode('utf-8')
    req = urllib.request.Request(url, data=data, headers=headers(token, post=data is not None), method='GET' if data is None else 'POST')
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}),
             urllib.request.HTTPSHandler(context=ssl.create_default_context()), _NoRedirect())
    try:
        with opener.open(req, timeout=timeout) as resp:
            if not 200 <= resp.status < 300:
                raise BridgeError('wechat_http_failed')
            raw = resp.read(MAX_RESPONSE + 1)
            if len(raw) > MAX_RESPONSE:
                raise BridgeError('wechat_response_too_large')
        value = json.loads(raw.decode('utf-8'))
    except urllib.error.HTTPError:
        raise BridgeError('wechat_http_failed') from None
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        raise _network_failure(exc) from None
    except (UnicodeError, ValueError, TypeError, RecursionError):
        raise BridgeError('wechat_invalid_json') from None
    if not isinstance(value, dict):
        raise BridgeError('wechat_invalid_json')
    return value

def check_status(value, *, require_ret=True):
    if not isinstance(value, dict):
        raise BridgeError('wechat_invalid_json')
    if value.get('ret') == -14 or value.get('errcode') == -14:
        raise SessionPaused()
    if require_ret and (type(value.get('ret')) is not int or value['ret'] != 0):
        raise BridgeError('wechat_server_rejected_or_uncertain')
    for k in ('ret', 'errcode'):
        if k in value and (type(value[k]) is not int or value[k] != 0):
            raise BridgeError('wechat_server_rejected_or_uncertain')


def check_poll_status(value):
    """getUpdates alone may omit zero ret/errcode (Tencent monitor semantics).

    Accept only a bounded, coherent poll envelope; never infer success for an
    outbound send. Any supplied nonzero or malformed status remains a failure.
    """
    check_status(value,require_ret=False)
    msgs=value.get("msgs")
    cursor=value.get("get_updates_buf")
    if not isinstance(msgs,list) or len(msgs)>1000 or any(not isinstance(m,dict) for m in msgs):
        raise BridgeError("wechat_invalid_poll_envelope")
    if not isinstance(cursor,str) or len(cursor)>500_000:
        raise BridgeError("wechat_invalid_poll_envelope")
    explicit="ret" in value or "errcode" in value
    if not cursor and (msgs or not explicit):
        raise BridgeError("wechat_invalid_poll_envelope")
    if not explicit and value.get("errmsg") not in (None,""):
        raise BridgeError("wechat_server_rejected_or_uncertain")


SEND_FIELDS={"ret","errcode","errmsg","message_id"}

def send_response_shape(value,outcome):
    # Never retain response content, message ID, errmsg, account ID or token.
    # Only known field presence/type, bounded status codes and unknown key count.
    out={"outcome":outcome,"ret":"missing","errcode":"missing","message_id":"missing","extra_fields":0}
    if not isinstance(value,dict):return out
    for k in ("ret","errcode"):
        if k in value:
            v=value[k]
            out[k]=v if type(v) is int and -(2**31)<=v<2**31 else "invalid"
    if "message_id" in value:
        out["message_id"]="present" if valid_send_message_id(value["message_id"]) else "invalid"
    out["extra_fields"]=min(100,len(set(value)-SEND_FIELDS))
    return out

def valid_send_message_id(value):
    if type(value) is int:return 0<value<2**64
    return isinstance(value,str) and re.fullmatch(r"[1-9][0-9]{0,19}",value) is not None and int(value)<2**64

def check_send_status(value):
    """Tencent success responses may omit ret. No automatic retries.

    Explicit ret=0 means API acknowledged the request, not that a phone saw it.
    A valid status-less response (including {}) has no explicit business error;
    record one submission attempt without claiming delivery and keep polling.
    """
    check_status(value,require_ret=False)
    if set(value)-SEND_FIELDS:
        raise BridgeError("wechat_invalid_send_envelope")
    if "errmsg" in value and (not isinstance(value["errmsg"],str) or value["errmsg"].strip()):
        raise BridgeError("wechat_server_rejected_or_uncertain")
    if "message_id" in value and not valid_send_message_id(value["message_id"]):
        raise BridgeError("wechat_invalid_send_envelope")
    return "done" if value.get("ret")==0 else "wx_accepted_unconfirmed"


def binding_from_response(value):
    if value.get('status') != 'confirmed':
        raise BridgeError('wechat_invalid_confirmation')
    binding = dict(owner=value.get('ilink_user_id'), bot=value.get('ilink_bot_id'),
                   base=allowed_base(value.get('baseurl')), token=value.get('bot_token'))
    validate_binding(binding)
    return binding

def validate_binding(binding):
    if not isinstance(binding, dict) or not safe_string(binding.get('owner'), 256) or not safe_string(binding.get('bot'), 256) or binding['owner'] == binding['bot']:
        raise BridgeError('wechat_invalid_binding')
    allowed_base(binding.get('base'))
    headers(binding.get('token'))
    if binding.get('token') is None:
        raise BridgeError('wechat_invalid_token')


def print_qr(value):
    # Print locally only, never use a third-party QR generation service or include in logs.
    try:
        import qrcode
        qr = qrcode.QRCode(border=2)
        qr.add_data(value)
        qr.print_ascii(invert=True)
    except (ImportError, ValueError, UnicodeError):
        raise BridgeError('wechat_qr_display_failed') from None


def pair(interact=None, cancel=None):
    """Optional local UI interactions; CLI behavior remains the default."""
    def check_cancel():
        if cancel is not None and cancel.is_set():raise BridgeError('wechat_pair_cancelled')
    def ask(kind, payload):
        check_cancel()
        if interact is not None:
            value=interact(kind,payload)
        elif kind=='confirm':value=input(payload['text'])
        elif kind=='pin':value=getpass.getpass(payload['text'])
        elif kind=='qr':
            print('仅在自己的终端查看并用本人微信扫码。不要转发此二维码。')
            print_qr(payload['content']);value=None
        else:value=None
        check_cancel()
        return value
    try:return _pair(ask,check_cancel)
    finally:
        if interact is not None:
            # Cleanup failures cannot mask server-required cooldown.
            try:interact('clear_qr',{})
            except Exception:pass


def _pair(ask, check_cancel):
    """One explicit owner pairing. No credentials retained before confirmation."""
    value=ask('confirm',{'text':'请确认只绑定本人的微信账号，其他账号一律不接入。输入 OWN 开始：','expected':'OWN'})
    if not isinstance(value,str) or value.strip()!='OWN':raise BridgeError('wechat_pair_cancelled')
    form = {'local_token_list': [], 'bot_spam_business_data': 'eyJ2ZXJpZnlfcGluIjoxfQ=='}
    qr = request(DEFAULT_BASE, 'get_bot_qrcode', body=form, query={'bot_type': '3'})
    check_status(qr, require_ret=False)
    if not safe_string(qr.get('qrcode'), 16384) or not safe_string(qr.get('qrcode_img_content'), 4096):
        raise BridgeError('wechat_invalid_qr')
    ask('qr',{'content':qr['qrcode_img_content']})
    pin, base, pin_attempts, redirects = None, DEFAULT_BASE, 0, 0
    deadline = time.monotonic() + 300
    while time.monotonic() < deadline:
        check_cancel()
        params = {'qrcode': qr['qrcode']}
        if pin is not None:
            params['verify_code'] = pin
        try:
            reply = request(base, 'get_qrcode_status', query=params, timeout=35)
        except NetworkError:
            time.sleep(2)
            continue
        check_cancel()
        check_status(reply, require_ret=False)
        state = reply.get('status')
        if state in ('wait', 'scaned'):
            if state == 'scaned': pin = None
            time.sleep(1)
            continue
        if state == 'confirmed':
            result = binding_from_response(reply)
            value=ask('confirm',{'text':'请确认刚才用的是你本人的微信，仅该账号可在后续确认启用中转。输入 BIND 确认：','expected':'BIND'})
            if not isinstance(value,str) or value.strip()!='BIND':raise BridgeError('wechat_pair_cancelled')
            return result
        if isinstance(state, str) and 'need_verifycode' in state:
            if pin_attempts >= 3:
                raise BridgeError('wechat_pin_attempts_exhausted')
            # Only enter the server-requested code locally after the owner reads their WeChat screen.
            pin = ask('pin',{'text':'如本人微信提示绑定 PIN，请在本机输入数字（直接回车取消）：'})
            if not isinstance(pin,str) or not re.fullmatch(r'[0-9]{1,16}', pin):
                raise BridgeError('wechat_invalid_pin_cancelled')
            pin_attempts += 1
            continue
        if state == 'scaned_but_redirect':
            if redirects >= 2:
                raise BridgeError('wechat_redirect_exhausted')
            host = reply.get('redirect_host')
            if not isinstance(host, str):
                raise BridgeError('wechat_invalid_redirect')
            base = allowed_base('https://' + host)
            redirects += 1
            continue
        if state in ('expired', 'verify_code_blocked', 'binded_redirect'):
            # Do not evade lockouts or automatically rebind.
            raise BridgeError('wechat_qr_expired_blocked_or_already_bound')
        raise BridgeError('wechat_unknown_pair_state')
    raise BridgeError('wechat_pair_timeout')


class WX:
    def __init__(self, binding):
        validate_binding(binding)
        self._base = allowed_base(binding['base'])
        self._token = binding['token']
        self._owner = binding['owner']
        self._pause_until = 0.0
        self.last_send_diagnostic = send_response_shape(None,'not_attempted')

    def _call(self, endpoint, body, timeout):
        if time.monotonic() < self._pause_until:
            raise SessionPaused()
        body['base_info'] = {'channel_version': CHANNEL_VERSION, 'bot_agent': BOT_AGENT}
        try:value = request(self._base, endpoint, body=body, token=self._token, timeout=timeout)
        except Exception:
            if endpoint=='sendmessage':
                self.last_send_diagnostic=send_response_shape(None,'no_response')
            raise
        try:
            if endpoint=='getupdates':
                check_poll_status(value)
                return value
            receipt=check_send_status(value)
            self.last_send_diagnostic=send_response_shape(value,'service_ack' if receipt=='done' else 'unconfirmed')
            return receipt
        except SessionPaused:
            self._pause_until = time.monotonic() + 3600
            if endpoint=='sendmessage':self.last_send_diagnostic=send_response_shape(value,'paused')
            raise
        except Exception:
            if endpoint=='sendmessage':self.last_send_diagnostic=send_response_shape(value,'rejected_or_malformed')
            raise

    def poll(self, cursor):
        if not isinstance(cursor, str) or len(cursor) > 500_000:
            raise BridgeError('wechat_invalid_cursor')
        return self._call('getupdates', {'get_updates_buf': cursor}, 45)

    def send(self, ctx, text, rid):
        self.last_send_diagnostic=send_response_shape(None,'not_attempted')
        if not safe_string(ctx, 16384) or not isinstance(text, str) or not text.strip() or len(text.encode('utf-8')) > 1800:
            raise BridgeError('wechat_invalid_reply')
        if not isinstance(rid, str) or not re.fullmatch(r'[a-f0-9]{32}', rid):
            raise BridgeError('wechat_invalid_request_id')
        # The only destination is the exact locally-confirmed owner's account.
        message = {'from_user_id': '', 'to_user_id': self._owner, 'client_id': 'wxd-' + rid,
                   'message_type': 2, 'message_state': 2, 'context_token': ctx,
                   'item_list': [{'type': 1, 'text_item': {'text': text}}]}
        return self._call('sendmessage', {'msg': message}, 20)
