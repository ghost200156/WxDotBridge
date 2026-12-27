"""Owner-only Gmail adapter. No ambient OAuth credentials or mailbox enumeration."""
from __future__ import annotations

import base64
import binascii
import json
import re
from email import policy, errors
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import getaddresses
from pathlib import Path
from urllib.parse import quote

from core import BridgeError

SCOPES = (
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/gmail.readonly",
)
BASE = "https://gmail.googleapis.com/gmail/v1/users/me/"
LIMIT = 512 * 1024
ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
RID = re.compile(r"^[0-9a-f]{32}$")
ADDR = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_" + r"\x60" + r"{|}~-]{1,64}@[A-Za-z0-9.-]{1,253}$")
MSGID = re.compile(r"^<[!-~]{1,250}>$")
NAMES = ("From", "To", "Subject", "Message-ID", "In-Reply-To", "References",
         "Authentication-Results", "Cc", "Bcc", "Auto-Submitted", "Reply-To", "Sender")


def _address(value):
    if not isinstance(value, str) or not ADDR.fullmatch(value):
        raise BridgeError("invalid_mail_address")
    return value.lower()


def _valid(value, pattern):
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise BridgeError("invalid_mail_identifier")
    return value


def _read_json_file(path):
    with Path(path).open("rb") as f:
        data = f.read(65537)
    if len(data) > 65536:
        raise BridgeError("oauth_client_file_too_large")
    return json.loads(data)


def _validate_client(client):
    if set(client) != {"installed"}:
        raise BridgeError("oauth_requires_desktop_client")
    info = client["installed"]
    if not info["client_id"].endswith(".apps.googleusercontent.com"):
        raise BridgeError("oauth_invalid_client")
    if info["auth_uri"] != "https://accounts.google.com/o/oauth2/auth":
        raise BridgeError("oauth_invalid_endpoint")
    if info["token_uri"] != "https://oauth2.googleapis.com/token":
        raise BridgeError("oauth_invalid_endpoint")
    return client


def login(cfg, store):
    """Only called by the explicit local auth command. Google controls consent."""
    from google_auth_oauthlib.flow import InstalledAppFlow

    expected = _address(cfg["owner_email"])
    _address(cfg["dot_email"])
    try:
        client = _validate_client(_read_json_file(cfg["oauth_client_file"]))
        flow = InstalledAppFlow.from_client_config(
            client, scopes=list(SCOPES), autogenerate_code_verifier=True
        )
        # Avoid printing auth URLs/PKCE state; browser consent belongs to owner.
        creds = flow.run_local_server(
            host="127.0.0.1", port=0, open_browser=True, access_type="offline",
            prompt="consent", timeout_seconds=180,
            authorization_prompt_message=None,
            success_message="Authorization received. Return to the local terminal.",
        )
        if not creds.refresh_token or set(creds.granted_scopes or creds.scopes or []) != set(SCOPES):
            raise BridgeError("oauth_send_and_readonly_required")
        # Validate owner before storing anything.
        mail = Mail(cfg, store, credentials=creds, persist=False)
        if mail.owner != expected:
            raise BridgeError("gmail_identity_mismatch")
        with store.tx():
            store.put("gmail_credentials", creds.to_json())
    except BridgeError:
        raise
    except Exception:
        raise BridgeError("gmail_authorization_failed") from None


def _header_map(entries):
    headers = {}
    for h in entries or []:
        key, val = h.get("name", "").lower(), h.get("value", "")
        if not isinstance(val, str) or len(val) > 32768:
            raise BridgeError("invalid_mail_header")
        headers.setdefault(key, []).append(val)
    return headers


def _one(headers, name):
    values = headers.get(name.lower(), [])
    return values[0].strip() if len(values) == 1 else ""


def _only_addr(headers, name, expected):
    vals = headers.get(name.lower(), [])
    if len(vals) != 1:
        return False
    parsed = getaddresses(vals)
    if len(parsed) != 1:
        return False
    try:
        return _address(parsed[0][1]) == expected
    except BridgeError:
        return False


