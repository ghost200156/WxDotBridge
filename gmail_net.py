"""Gmail-only route selection from user's environment/Windows system proxy.
Only unauthenticated loopback SOCKS5 or HTTP CONNECT. No global socket patch.
OAuth/app credentials are sent only after verified end-to-end Gmail TLS.
"""
from __future__ import annotations
import dataclasses
import errno
import ipaddress
import imaplib
import re
import smtplib
import socket
import ssl
import struct
import time
import urllib.parse
import urllib.request
from core import BridgeError

OFFICIAL={("smtp.gmail.com",465),("imap.gmail.com",993)}
@dataclasses.dataclass(frozen=True)
class Route:
    kind:str
    host:str
    port:int

def _target(host,port):
    if (host,port) not in OFFICIAL:raise BridgeError("gmail_unexpected_network_target")

def parse_route(value):
    try:
        if not isinstance(value,str) or len(value)>256:raise ValueError
        u=urllib.parse.urlsplit(value)
        if u.scheme.lower() not in ("socks5","socks5h","http"):raise ValueError
        if u.username is not None or u.password is not None or u.query or u.fragment or u.path not in ("","/"):raise ValueError
        host=u.hostname
        if host=="localhost":host="127.0.0.1" # never resolve a proxy name to a remote IP
        if not host or ipaddress.ip_address(host) not in (ipaddress.ip_address("127.0.0.1"),ipaddress.ip_address("::1")):raise ValueError
        if not u.port or not 1<=u.port<=65535:raise ValueError
        return Route("socks5" if u.scheme.lower().startswith("socks5") else "http",host,u.port)
    except (ValueError,TypeError):
        raise BridgeError("gmail_local_proxy_required") from None

def route_for(host,port):
    _target(host,port)
    # getproxies consults environment, then Windows registry's enabled proxy.
    # Follow explicit local bypass rules. No remote proxy or auth credentials.
    try:
        if urllib.request.proxy_bypass(host):return None
        values=urllib.request.getproxies()
        # Existing SOCKS5 'all' wins over HTTP/HTTPS entries. This matches common
        # mixed ports on Windows. A nonloopback/unsupported chosen proxy is rejected.
        raw=values.get("all") or values.get("https") or values.get("http")
        return parse_route(raw) if raw else None
    except BridgeError:raise
    except Exception:raise BridgeError("gmail_system_proxy_unavailable") from None

def route_observation():
    """Opaque per-process marker catches a local port change without persisting endpoint details."""
    try:
        selected=tuple(route_for(h,p) for h,p in sorted(OFFICIAL))
        kinds={r.kind if r is not None else "direct" for r in selected}
        return (next(iter(kinds)) if len(kinds)==1 else "mixed",hash(selected))
    except BridgeError:return ("unsupported",None)

def route_status():
    return route_observation()[0]

def _remaining(deadline):
    remaining=deadline-time.monotonic()
    if remaining<=0:raise TimeoutError("gmail_network_deadline")
    return remaining

def _recv(sock,n,deadline):
    data=bytearray()
    while len(data)<n:
        sock.settimeout(_remaining(deadline))
        piece=sock.recv(n-len(data))
        if not piece:raise BridgeError("gmail_proxy_connection_failed")
        data.extend(piece)
    return bytes(data)

def _socks(sock,host,port,deadline):
    sock.settimeout(_remaining(deadline))
    sock.sendall(b"\x05\x01\x00")
    if _recv(sock,2,deadline)!=b"\x05\x00":raise BridgeError("gmail_proxy_rejected")
    h=host.encode("ascii")
    sock.settimeout(_remaining(deadline))
    sock.sendall(b"\x05\x01\x00\x03"+bytes([len(h)])+h+struct.pack("!H",port))
    version,reply,reserved,atyp=_recv(sock,4,deadline)
    if version!=5 or reply!=0 or reserved!=0:raise BridgeError("gmail_proxy_rejected")
    if atyp==1:n=4
    elif atyp==4:n=16
    elif atyp==3:n=_recv(sock,1,deadline)[0]
    else:raise BridgeError("gmail_proxy_rejected")
    if n==0:raise BridgeError("gmail_proxy_rejected")
    _recv(sock,n+2,deadline)

