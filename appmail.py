"""Optional Gmail App Password transport. TLS, hidden interactive credential, strict reply-only IMAP."""
from __future__ import annotations

import contextlib
import getpass
import imaplib
import json
import re
import smtplib
import ssl
import sys
import threading
import time
import warnings
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser, BytesHeaderParser
from email.utils import formatdate
from core import BridgeError, PreSendNetworkError, ReadNetworkError
from gmail_net import route_for,smtp_client,imap_client,transport_interrupted
from mail import _address, _valid, RID, _header_map, _reply_ok, _only_addr, _plain_reply

SMTP_HOST, SMTP_PORT = "smtp.gmail.com", 465
IMAP_HOST, IMAP_PORT = "imap.gmail.com", 993
TIMEOUT = 20
MAX_HEADER = 32768
MAX_BODY = 262144
# Use the known inbox only. Header search remains on Gmail; no mailbox-wide fetch.
FIELDS = ("FROM TO SUBJECT MESSAGE-ID IN-REPLY-TO REFERENCES AUTHENTICATION-RESULTS "
          "CC BCC AUTO-SUBMITTED REPLY-TO SENDER RECEIVED RECEIVED-SPF DELIVERED-TO")
NOTICE_FIELDS=FIELDS+" DKIM-SIGNATURE DATE"
UID = re.compile(rb"[1-9][0-9]{0,9}")
MODE = "smtp-imap-v1"
SESSION_TTL=25
SESSION_MAX_JOBS=30
SESSION_MAX_BATCHES=8

def _addresses(cfg):
    owner, dot = _address(cfg["owner_email"]), _address(cfg["dot_email"])
    if not owner.endswith("@gmail.com"):
        raise BridgeError("app_password_requires_personal_gmail")
    host = dot.rsplit("@", 1)[-1]
    if not (host == "dotmail.com" or host.endswith(".dotmail.com")) or owner == dot:
        raise BridgeError("recipient_not_dotmail")
    return owner, dot

def _normalize_password(value):
    if not isinstance(value, str): raise BridgeError("invalid_app_password_format")
    value = value.replace(" ", "")
    if not re.fullmatch(r"[A-Za-z0-9]{16}", value):
        raise BridgeError("invalid_app_password_format")
    return value

def _tls():
    ctx = ssl.create_default_context()
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    if not ctx.check_hostname or ctx.verify_mode != ssl.CERT_REQUIRED:
        raise BridgeError("tls_verification_required")
    return ctx

def _ok(response, failure):
    if not isinstance(response, tuple) or len(response) != 2 or response[0] != "OK":
        raise BridgeError(failure)
    return response[1]

def _quoted_ascii(s):
    if not isinstance(s, str) or not s.isascii() or not s or any(ord(c)<32 or ord(c)>126 for c in s):
        raise BridgeError("invalid_imap_query")
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'

def _message_id(owner, rid):
    _valid(rid, RID)
    return "<wxdb."+rid+"@"+owner.split("@",1)[1]+">"

def _items(msg):
    return [{"name":k,"value":str(v)} for k,v in msg.raw_items()]

def _gmail_auth_trace(msg, owner):
    # Gmail authenticated incoming mail provides its own top trace at receipt.
    # Reject absent/duplicate/ambiguous mx.google.com results, require the result
    # on Google's receiving hop, not an isolated Authentication-Results supplied
    # in lower sender headers. DMARC domain alignment is separately checked.
    entries = [(k.lower(), str(v)) for k,v in msg.raw_items()]
    hdr = _header_map([{"name":k,"value":v} for k,v in entries])
    if not _only_addr(hdr,"delivered-to",owner):return False
    auth = [i for i,(k,v) in enumerate(entries)
            if k=="authentication-results" and re.match(r"^\s*mx\.google\.com\s*;",v,re.I)]
    recv = [i for i,(k,v) in enumerate(entries)
            if k=="received" and re.search(r"\bby[ \t\r\n]+mx\.google\.com[ \t\r\n]+with\b",v,re.I)]
    if len(auth)!=1 or not recv or recv[0]>=auth[0]:return False
    return not any(k=="received" for k,_ in entries[recv[0]+1:auth[0]])

def _reply_header_ok(msg, owner, dot, rid, parent_id):
    # Exact address, exact request ID, exact RFC reply anchor, authorized domain;
    # Google's hop trace must be present too. Never trust display names.
    if msg.defects or not _gmail_auth_trace(msg,owner):return False
    return _reply_ok(_header_map(_items(msg)),dot,owner,rid,parent_id)