def _no_extra_recipients(headers):
    return all(not any(x.strip() for x in headers.get(h, [])) for h in ("cc", "bcc"))


def _auth_properties(value):
    """Ignore RFC comments/quoted text before matching Google result clauses.

    The required domains are ordinary unquoted properties in Gmail's result.
    A quoted diagnostic string or nested comment cannot count as an auth property.
    """
    out=[];depth=0;quoted=False;escaped=False
    for ch in value:
        if escaped:
            escaped=False
            continue
        if depth:
            if ch=="\\":escaped=True
            elif ch=="(":depth+=1
            elif ch==")":depth-=1
            continue
        if quoted:
            if ch=="\\":escaped=True
            elif ch=='"':quoted=False
            continue
        if ch=="(":
            depth=1;out.append(" ")
        elif ch=='"':
            quoted=True;out.append(" ")
        else:out.append(ch)
    if depth or quoted or escaped:return None
    return "".join(out)


def _auth_results(headers, dot):
    # Trust only the unique top-level Gmail authentication result for mx.google.com.
    # A sender-supplied duplicate matching this authserv-id is ambiguous and rejected.
    matches = [v for v in headers.get("authentication-results", [])
               if re.match(r"^\s*mx\.google\.com\s*;", v, re.I)]
    if len(matches) != 1:
        return False
    domain = dot.rsplit("@", 1)[1]
    clean=_auth_properties(matches[0])
    if clean is None:return False
    vals = clean.split(";")[1:]
    checks = [v for v in vals if re.match(r"^\s*dmarc\s*=", v, re.I)]
    if len(checks) != 1:
        return False
    # Google's header.from value is a domain, not a user-controlled display name.
    dmarc = checks[0]
    if not re.match(r"^\s*dmarc\s*=\s*pass(?:\s|$)", dmarc, re.I):
        return False
    found = re.findall(r"(?:^|\s)header\.from\s*=\s*([A-Za-z0-9.-]+)(?=\s|$)", dmarc, re.I)
    if len(found)!=1:return False
    authenticated=found[0].lower()
    if authenticated==domain and authenticated!="dotmail.com":
        return True  # Existing exact-domain authentication rule.
    # Specific observed Dotmail organizational-domain signature. The private
    # recipient remains the exact configured address; no general parent/suffix
    # relaxation and no reliance on another service's valid DKIM signature.
    if authenticated!="dotmail.com" or not re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)*dotmail\.com",domain):
        return False
    for result in vals:
        if not re.match(r"^\s*dkim\s*=\s*pass(?:\s|$)",result,re.I):
            continue
        identities=re.findall(r"(?:^|\s)header\.i\s*=\s*([^\s;]+)(?=\s|$)",result,re.I)
        if len(identities)==1 and identities[0].lower()=="@dotmail.com":
            return True
    return False


def _original(headers, owner, dot, rid):
    if not _only_addr(headers,"from",owner) or not _only_addr(headers,"to",dot):
        return ""
    if not _no_extra_recipients(headers) or _one(headers,"subject") != "[WXD:" + rid + "]":
        return ""
    mid = _one(headers,"message-id")
    # Some providers rewrite outbound IDs. Only accept the ID from our explicit sent receipt.
    return mid if MSGID.fullmatch(mid) else ""


def _reply_ok(headers, dot, owner, rid, original_mid):
    if not _only_addr(headers,"from",dot) or not _only_addr(headers,"to",owner):
        return False
    if not _no_extra_recipients(headers):
        return False
    # No different Reply-To/Sender; no automated notifications or mailing lists.
    for name in ("reply-to","sender"):
        if headers.get(name) and not _only_addr(headers,name,dot):
            return False
    if headers.get("auto-submitted") and _one(headers,"auto-submitted").lower() != "no":
        return False
    if _one(headers,"subject") not in {"[WXD:" + rid + "]","Re: [WXD:" + rid + "]","RE: [WXD:" + rid + "]"}:
        return False
    if _one(headers,"in-reply-to") != original_mid:
        return False
    if headers.get("references") and original_mid not in _one(headers, "references").split():
        return False
    if not MSGID.fullmatch(_one(headers,"message-id")) or _one(headers,"message-id") == original_mid:
        return False
    return _auth_results(headers, dot)


