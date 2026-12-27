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
    if endpoint not in ('get_bot_qrcode', 'get_qrcode_status', 'getupdates', 'sendmessage', 'getuploadurl'):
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

    def send_file(self,ctx,asset,rid,stop=lambda:False):
        self.last_send_diagnostic=send_response_shape(None,"not_attempted")
        return upload_file(self,ctx,asset,rid,stop=stop)

    def download_media(self,ref):
        return download_media(ref)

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

MAX_MEDIA=2*1024*1024
CDN="https://novac2c.cdn.weixin.qq.com/c2c/download"
def _media_key(value,hex_key=None):
    import binascii
    try:
        if hex_key is not None:
            if not isinstance(hex_key,str) or not re.fullmatch(r"[0-9a-fA-F]{32}",hex_key):raise ValueError
            return bytes.fromhex(hex_key)
        if not isinstance(value,str) or len(value)>64:raise ValueError
        data=base64.b64decode(value,validate=True)
        if len(data)==16:return data
        if len(data)==32 and re.fullmatch(rb"[0-9a-fA-F]{32}",data):return bytes.fromhex(data.decode("ascii"))
    except (ValueError,binascii.Error,UnicodeError):pass
    raise BridgeError("media_invalid_key")
def _media_url(value):
    if not safe_string(value,16000):raise BridgeError("media_invalid_url")
    try:
        p=urllib.parse.urlsplit(value)
        if (p.scheme!="https" or p.hostname!="novac2c.cdn.weixin.qq.com" or p.port not in (None,443) or p.username or p.password
            or p.path!="/c2c/download" or p.fragment or not p.query):raise ValueError
        query=urllib.parse.parse_qs(p.query,strict_parsing=True,max_num_fields=1)
        if set(query)!={"encrypted_query_param"} or len(query["encrypted_query_param"])!=1 or not safe_string(query["encrypted_query_param"][0],8192):raise ValueError
        return CDN+"?"+urllib.parse.urlencode({"encrypted_query_param":query["encrypted_query_param"][0]})
    except ValueError:raise BridgeError("media_invalid_url") from None
def media_reference(typ,item):
    if typ not in (2,4) or not isinstance(item,dict):raise BridgeError("media_type")
    media=item.get("media")
    if not isinstance(media,dict):raise BridgeError("media_reference")
    key=_media_key(media.get("aes_key"),item.get("aeskey") if typ==2 else None)
    url=media.get("full_url")
    if not url:
        query=media.get("encrypt_query_param")
        if not safe_string(query,8192):raise BridgeError("media_invalid_url")
        url=CDN+"?"+urllib.parse.urlencode({"encrypted_query_param":query})
    url=_media_url(url)
    fmt="image";size=None;md5=None
    if typ==4:
        name=item.get("file_name");n=item.get("len")
        if not isinstance(name,str) or not 0<len(name)<=255 or not isinstance(n,str) or not re.fullmatch(r"[1-9][0-9]{0,7}",n):raise BridgeError("media_file_metadata")
        fmt={".png":"png",".jpg":"jpeg",".jpeg":"jpeg",".pdf":"pdf"}.get("."+name.rsplit(".",1)[-1].lower())
        size=int(n);md5=item.get("md5")
        if not fmt or size>MAX_MEDIA:raise BridgeError("media_file_type_or_size")
        if md5 is not None and (not isinstance(md5,str) or not re.fullmatch(r"[a-fA-F0-9]{32}",md5)):raise BridgeError("media_checksum")
    else:
        size_cipher=item.get("mid_size")
        if size_cipher is not None and (type(size_cipher) is not int or not 0<size_cipher<=MAX_MEDIA+16):raise BridgeError("media_size")
    return dict(url=url,key=key.hex(),format=fmt,size=size,md5=md5)
def _pixel_bounds(w,h):
    return type(w) is int and type(h) is int and 0<w<=8192 and 0<h<=8192 and w*h<=16_000_000