def _uids(data):
    if not isinstance(data,list) or len(data)!=1 or not isinstance(data[0],bytes) or len(data[0])>512:
        raise BridgeError("invalid_imap_search")
    ids=data[0].split()
    if len(ids)>25 or len(set(ids))!=len(ids) or any(not UID.fullmatch(n) for n in ids):
        raise BridgeError("too_many_or_invalid_imap_matches")
    return ids

def _literal(data, uid, headers):
    # Accept only the literal for the exact UID requested. Gmail reports UID and
    # RFC822.SIZE in FETCH alongside the literal; missing data is not a success.
    if not isinstance(data,list):raise BridgeError("invalid_imap_fetch")
    parts=[x for x in data if isinstance(x,tuple) and len(x)==2]
    if not parts:
        if all(x is None or x in (b"",b")") for x in data):return None
        raise BridgeError("invalid_imap_fetch")
    if len(parts)!=1 or any(not isinstance(x,tuple) and x not in (None,b"",b")") for x in data):
        raise BridgeError("ambiguous_imap_fetch")
    meta, chunk=parts[0]
    if not isinstance(meta,bytes) or not isinstance(chunk,bytes) or len(meta)>1024:
        raise BridgeError("invalid_imap_fetch")
    got=re.findall(rb"(?<![A-Z])UID ([0-9]+)\b",meta,re.I)
    sizes=re.findall(rb"RFC822\.SIZE ([0-9]+)\b",meta,re.I)
    marker=rb"\bBODY\[HEADER\.FIELDS \(" if headers else rb"\bBODY\[\]"
    declared=re.search(rb"\{([0-9]+)\}$",meta)
    if got!=[uid] or len(sizes)!=1 or not re.search(marker,meta,re.I) or not declared or int(declared[1])!=len(chunk):
        raise BridgeError("unexpected_imap_uid_or_literal")
    size=int(sizes[0]);limit=MAX_HEADER if headers else MAX_BODY
    if not 0<size<=MAX_BODY or not 0<len(chunk)<limit:
        return None # oversized mail never reaches body parser or the user
    if not headers and len(chunk)!=size:
        raise BridgeError("truncated_imap_message")
    if headers and not chunk.endswith((b"\r\n\r\n",b"\n\n")):
        return None
    return chunk