def _http(sock,host,port,deadline):
    sock.settimeout(_remaining(deadline))
    target=f"{host}:{port}"
    # Fixed official destination and no Proxy-Authorization, password or token.
    sock.sendall(("CONNECT "+target+" HTTP/1.1\r\nHost: "+target+"\r\nConnection: keep-alive\r\n\r\n").encode("ascii"))
    data=bytearray()
    # One byte at a time prevents over-reading bytes into the TLS handshake.
    while not data.endswith(b"\r\n\r\n"):
        if len(data)>=16384:raise BridgeError("gmail_proxy_rejected")
        data.extend(_recv(sock,1,deadline))
    first=bytes(data).split(b"\r\n",1)[0]
    if not re.fullmatch(rb"HTTP/1\.[01] 200(?: [^\r\n]*)?",first):raise BridgeError("gmail_proxy_rejected")

def transport_interrupted(exc):
    """Only definite socket losses; certificate/protocol/config errors never qualify."""
    if isinstance(exc,ssl.SSLCertVerificationError):return False
    if isinstance(exc,ssl.SSLError):
        return isinstance(exc,(ssl.SSLEOFError,ssl.SSLZeroReturnError))
    if isinstance(exc,socket.gaierror):
        return exc.errno==socket.EAI_AGAIN
    if isinstance(exc,(TimeoutError,ConnectionError)):return True
    return isinstance(exc,OSError) and (
        exc.errno in (errno.ETIMEDOUT,errno.ECONNRESET,errno.ECONNABORTED,
                      errno.ECONNREFUSED,errno.EPIPE,errno.ENETDOWN,
                      errno.ENETUNREACH,errno.EHOSTUNREACH) or
        getattr(exc,"winerror",None) in (10050,10051,10053,10054,10060,10061,10064,10065,11002)
    )

def proxy_connect(route,host,port,timeout):
    _target(host,port)
    # The route must have been local/no-auth even when called independently.
    if not isinstance(route,Route) or route.kind not in ("socks5","http") or route.host not in ("127.0.0.1","::1") or type(route.port) is not int or not 1<=route.port<=65535:
        raise BridgeError("gmail_local_proxy_required")
    if not isinstance(timeout,(int,float)) or not 0<timeout<=120:raise BridgeError("gmail_invalid_network_timeout")
    s=None
    deadline=time.monotonic()+timeout
    try:
        s=socket.create_connection((route.host,route.port),timeout=timeout)
        if route.kind=="socks5":_socks(s,host,port,deadline)
        else:_http(s,host,port,deadline)
        s.settimeout(_remaining(deadline))
        return s
    except BridgeError:
        if s is not None:s.close()
        raise
    except (OSError,ValueError,TypeError) as exc:
        if s is not None:s.close()
        raise BridgeError("gmail_proxy_connection_timeout" if isinstance(exc,TimeoutError) else
                          "gmail_proxy_connection_failed" if transport_interrupted(exc)
                          else "gmail_proxy_invalid_connection") from None

def tls_tunnel(route,host,port,timeout,context):
    _target(host,port)
    if not context.check_hostname or context.verify_mode!=ssl.CERT_REQUIRED:
        raise BridgeError("tls_verification_required")
    deadline=time.monotonic()+timeout
    s=proxy_connect(route,host,port,timeout)
    try:
        s.settimeout(_remaining(deadline))
        wrapped=context.wrap_socket(s,server_hostname=host)
        try:wrapped.settimeout(timeout)
        except BaseException:
            wrapped.close();raise
        return wrapped
    except ssl.SSLCertVerificationError:
        s.close();raise BridgeError("gmail_tls_verification_failed") from None
    except BaseException:
        s.close();raise

def smtp_client(route,host,port,*,timeout,context):
    _target(host,port)
    if route is None:return smtplib.SMTP_SSL(host,port,timeout=timeout,context=context)
    class ProxySMTP(smtplib.SMTP_SSL):
        def _get_socket(self,h,p,t):
            return tls_tunnel(route,h,p,t,self.context)
    return ProxySMTP(host,port,timeout=timeout,context=context)

def imap_client(route,host,port,*,timeout,ssl_context):
    _target(host,port)
    if route is None:return imaplib.IMAP4_SSL(host,port,ssl_context=ssl_context,timeout=timeout)
    class ProxyIMAP(imaplib.IMAP4_SSL):
        def _create_socket(self,t):
            return tls_tunnel(route,self.host,self.port,t,self.ssl_context)
    return ProxyIMAP(host,port,ssl_context=ssl_context,timeout=timeout)