def _plain_reply(raw):
    if not isinstance(raw,bytes) or not 0<len(raw)<=LIMIT//2:
        raise BridgeError("mail_reply_body_too_large_or_invalid")
    try:
        msg = BytesParser(policy=policy.default).parsebytes(raw)
        if msg.get_content_disposition() == "attachment":
            raise BridgeError("mail_reply_attachment_only")
        part = msg.get_body(preferencelist=("plain",)) if msg.is_multipart() else msg
        if not part or part.get_content_type() != "text/plain" or part.get_filename():
            raise BridgeError("mail_reply_no_plaintext")
        text = part.get_content(errors="strict")
        if msg.defects or part.defects or not isinstance(text,str):
            raise BridgeError("mail_reply_invalid_mime")
        if len(text.encode("utf8"))>LIMIT//2:
            raise BridgeError("mail_reply_body_too_large_or_invalid")
    except BridgeError:
        raise
    except (errors.MessageError,LookupError,ValueError,TypeError,UnicodeError,RecursionError):
        raise BridgeError("mail_reply_invalid_mime") from None
    # Forward only non-quoted reply text. Do not include the original forwarded prompt.
    out=[]
    for line in text.splitlines():
        if re.match(r"^(?:On .{0,300}wrote:|[- ]{2,}Original Message[- ]{2,}|发件人[:：]|>+)",line.strip(),re.I):
            break
        out.append(line)
    result="\n".join(out).strip()
    if not result:
        raise BridgeError("mail_reply_no_plaintext")
    # Transport byte bound is already checked above. Keep reply intact so core's
    # fragment limit can attach a visible truncation marker rather than silently cut it.
    return result