class AppMail:
    def __init__(self,cfg,store,*,password=None,verify=True):
        self.owner,self.dot=_addresses(cfg)
        if password is None:
            try:
                record=json.loads(store.get("gmail_app_password"))
                if (record["owner"],record["dot"])!=(self.owner,self.dot):
                    raise BridgeError("gmail_identity_mismatch")
                password=record["password"]
            except BridgeError:raise
            except Exception:raise BridgeError("app_password_authorization_required") from None
        self._password=_normalize_password(password)
        self._store=store
        self._owner_thread=threading.get_ident()
        self._batch_active=False
        self._session=None
        self._session_context=None
        self._session_started=0.0
        self._session_jobs=0
        self._session_batches=0
        if verify:self.verify()  # auth/check INBOX, no actual message sent or downloaded

    @contextlib.contextmanager
    def _smtp(self):
        s=None
        entered=False
        try:
            s=smtp_client(route_for(SMTP_HOST,SMTP_PORT),SMTP_HOST,SMTP_PORT,timeout=TIMEOUT,context=_tls())
            s.login(self.owner,self._password)
            entered=True
            yield s
        except Exception as exc:
            # Once yielded, send_message may already have reached SMTP DATA.
            # Never propagate a retryable class from that point, regardless of error.
            if entered:
                if type(exc) is BridgeError:raise
                raise BridgeError("gmail_smtp_connection_or_outcome_unknown") from None
            if isinstance(exc,smtplib.SMTPAuthenticationError):
                raise BridgeError("gmail_app_password_rejected") from None
            disconnected=(isinstance(exc,smtplib.SMTPServerDisconnected) and
                          str(exc).startswith("Connection unexpectedly closed"))
            if (transport_interrupted(exc) or disconnected or
                type(exc) is BridgeError and str(exc) in ("gmail_proxy_connection_failed","gmail_proxy_connection_timeout")):
                raise PreSendNetworkError("gmail_smtp_pre_send_network_interrupted") from None
            if type(exc) is BridgeError:raise
            raise BridgeError("gmail_smtp_connection_or_outcome_unknown") from None
        finally:
            if s is not None:
                # No retry of SEND or failure masking from QUIT.
                with contextlib.suppress(Exception):s.quit()
                with contextlib.suppress(Exception):s.close()

    @contextlib.contextmanager
    def _imap(self):
        c=None
        try:
            c=imap_client(route_for(IMAP_HOST,IMAP_PORT),IMAP_HOST,IMAP_PORT,ssl_context=_tls(),timeout=TIMEOUT)
            _ok(c.login(self.owner,self._password),"gmail_app_password_rejected")
            _ok(c.select("INBOX",readonly=True),"gmail_inbox_readonly_unavailable")
            yield c
        except Exception as exc:
            # imaplib reports EOF as abort; other aborts may be malformed protocol.
            eof=(isinstance(exc,imaplib.IMAP4.abort) and
                 (str(exc)=="socket error: EOF" or str(exc).endswith(" => socket error: EOF")))
            cause=exc.__cause__ or exc.__context__
            wrapped_socket_loss=(isinstance(exc,imaplib.IMAP4.abort) and
                                 "socket error:" in str(exc) and
                                 transport_interrupted(cause))
            if (transport_interrupted(exc) or eof or wrapped_socket_loss or
                type(exc) is BridgeError and str(exc) in ("gmail_proxy_connection_failed","gmail_proxy_connection_timeout")):
                raise ReadNetworkError("gmail_imap_read_network_interrupted") from None
            if type(exc) is BridgeError:raise
            if isinstance(exc,imaplib.IMAP4.error):
                raise BridgeError("gmail_imap_auth_or_protocol_failed") from None
            raise BridgeError("gmail_imap_connection_failed") from None
        finally:
            if c is not None:
                # NO CLOSE (may expunge), no STORE/APPEND/DELETE or flag change.
                with contextlib.suppress(Exception):c.logout()
                with contextlib.suppress(Exception):c.shutdown()

    def verify(self):
        with self._smtp():pass
        with self._imap():pass

    def send(self,rid,text):
        _valid(rid,RID)
        if not isinstance(text,str) or not text.strip() or len(text.encode("utf8"))>6000:
            raise BridgeError("mail_invalid_text")
        msg=EmailMessage(policy=policy.SMTP)
        msg["From"]=self.owner
        msg["To"]=self.dot
        msg["Date"]=formatdate(localtime=False,usegmt=True)
        msg["Subject"]="[WXD:"+rid+"]"
        mid=_message_id(self.owner,rid)
        msg["Message-ID"]=mid
        msg.set_content(text)
        with self._smtp() as s:
            refused=s.send_message(msg,from_addr=self.owner,to_addrs=[self.dot])
            if refused!={}:raise BridgeError("smtp_delivery_rejected_or_unknown")
        return MODE,mid

    def send_attachment(self,rid,caption,asset):
        from weixin import media_bytes
        kind,subtype,name,data=asset
        if media_bytes(data,"pdf" if kind=="application" else subtype)!=asset:raise BridgeError("media_format_not_supported")
        if not isinstance(caption,str) or len(caption.encode("utf8"))>4000:raise BridgeError("media_caption")
        _valid(rid,RID)
        msg=EmailMessage(policy=policy.SMTP)
        msg["From"]=self.owner;msg["To"]=self.dot;msg["Date"]=formatdate(localtime=False,usegmt=True)
        msg["Subject"]="[WXD:"+rid+"]";mid=_message_id(self.owner,rid);msg["Message-ID"]=mid
        msg.set_content(caption or "请查看此微信附件，并用文字回复。")
        msg.add_attachment(data,maintype=kind,subtype=subtype,filename=name)
        with self._smtp() as service:
            if service.send_message(msg,from_addr=self.owner,to_addrs=[self.dot])!={}:raise BridgeError("smtp_delivery_rejected_or_unknown")
        return MODE,mid

    def _receipt(self,job):
        rid=_valid(job["rid"],RID)
        parent=_message_id(self.owner,rid)
        if job["thread"]!=MODE or job["sent_id"]!=parent:
            raise BridgeError("wrong_transport_or_sent_receipt")
        return rid,parent

    def _reply_on(self,c,job,stop):
        rid,parent=self._receipt(job)
        if stop():return None
        # All three search criteria must match; server SEARCH performs only a
        # prefilter (substring/case-insensitive). Recheck every header exactly.
        data=_ok(c.uid("SEARCH",None,
               "FROM",_quoted_ascii(self.dot),"HEADER","Subject",_quoted_ascii("[WXD:"+rid+"]"),
               "HEADER","In-Reply-To",_quoted_ascii(parent)),"gmail_imap_search_failed")
        for uid in _uids(data):
            if stop():return None
            head=_ok(c.uid("FETCH",uid,
                  "(UID RFC822.SIZE BODY.PEEK[HEADER.FIELDS ("+FIELDS+")]<0."+str(MAX_HEADER)+">)"),"gmail_imap_header_fetch_failed")
            raw=_literal(head,uid,True)
            if raw is None:continue
            msg=BytesHeaderParser(policy=policy.default).parsebytes(raw)
            if not _reply_header_ok(msg,self.owner,self.dot,rid,parent):continue
            if stop():return None
            full=_ok(c.uid("FETCH",uid,
                  "(UID RFC822.SIZE BODY.PEEK[]<0."+str(MAX_BODY)+">)"),"gmail_imap_body_fetch_failed")
            raw2=_literal(full,uid,False)
            if raw2 is None:continue
            # Validate again on full content in case the mailbox changed during fetch.
            msg2=BytesParser(policy=policy.default).parsebytes(raw2)
            if not _reply_header_ok(msg2,self.owner,self.dot,rid,parent):continue
            from core import consent
            since=consent(self._store,"media") if self._store is not None else 0
            asset=_reply_media(msg2) if since and job["created"]>since else None
            try:body=_plain_reply(raw2)
            except BridgeError:
                if asset is None:
                    if not (since and job["created"]>since and any(msg2.iter_attachments())):continue
                    body="收到含附件的回复，但附件不符合本机转发格式或大小限制；请查看 Gmail 原邮件。"
                else:body="附件请在微信接收；如未收到，请查看 Gmail 原邮件。"
            if asset is None and since and job["created"]>since and any(msg2.iter_attachments()) and "Gmail 原邮件" not in body:
                body+="\n\n（此回复含未转发的附件，请查看 Gmail 原邮件。）"
            if stop():return None
            if asset is not None:return uid.decode("ascii"),body,asset
            return uid.decode("ascii"),body
        return None

    def reply(self,job):
        self._receipt(job)  # retain pre-network receipt rejection
        with self._imap() as c:
            return self._reply_on(c,job,lambda:False)

    def notices(self,since,now,stop=lambda:False,seen=lambda _:False):
        # Narrow server SEARCH; verify exact headers before reading a body.
        # Separate bounded session so this cannot contaminate ordinary replies.
        from datetime import datetime,timezone,timedelta
        start=datetime.fromtimestamp(since/1000,tz=timezone.utc)-timedelta(days=2)
        months=("Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec")
        date=f"{start.day:02}-{months[start.month-1]}-{start.year:04}"
        self._thread_check()
        self.close()
        if stop():return
        with self._imap() as c:
            ids=_ok(c.uid("SEARCH",None,"FROM",_quoted_ascii(self.dot),"HEADER","Subject",_quoted_ascii("[WXD-NOTIFY:"),"SINCE",date),"gmail_notice_search_failed")
            for uid in _notice_uids(ids):
                if stop():return
                head=_ok(c.uid("FETCH",uid,"(UID RFC822.SIZE INTERNALDATE BODY.PEEK[HEADER.FIELDS ("+NOTICE_FIELDS+")]<0."+str(MAX_HEADER)+">)"),"gmail_notice_header_failed")
                receive=_notice_time(head)
                if receive is None or not since<receive<=now:continue
                raw=_literal(head,uid,True)
                if raw is None:continue
                message=BytesHeaderParser(policy=policy.default).parsebytes(raw)
                try:match=_notice_header(message,self.owner,self.dot)
                except BridgeError:continue
                if not match or not _notice_signed_date(message,since,now) or stop() or seen(match[1]):continue
                full=_ok(c.uid("FETCH",uid,"(UID RFC822.SIZE INTERNALDATE BODY.PEEK[]<0."+str(MAX_BODY)+">)"),"gmail_notice_body_failed")
                if _notice_time(full)!=receive:continue
                raw2=_literal(full,uid,False)
                if raw2 is None:continue
                message=BytesParser(policy=policy.default).parsebytes(raw2)
                try:valid=_notice_header(message,self.owner,self.dot)==match and _notice_signed_date(message,since,now)
                except BridgeError:valid=False
                if not valid:continue
                # Standalone pushes must remain short & pure text, not process attachments.
                if message.is_multipart() or message.get_content_type()!="text/plain" or message.get_filename():continue
                try:body=_plain_reply(raw2)
                except BridgeError:continue
                yield (*match,body,receive)

    def _thread_check(self):
        if threading.get_ident()!=self._owner_thread:
            raise BridgeError("gmail_imap_session_thread_mismatch")

    def _drop_session(self,exc=None):
        manager=self._session_context
        self._session_context=None
        self._session=None
        self._session_jobs=self._session_batches=0
        if manager is not None:
            if exc is None:manager.__exit__(None,None,None)
            else:manager.__exit__(type(exc),exc,exc.__traceback__)

    def close(self):
        """Release cached read-only INBOX; call on worker idle or shutdown."""
        self._thread_check()
        self._drop_session()

    def _session_expired(self):
        return (self._session is not None and
                (time.monotonic()-self._session_started>=SESSION_TTL or
                 self._session_jobs>=SESSION_MAX_JOBS or self._session_batches>=SESSION_MAX_BATCHES))

    def _batch_connection(self):
        if self._session_expired():self.close()
        if self._session is None:
            manager=self._imap()
            self._session=manager.__enter__()
            self._session_context=manager
            self._session_started=time.monotonic()
        return self._session

    def reply_batch(self,jobs,stop=lambda:False):
        """One short-lived read-only IMAP session across consecutive nonempty batches.
        No concurrent/background accesses; every search is anchored to a known receipt.
        Caller must close on idle/shutdown and close generator on early termination.
        """
        self._thread_check()
        if self._batch_active:raise BridgeError("gmail_imap_batch_already_active")
        self._batch_active=True
        completed=False
        counted_session=None
        try:
            if stop():return
            found=False
            for job in jobs:
                if stop():return
                self._receipt(job)
                found=True
                c=self._batch_connection()
                if c is not counted_session:
                    self._session_batches+=1
                    counted_session=c
                self._session_jobs+=1
                result=self._reply_on(c,job,stop)
                if stop():return
                yield job,result
            if not found:self.close()
            elif self._session_expired():self.close()
            completed=True
        except BaseException as exc:
            # _imap classifies network failures and guarantees cleanup.
            # Closing a generator early throws GeneratorExit and closes the session.
            self._drop_session(exc)
            raise
        finally:
            if not completed:self.close()
            self._batch_active=False


