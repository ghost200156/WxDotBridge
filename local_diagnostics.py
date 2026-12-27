"""Explicit local reachability check; no accounts, credentials, mailbox or HTTP requests."""
from __future__ import annotations

import contextlib
import importlib.util
import queue
import socket
import ssl
import sys
import threading
import time

from core import BridgeError
from gmail_net import route_for,route_status,tls_tunnel

TARGETS=(("smtp","smtp.gmail.com",465),("imap","imap.gmail.com",993),
         ("wechat","ilinkai.weixin.qq.com",443))
TIMEOUT=4.0
_LOCK=threading.Lock()
# DNS OS resolver may outlive a timeout. Only DNS runs on these daemon workers;
# no post-cancellation connection. Bound outstanding DNS calls globally.
_DNS_LIMIT=threading.BoundedSemaphore(3)

def _cancelled(cancel):
    if cancel is None:return False
    return bool(cancel() if callable(cancel) else cancel.is_set())

def _remaining(deadline):
    n=deadline-time.monotonic()
    if n<=0:raise TimeoutError
    return n

def _resolve(host,port,deadline,cancel):
    if _cancelled(cancel):raise InterruptedError
    if not _DNS_LIMIT.acquire(blocking=False):raise TimeoutError
    result=queue.Queue(maxsize=1)
    def work():
        try:result.put(("ok",socket.getaddrinfo(host,port,type=socket.SOCK_STREAM,proto=socket.IPPROTO_TCP)))
        except Exception:result.put(("error",None))
        finally:_DNS_LIMIT.release()
    worker=threading.Thread(target=work,daemon=True)
    try:worker.start()
    except BaseException:
        _DNS_LIMIT.release();raise
    while not _cancelled(cancel):
        try:
            status,addresses=result.get(timeout=min(0.05,_remaining(deadline)))
            if status!="ok":raise OSError("dns_failed")
            return addresses
        except queue.Empty:continue
    raise InterruptedError

def _direct_tls(host,port,context,deadline,cancel):
    if (host,port) not in {(h,p) for _,h,p in TARGETS}:raise BridgeError("unexpected_diagnostics_target")
    if not context.check_hostname or context.verify_mode!=ssl.CERT_REQUIRED:raise BridgeError("tls_verification_required")
    addresses=_resolve(host,port,deadline,cancel)
    last=None
    for family,stype,proto,_,address in addresses[:8]:
        if _cancelled(cancel):raise InterruptedError
        remaining=_remaining(deadline)
        raw=None
        try:
            raw=socket.socket(family,stype,proto)
            raw.settimeout(remaining)
            raw.connect(address)
            if _cancelled(cancel):raise InterruptedError
            raw.settimeout(_remaining(deadline))
            return context.wrap_socket(raw,server_hostname=host)
        except (ssl.SSLCertVerificationError,InterruptedError):
            if raw is not None:raw.close()
            raise
        except OSError as e:
            if raw is not None:raw.close()
            last=e
        except BaseException:
            if raw is not None:raw.close()
            raise
    if last is not None:raise last
    raise OSError("dns_no_endpoints")

def _status(exc):
    if isinstance(exc,InterruptedError):return "cancelled"
    if isinstance(exc,ssl.SSLCertVerificationError):return "certificate_error"
    if isinstance(exc,TimeoutError):return "timeout"
    if isinstance(exc,BridgeError):
        if str(exc)=="gmail_tls_verification_failed":return "certificate_error"
        if str(exc)=="gmail_proxy_connection_timeout":return "timeout"
        if str(exc) in ("gmail_local_proxy_required","gmail_system_proxy_unavailable",
                       "gmail_proxy_rejected","gmail_proxy_connection_failed","gmail_proxy_invalid_connection"):
            return "proxy_error"
    return "network_error"

def _endpoint(name,host,port,cancel):
    start=time.monotonic()
    route="direct" if name=="wechat" else "unknown"
    status="network_error"
    try:
        if _cancelled(cancel):raise InterruptedError
        deadline=start+TIMEOUT
        selected=None if name=="wechat" else route_for(host,port)
        route=selected.kind if selected is not None else "direct"
        context=ssl.create_default_context()
        context.minimum_version=ssl.TLSVersion.TLSv1_2
        if not context.check_hostname or context.verify_mode!=ssl.CERT_REQUIRED:
            raise BridgeError("tls_verification_required")
        if _cancelled(cancel):raise InterruptedError
        _remaining(deadline)
        if selected is None:
            conn=_direct_tls(host,port,context,deadline,cancel)
        else:
            conn=tls_tunnel(selected,host,port,_remaining(deadline),context)
        with contextlib.closing(conn):
            status="cancelled" if _cancelled(cancel) else "ok"
    except Exception as exc:
        status="cancelled" if _cancelled(cancel) else _status(exc)
    return {"route":route if route in ("socks5","http","direct") else "unknown",
            "status":status,"elapsed_ms":max(0,int((time.monotonic()-start)*1000))}

def network_check(cancel=None,emit=None):
    """Explicit operator action only. Emits service key/category and elapsed ms.
    No SMTP/IMAP login, application requests, mailbox read, token or account access.
    One attempt per endpoint, four-second socket budget per endpoint.
    """
    if not _LOCK.acquire(blocking=False):
        return {name:{"route":"unknown","status":"cancelled","elapsed_ms":0} for name,_,_ in TARGETS}
    try:
        out={}
        for name,host,port in TARGETS:
            out[name]=_endpoint(name,host,port,cancel)
            if emit is not None:emit(name,dict(out[name]))
        return out
    finally:_LOCK.release()

def offline_check():
    """Pure runtime/route category check; no auth/store/path disclosure or socket calls."""
    def available(name):
        try:return importlib.util.find_spec(name) is not None
        except (ImportError,ValueError,AttributeError):return False
    return {"python":".".join(map(str,sys.version_info[:3])),
            "requests":available("requests"),"win32crypt":available("win32crypt"),
            "gmail_route":route_status()}