class Mail:
    def __init__(self, cfg, store, *, credentials=None, persist=True):
        import requests
        from google.oauth2.credentials import Credentials
        self.owner = _address(cfg["owner_email"])
        self.dot = _address(cfg["dot_email"])
        if self.owner == self.dot:
            raise BridgeError("gmail_owner_and_dot_must_differ")
        self.store=store
        self.persist=persist
        self.session=requests.Session()
        # Do not follow API redirects. Do not use an ambient proxy, cookie or .netrc credential.
        self.session.trust_env=False
        if credentials is None:
            secret=store.get("gmail_credentials")
            if not secret:
                raise BridgeError("gmail_authorization_required")
            try:
                saved=json.loads(secret)
                if set(saved.get("scopes") or []) != set(SCOPES):
                    raise BridgeError("gmail_invalid_scopes")
                if saved.get("token_uri") != "https://oauth2.googleapis.com/token":
                    raise BridgeError("oauth_invalid_endpoint")
                credentials=Credentials.from_authorized_user_info(saved, scopes=list(SCOPES))
            except BridgeError:
                raise
            except Exception:
                raise BridgeError("gmail_reauthorization_required") from None
        self.credentials=credentials
        if self._api("GET","profile",params={"fields":"emailAddress"}).get("emailAddress","").lower()!=self.owner:
            raise BridgeError("gmail_identity_mismatch")

    def _api(self, method, path, *, params=None, payload=None):
        import requests
        from google.auth.transport.requests import Request
        creds=self.credentials
        if not creds.valid:
            try:
                creds.refresh(Request(session=self.session))
                if self.persist:
                    with self.store.tx():
                        self.store.put("gmail_credentials",creds.to_json())
            except Exception:
                raise BridgeError("gmail_reauthorization_required") from None
        try:
            # This is a single HTTP attempt; never call messages.send a second time.
            with self.session.request(method, BASE + path, params=params,
                                      json=payload, headers={"Authorization":"Bearer "+creds.token},
                                      timeout=(10,30), allow_redirects=False, stream=True) as rsp:
                if rsp.status_code != 200:
                    if rsp.status_code in (401,403):
                        raise BridgeError("gmail_authorization_or_permission_required")
                    raise BridgeError("gmail_api_request_failed")
                chunks=bytearray()
                for item in rsp.iter_content(16384):
                    chunks.extend(item)
                    if len(chunks)>LIMIT:
                        raise BridgeError("gmail_response_too_large")
                result=json.loads(chunks)
                if not isinstance(result,dict):
                    raise BridgeError("gmail_invalid_response")
                return result
        except BridgeError:
            raise
        except Exception:
            raise BridgeError("gmail_request_outcome_unknown") from None

    def send(self, rid, text):
        _valid(rid,RID)
        if not isinstance(text,str) or not text.strip() or len(text.encode())>6000:
            raise BridgeError("mail_invalid_text")
        msg=EmailMessage()
        msg["From"]=self.owner
        msg["To"]=self.dot
        msg["Subject"]="[WXD:"+rid+"]"
        msg["Message-ID"]="<wxdb."+rid+"@"+self.owner.rsplit("@",1)[1]+">"
        msg.set_content(text)
        data=base64.urlsafe_b64encode(msg.as_bytes(policy=policy.SMTP)).decode("ascii")
        out=self._api("POST","messages/send",payload={"raw":data})
        return _valid(out.get("threadId"),ID),_valid(out.get("id"),ID)

    def reply(self, job):
        thread=_valid(job["thread"],ID)
        sent_id=_valid(job["sent_id"],ID)
        rid=_valid(job["rid"],RID)
        meta=self._api("GET","threads/"+quote(thread,safe=""),params={
            "format":"metadata","metadataHeaders":list(NAMES),
            "fields":"id,messages(id,threadId,labelIds,payload(headers),sizeEstimate)",
        })
        if meta.get("id")!=thread:
            raise BridgeError("gmail_unexpected_thread")
        rows=meta.get("messages",[])
        if not isinstance(rows,list) or len(rows)>100:
            raise BridgeError("gmail_thread_too_large")
        originals=[r for r in rows if r.get("id")==sent_id and r.get("threadId")==thread and "SENT" in r.get("labelIds",[])]
        if len(originals)!=1:
            return None
        original_mid=_original(_header_map(originals[0].get("payload",{}).get("headers",[])),self.owner,self.dot,rid)
        if not original_mid:
            return None
        for r in rows:
            labels=r.get("labelIds",[])
            if r.get("id")==sent_id or r.get("threadId")!=thread or any(x in labels for x in ("DRAFT","SENT","SPAM","TRASH")):
                continue
            h=_header_map(r.get("payload",{}).get("headers",[]))
            if not _reply_ok(h,self.dot,self.owner,rid,original_mid):
                continue
            if type(r.get("sizeEstimate")) is not int or not 0<r["sizeEstimate"]<LIMIT//2:
                continue
            mid=_valid(r.get("id"),ID)
            # Only the single matched and authenticated response body may be downloaded.
            full=self._api("GET","messages/"+quote(mid,safe=""),params={"format":"raw","fields":"id,threadId,labelIds,raw"})
            if full.get("id")!=mid or full.get("threadId")!=thread or any(x in full.get("labelIds",[]) for x in ("DRAFT","SENT","SPAM","TRASH")):
                raise BridgeError("gmail_unexpected_message")
            try:
                encoded=full["raw"]
                if not isinstance(encoded,str) or len(encoded)>LIMIT:
                    raise ValueError
                raw=base64.b64decode(encoded+"="*((-len(encoded))%4),altchars=b"-_",validate=True)
                if len(raw)>LIMIT//2:
                    raise ValueError
                parsed=BytesParser(policy=policy.default).parsebytes(raw)
                h2=_header_map([{"name":k,"value":str(v)} for k,v in parsed.raw_items()])
                if not _reply_ok(h2,self.dot,self.owner,rid,original_mid):
                    return None
                try:text=_plain_reply(raw)
                except BridgeError:continue
                return mid,text
            except (ValueError,KeyError,TypeError,binascii.Error,LookupError):
                raise BridgeError("gmail_invalid_reply") from None
        return None