def login(cfg,store):
    """Called only by explicit local auth-app-password command, never by demo/status."""
    owner,dot=_addresses(cfg)
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise BridgeError("interactive_terminal_required_for_password")
    print("Google App Password: use ONLY a newly generated 16-character application password.")
    print("Account:",owner,"Recipient:",dot)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error",getpass.GetPassWarning)
            secret=_normalize_password(getpass.getpass("App Password (hidden; press Enter): "))
    except getpass.GetPassWarning:
        raise BridgeError("secure_password_entry_unavailable") from None
    # Verify fixed account on the two official TLS endpoints before saving.
    AppMail(cfg,store,password=secret)
    with store.tx():
        store.put("gmail_app_password",json.dumps({"owner":owner,"dot":dot,"password":secret}))
        store.put("mail_transport","app-password")
        store.put("gmail_credentials","")

def _notice_header(msg,owner,dot):
    # Require exactly the configured addresses and Gmail's receiving trace.
    # An auth result alone is insufficient for standalone messages: also
    # require a valid DKIM identity in the Dotmail sender's exact domain.
    from mail import _auth_results,_auth_properties,_one,_no_extra_recipients,MSGID
    from core import NOTICE_TOPIC
    if msg.defects or not _gmail_auth_trace(msg,owner):return
    h=_header_map(_items(msg))
    if not _only_addr(h,"from",dot) or not _only_addr(h,"to",owner) or not _no_extra_recipients(h):return
    for n in ("reply-to","sender"):
        if h.get(n) and not _only_addr(h,n,dot):return
    if h.get("in-reply-to") or h.get("references"):return
    if not MSGID.fullmatch(_one(h,"message-id")) or not _auth_results(h,dot):return
    vals=[_auth_properties(x) for x in h.get("authentication-results",[]) if re.match(r"^\s*mx\.google\.com\s*;",x,re.I)]
    domains={dot.rsplit("@",1)[1],"dotmail.com"}
    if len(vals)!=1 or vals[0] is None:return
    passed=False
    for clause in vals[0].split(";")[1:]:
        if not re.match(r"^\s*dkim\s*=\s*pass(?:\s|$)",clause,re.I):continue
        ids=re.findall(r"(?:^|\s)header\.i\s*=\s*([^\s;]+)",clause,re.I)
        if len(ids)==1 and ids[0].startswith("@") and ids[0][1:].lower() in domains:passed=True
    if not passed:return
    # Demand the Gmail DKIM pass refers to a signature that authenticated the
    # routing-critical headers and the complete body (no partial body length).
    for line in h.get("dkim-signature",[]):
        fields={}
        for part in line.replace("\r","").replace("\n","").split(";"):
            if not part.strip():continue
            k,eq,v=part.strip().partition("=")
            if not eq or k in fields:break
            fields[k]=v.strip()
        else:
            sig=re.sub(r"\s+","",fields.get("b",""))
            covered=set(fields.get("h","").lower().replace(" ","").split(":"))
            if fields.get("d","").lower() not in domains or fields.get("a","").lower() not in ("rsa-sha256","ed25519-sha256") or "l" in fields or not {"from","to","subject","message-id","date"}<=covered:continue
            if len(sig)<16:continue
            for clause in vals[0].split(";")[1:]:
                if not re.match(r"^\s*dkim\s*=\s*pass(?:\s|$)",clause,re.I):continue
                b=re.findall(r"(?:^|\s)header\.b\s*=\s*([A-Za-z0-9+/=]+)(?=\s|$)",clause)
                ids=re.findall(r"(?:^|\s)header\.i\s*=\s*([^\s;]+)",clause,re.I)
                if len(b)==1 and len(b[0])>=6 and sig.startswith(b[0]) and ids==["@"+fields["d"].lower()]:break
            else:continue
            break
    else:return
    m=NOTICE_TOPIC.fullmatch(_one(h,"subject"))
    return m.groups() if m else None