def _png(data):
    import struct,zlib
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):return False
    off=8;first=True;image=False;compressed=[];expected=0
    while off+12<=len(data):
        n,tag=struct.unpack_from(">I4s",data,off);end=off+12+n
        if end>len(data) or n>MAX_MEDIA: return False
        content=data[off+8:off+8+n]
        if zlib.crc32(tag+content)&0xffffffff!=struct.unpack_from(">I",data,off+8+n)[0]:return False
        if first:
            if tag!=b"IHDR" or n!=13:return False
            w,h,depth,colour,compression,filtration,interlace=struct.unpack(">2I5B",content)
            if not _pixel_bounds(w,h) or depth not in (1,2,4,8,16) or colour not in (0,2,3,4,6) or compression or filtration or interlace!=0:return False
            channels={0:1,2:3,3:1,4:2,6:4}[colour]
            if depth not in ({0:{1,2,4,8,16},2:{8,16},3:{1,2,4,8},4:{8,16},6:{8,16}}[colour]):return False
            expected=h*(1+(w*channels*depth+7)//8)
            if expected>32*1024*1024:return False
            first=False
        elif tag==b"IHDR":return False
        if tag==b"IDAT":image=True;compressed.append(content)
        if tag==b"IEND":
            if n!=0 or not image or end!=len(data):return False
            try:
                decoder=zlib.decompressobj();seen=0
                for buf in compressed:
                    while buf:
                        out=decoder.decompress(buf,65536);seen+=len(out)
                        if seen>expected or decoder.unused_data:return False
                        buf=decoder.unconsumed_tail
                return decoder.eof and seen==expected
            except zlib.error:return False
        off=end
    return False
def _jpeg(data):
    if not data.startswith(b"\xff\xd8") or not data.endswith(b"\xff\xd9"):return False
    i=2
    while i<len(data)-4:
        if data[i]!=255:return False
        while i<len(data) and data[i]==255:i+=1
        if i>=len(data)-2:return False
        mark=data[i];i+=1
        if mark in (0xd9,0xda) or i+2>len(data):return False
        n=int.from_bytes(data[i:i+2],"big")
        if n<2 or i+n>len(data):return False
        if mark in (0xc0,0xc1,0xc2):
            if n<8:return False
            h=int.from_bytes(data[i+3:i+5],"big");w=int.from_bytes(data[i+5:i+7],"big")
            return _pixel_bounds(w,h)
        i+=n
    return False
def media_bytes(data,fmt):
    if not isinstance(data,bytes) or not 0<len(data)<=MAX_MEDIA:raise BridgeError("media_size")
    if fmt in ("image","png") and _png(data):return ("image","png","wechat-image.png",data)
    if fmt in ("image","jpeg") and _jpeg(data):return ("image","jpeg","wechat-image.jpg",data)
    if fmt=="pdf" and re.match(rb"%PDF-[12]\.[0-9]\r?\n",data) and data.rstrip().endswith(b"%%EOF"):return ("application","pdf","wechat-file.pdf",data)
    raise BridgeError("media_format_not_supported")
def _cdn_read(url):
    req=urllib.request.Request(_media_url(url),headers={"Accept":"application/octet-stream","User-Agent":BOT_AGENT,"Accept-Encoding":"identity"})
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),urllib.request.HTTPSHandler(context=ssl.create_default_context()),_NoRedirect())
    try:
        with opener.open(req,timeout=12) as r:
            if r.status!=200 or r.headers.get("Content-Encoding","identity")!="identity":raise BridgeError("media_download")
            end=time.monotonic()+25;parts=[];n=0
            while True:
                if time.monotonic()>=end:raise BridgeError("media_timeout")
                b=r.read(min(65536,MAX_MEDIA+17-n))
                if not b:break
                n+=len(b)
                if n>MAX_MEDIA+16:raise BridgeError("media_size")
                parts.append(b)
        return b"".join(parts)
    except (urllib.error.URLError,OSError,ValueError):raise BridgeError("media_download") from None
def download_media(ref,get=_cdn_read):
    import hashlib
    from cryptography.hazmat.primitives.ciphers import Cipher,algorithms,modes
    from cryptography.hazmat.primitives import padding
    if not isinstance(ref,dict) or set(ref)!={"url","key","format","size","md5"}:raise BridgeError("media_reference")
    url=_media_url(ref["url"]);key=_media_key(None,ref["key"])
    encrypted=get(url)
    if not isinstance(encrypted,bytes) or not 0<len(encrypted)<=MAX_MEDIA+16 or len(encrypted)%16:raise BridgeError("media_cipher")
    try:
        d=Cipher(algorithms.AES(key),modes.ECB()).decryptor()
        unpad=padding.PKCS7(128).unpadder();raw=unpad.update(d.update(encrypted)+d.finalize())+unpad.finalize()
    except ValueError:raise BridgeError("media_cipher") from None
    if ref["size"] is not None and len(raw)!=ref["size"]:raise BridgeError("media_size")
    if ref["md5"] and hashlib.md5(raw,usedforsecurity=False).hexdigest()!=ref["md5"].lower():raise BridgeError("media_checksum")
    return media_bytes(raw,ref["format"])

def _upload_url(value,filekey):
    if not safe_string(value,16000):raise BridgeError("media_upload_url")
    try:
        p=urllib.parse.urlsplit(value)
        if p.scheme!="https" or p.hostname!="novac2c.cdn.weixin.qq.com" or p.port not in (None,443) or p.username or p.password or p.path!="/c2c/upload" or p.fragment:raise ValueError
        q=urllib.parse.parse_qs(p.query,strict_parsing=True,max_num_fields=2)
        if set(q)!={"encrypted_query_param","filekey"} or q["filekey"]!=[filekey] or len(q["encrypted_query_param"])!=1 or not safe_string(q["encrypted_query_param"][0],8192):raise ValueError
        return "https://novac2c.cdn.weixin.qq.com/c2c/upload?"+urllib.parse.urlencode({"encrypted_query_param":q["encrypted_query_param"][0],"filekey":filekey})
    except ValueError:raise BridgeError("media_upload_url") from None
def _cdn_upload(url,filekey,cipher):
    req=urllib.request.Request(_upload_url(url,filekey),data=cipher,headers={"Content-Type":"application/octet-stream","User-Agent":BOT_AGENT},method="POST")
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),urllib.request.HTTPSHandler(context=ssl.create_default_context()),_NoRedirect())
    try:
        with opener.open(req,timeout=15) as r:
            value=r.headers.get_all("x-encrypted-param") or []
            if r.status!=200 or len(value)!=1 or not safe_string(value[0],8192):raise BridgeError("media_upload_unknown")
            return value[0]
    except (urllib.error.URLError,OSError,ValueError):raise BridgeError("media_upload_unknown") from None
def upload_file(wx,ctx,asset,rid,stop=lambda:False,put=_cdn_upload):
    """Upload exactly once, then one file item; never silently retry uncertain data."""
    import hashlib
    from cryptography.hazmat.primitives.ciphers import Cipher,algorithms,modes
    from cryptography.hazmat.primitives import padding
    kind,subtype,name,raw=asset
    if kind not in ("image","application") or media_bytes(raw,"pdf" if kind=="application" else subtype)!=asset or len(raw)>128*1024:raise BridgeError("media_size")
    if not safe_string(ctx,16384) or not re.fullmatch("[a-f0-9]{32}",rid):raise BridgeError("media_context")
    if time.monotonic()<wx._pause_until:raise SessionPaused()
    key=secrets.token_bytes(16);filekey=secrets.token_hex(16)
    pad=padding.PKCS7(128).padder();encrypt=Cipher(algorithms.AES(key),modes.ECB()).encryptor()
    cipher=encrypt.update(pad.update(raw)+pad.finalize())+encrypt.finalize()
    checksum=hashlib.md5(raw,usedforsecurity=False).hexdigest()
    if stop():raise BridgeError("media_stopped")
    # Use FILE for PNG/JPEG/PDF so there's no undocumented thumbnail requirement.
    request_data=dict(filekey=filekey,media_type=3,to_user_id=wx._owner,rawsize=len(raw),
                  rawfilemd5=checksum,filesize=len(cipher),no_need_thumb=True,aeskey=key.hex(),
                  base_info={"channel_version":CHANNEL_VERSION,"bot_agent":BOT_AGENT})
    rsp=request(wx._base,"getuploadurl",body=request_data,token=wx._token,timeout=15)
    try:check_status(rsp,require_ret=False)
    except SessionPaused:
        wx._pause_until=time.monotonic()+3600;raise
    url=rsp.get("upload_full_url")
    if not url:
        param=rsp.get("upload_param")
        if not safe_string(param,8192):raise BridgeError("media_upload_url")
        url="https://novac2c.cdn.weixin.qq.com/c2c/upload?"+urllib.parse.urlencode({"encrypted_query_param":param,"filekey":filekey})
    url=_upload_url(url,filekey)
    if stop():raise BridgeError("media_stopped")
    download_param=put(url,filekey,cipher)
    if not safe_string(download_param,8192):raise BridgeError("media_upload_unknown")
    if stop():raise BridgeError("media_stopped")
    item={"type":4,"file_item":{"file_name":name,"len":str(len(raw)),"md5":checksum,"media":{"encrypt_query_param":download_param,"aes_key":base64.b64encode(key.hex().encode("ascii")).decode("ascii"),"encrypt_type":1}}}
    message={"from_user_id":"","to_user_id":wx._owner,"client_id":"wxd-"+rid,"message_type":2,"message_state":2,"context_token":ctx,"item_list":[item]}
    return wx._call("sendmessage",{"msg":message},20)