def _notice_signed_date(msg,since,now):
    from email.utils import parsedate_to_datetime
    from mail import _one
    try:
        stamp=parsedate_to_datetime(_one(_header_map(_items(msg)),"date"))
        return stamp.tzinfo is not None and since < int(stamp.timestamp()*1000) <= now+60_000
    except (ValueError,TypeError,OverflowError):return False
def _notice_time(data):
    # IMAP INTERNALDATE, not attacker-controlled Date, and strict timezone.
    from datetime import datetime
    if not isinstance(data,list):return
    meta=[x[0] for x in data if isinstance(x,tuple) and len(x)==2]
    if len(meta)!=1 or not isinstance(meta[0],bytes):return
    matched=re.findall(rb'\bINTERNALDATE "([0-9 ]{2}-[A-Za-z]{3}-[0-9]{4} [0-9:]{8} [+-][0-9]{4})"',meta[0])
    if len(matched)!=1:return
    try:
        raw=matched[0].strip().decode("ascii")
        months=("Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec")
        month=months.index(raw.split("-")[1].title())+1
        return int(datetime.strptime(re.sub(r"-(?:[A-Za-z]{3})-",f"-{month:02}-",raw,count=1),"%d-%m-%Y %H:%M:%S %z").timestamp()*1000)
    except (ValueError,OverflowError):return
def _notice_uids(data):
    if not isinstance(data,list) or len(data)!=1 or not isinstance(data[0],bytes) or len(data[0])>3000:return []
    ids=data[0].split()
    if len(ids)>256 or len(set(ids))!=len(ids) or any(not UID.fullmatch(n) for n in ids):return []
    return sorted(ids,key=int,reverse=True)[:6]


def _reply_media(message):
    """One bounded attachment, returned only after the caller matched a trusted reply."""
    from weixin import media_bytes
    if not message.is_multipart() or message.defects:return
    parts=list(message.iter_attachments())
    if len(parts)!=1:return
    p=parts[0]
    if p.is_multipart() or p.get_content_disposition()!="attachment":return
    mime=p.get_content_type()
    fmt={"image/png":"png","image/jpeg":"jpeg","application/pdf":"pdf"}.get(mime)
    if not fmt:return
    try:
        raw=p.get_payload(decode=True)
        if p.defects or not isinstance(raw,bytes) or not 0<len(raw)<=128*1024:return
        return media_bytes(raw,fmt)
    except (BridgeError,ValueError,TypeError):return
