"""Text-only, single-owner inbox state machine. External delivery is at most one attempt."""
from __future__ import annotations
import contextlib, hashlib, json, sqlite3, time, uuid, re

WINDOW = 24 * 3600
MAX_TEXT_BYTES = 6000
MAX_WX_BYTES = 1800
MAX_FRAGMENTS = 8
PREFIX = "/dot "
# Never re-run an ambiguous send automatically. The user's mailbox is the audit trail.
class BridgeError(Exception):
    pass

class RetryableNetworkError(BridgeError):
    """Transient failure whose operation has no ambiguous message side effect."""

class PreSendNetworkError(RetryableNetworkError):
    """Transport failed before any message data was attempted; safe to requeue."""

class ReadNetworkError(RetryableNetworkError):
    """Transient failure on a read-only network operation."""

def accepted(m, owner, bot, since, now, prefix=PREFIX, *, natural=False):
    if not isinstance(m,dict) or m.get("from_user_id") != owner or m.get("to_user_id") != bot:
        return
    if m.get("group_id") or type(m.get("message_type")) is not int or m.get("message_type") != 1 or m.get("message_state") not in (None,0,2) or m.get("delete_time_ms"):
        return
    if any(m.get(k) for k in ("forward_msg","forwarded","forward_info","forward_message","is_forwarded")):
        return
    items=m.get("item_list")
    if not isinstance(items,list) or len(items)!=1 or not isinstance(items[0],dict):
        return
    item=items[0]
    if type(item.get("type")) is not int or item.get("type")!=1 or item.get("ref_msg") is not None or not isinstance(item.get("text_item"),dict):
        return
    if any(item.get(k) for k in ("forward_msg","forwarded","forward_info","forward_message","is_forwarded")):
        return
    body=item["text_item"].get("text")
    cs=m.get("create_time_ms")
    ctx=m.get("context_token")
    mid=m.get("message_id")
    if not isinstance(body,str) or len(body)>MAX_TEXT_BYTES or any(0xD800<=ord(ch)<=0xDFFF for ch in body) or len(body.encode())>MAX_TEXT_BYTES:
        return
    if body.startswith(prefix):body=body[len(prefix):].strip() # optional legacy command
    elif natural:body=body.strip()
    else:return
    if not body or not isinstance(ctx,str) or not 0<len(ctx)<=16384 or isinstance(mid,bool) or not isinstance(mid,(str,int)) or not 0<len(str(mid))<=128:
        return
    if type(cs) is not int or not max(since, now-WINDOW*1000)<cs<=now+60_000:
        return
    return str(mid),body,ctx,cs

def digest(*parts):
    return hashlib.sha256(json.dumps(parts,ensure_ascii=False).encode()).hexdigest()


WX_OUTCOMES={"not_attempted","no_response","service_ack","unconfirmed","paused","rejected_or_malformed","unknown"}

def safe_wx_diagnostic(value):
    """Allow only bounded diagnostic categories, statuses and shape flags."""
    v=value if isinstance(value,dict) else {}
    outcome=v.get("outcome")
    out={"outcome":outcome if isinstance(outcome,str) and outcome in WX_OUTCOMES else "unknown"}
    for k in ("ret","errcode"):
        x=v.get(k,"missing")
        out[k]=x if (type(x) is int and -(2**31)<=x<2**31) or (isinstance(x,str) and x in ("missing","invalid")) else "invalid"
    x=v.get("message_id","missing")
    out["message_id"]=x if isinstance(x,str) and x in ("missing","present","invalid") else "invalid"
    x=v.get("extra_fields",0)
    out["extra_fields"]=x if type(x) is int and 0<=x<=100 else 100
    return out

class Store:
    def __init__(self,path,seal,unseal):
        self.seal,self.unseal=seal,unseal
        self.c=sqlite3.connect(path,timeout=10)
        self.c.row_factory=sqlite3.Row
        self.c.executescript("""
        PRAGMA journal_mode=WAL; PRAGMA synchronous=FULL; PRAGMA secure_delete=ON;
        CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v BLOB NOT NULL);
        CREATE TABLE IF NOT EXISTS jobs(
          rid TEXT PRIMARY KEY, dedup TEXT UNIQUE NOT NULL, created INTEGER NOT NULL,
          phase TEXT NOT NULL, ctx BLOB, body BLOB, thread TEXT, sent_id TEXT, inbound_id TEXT);
        CREATE TABLE IF NOT EXISTS job_metrics(
          rid TEXT PRIMARY KEY, enqueued_ms INTEGER, smtp_claim_ms INTEGER,
          smtp_receipt_ms INTEGER, reply_matched_ms INTEGER, wx_claim_ms INTEGER,
          terminal_ms INTEGER, retries INTEGER);
        CREATE INDEX IF NOT EXISTS jobs_phase_created_idx ON jobs(phase,created,rid);
        CREATE INDEX IF NOT EXISTS jobs_created_idx ON jobs(created,rid);
        """)
        # Additive migration. Existing reply_ready bodies were already bounded
        # plaintext before encryption; NULL counters distinguish that format.
        with self.tx():
            columns={r["name"] for r in self.c.execute("PRAGMA table_info(jobs)")}
            if "fragment_count" not in columns:
                self.c.execute("ALTER TABLE jobs ADD COLUMN fragment_count INTEGER")
            if "fragment_next" not in columns:
                self.c.execute("ALTER TABLE jobs ADD COLUMN fragment_next INTEGER")
    @contextlib.contextmanager
    def tx(self):
        self.c.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.c.commit()
        except BaseException:
            self.c.rollback()
            raise
    def get(self,k,default=""):
        r=self.c.execute("SELECT v FROM meta WHERE k=?",(k,)).fetchone()
        return self.unseal(r[0]) if r else default
    def put(self,k,v):
        self.c.execute("INSERT OR REPLACE INTO meta VALUES(?,?)",(k,self.seal(v)))
    def configure(self,identity,now):
        # Internally binds jobs to an immutable tuple, not just the install directory.
        with self.tx():
            old=self.get("identity")
            if old and old!=identity:raise BridgeError("identity_changed")
            self.put("identity",identity)
            if not self.get("enabled_since"): self.put("enabled_since",str(now))
    def incoming_policy(self):
        mode=self.get("chat_policy","prefix") or "prefix"
        since=int(self.get("enabled_since","0") or "0")
        if mode=="prefix":return False,since
        if mode!="natural":raise BridgeError("natural_chat_state_invalid")
        try:cut=int(self.get("natural_since","0") or "0")
        except (ValueError,TypeError):raise BridgeError("natural_chat_state_invalid") from None
        if cut<=0 or since<=0:raise BridgeError("natural_chat_state_invalid")
        return True,max(since,cut)

    def activate_natural(self,identity,now,*,enable=False):
        """Explicitly confirmed natural-private-chat consent, bound to identity.

        Migration is atomic and never clears a cursor or changes prior jobs.
        Incoming messages at/before the transition are excluded; pending
        previously authorized jobs keep their original delivery state.
        Repeated starts keep the original cutover time.
        """
        if type(now) is not int or now<=0:raise BridgeError("natural_chat_state_invalid")
        with self.tx():
            old=self.get("identity")
            if old and old!=identity:raise BridgeError("identity_changed")
            enabled=self.get("enabled")=="yes"
            if enable:
                if enabled:raise BridgeError("natural_chat_already_enabled")
                self.put("identity",identity)
                self.put("enabled_since",str(now))
                self.put("enabled","yes")
            else:
                if not enabled or old!=identity:raise BridgeError("forwarding_disabled")
                active,since=self.incoming_policy()
                if not since or now<since:raise BridgeError("natural_chat_state_invalid")
                if active:return False
            self.put("chat_policy","natural")
            self.put("natural_since",str(now))
            return True

    def ingest(self,batch,owner,bot,now):
        natural,since=self.incoming_policy()
        if not since:raise BridgeError("not_enabled")
        cursor=batch.get("get_updates_buf")
        msgs=batch.get("msgs",[])
        if not isinstance(msgs,list) or len(msgs)>1000 or not isinstance(cursor,str) or not cursor:
            if not msgs and not cursor:return 0
            raise BridgeError("invalid_poll_no_cursor")
        n=0
        with self.tx():
            for m in msgs:
                x=accepted(m,owner,bot,since,now,natural=natural)
                if not x:continue
                mid,body,ctx,ts=x
                rid=uuid.uuid4().hex
                changed=self.c.execute("INSERT OR IGNORE INTO jobs(rid,dedup,created,phase,ctx,body) VALUES(?,?,?,'queued',?,?)",(rid,digest(bot,owner,mid),ts,self.seal(ctx),self.seal(body))).rowcount
                if changed:
                    self.c.execute("INSERT INTO job_metrics(rid,enqueued_ms,retries) VALUES(?,?,0)",(rid,now))
                n+=changed
            self.put("cursor",cursor)
        return n
    def rows(self,stage,limit=None,after=None):
        # All parameters stay bound. Bounded scheduler calls no longer load
        # every encrypted queued record merely to slice the first few.
        sql="SELECT * FROM jobs WHERE phase=?";args=[stage]
        if after is not None:
            created,rid=after
            sql+=" AND (created>? OR (created=? AND rid>?))";args.extend((created,created,rid))
        sql+=" ORDER BY created,rid"
        if limit is not None:
            if type(limit) is not int or not 1<=limit<=1000:raise BridgeError("invalid_processing_budget")
            sql+=" LIMIT ?";args.append(limit)
        return self.c.execute(sql,args).fetchall()
    def has_phase(self,stage):
        return self.c.execute("SELECT 1 FROM jobs WHERE phase=? LIMIT 1",(stage,)).fetchone() is not None
    def _metric(self,rid,column,now):
        # Caller owns a transaction. NULL means never observed. A backwards
        # wall-clock step leaves the affected timestamp unknown rather than
        # creating invented elapsed times.
        allowed=("smtp_claim_ms","smtp_receipt_ms","reply_matched_ms","wx_claim_ms","terminal_ms")
        if column not in allowed:raise ValueError
        if type(now) is not int or now<=0:return
        self.c.execute("INSERT OR IGNORE INTO job_metrics(rid) VALUES(?)",(rid,))
        r=self.c.execute("SELECT enqueued_ms,smtp_claim_ms,smtp_receipt_ms,reply_matched_ms,wx_claim_ms,terminal_ms FROM job_metrics WHERE rid=?",(rid,)).fetchone()
        fields=("enqueued_ms",)+allowed
        observed=[r[k] for k in fields[:fields.index(column)] if r[k] is not None]
        if not observed or now>=max(observed):
            self.c.execute("UPDATE job_metrics SET "+column+"=COALESCE("+column+",?) WHERE rid=?",(now,rid))

    def _terminal_many(self,where,args,now):
        for row in self.c.execute("SELECT rid FROM jobs WHERE "+where,args).fetchall():
            self._metric(row["rid"],"terminal_ms",now)

    def record_disabled(self,now=None):
        """Call inside the exclusive bulk-disable transaction BEFORE phases change."""
        if not self.c.in_transaction:raise BridgeError("disable_transaction_required")
        self._terminal_many("phase IN ('queued','mailed','reply_ready','mail_sending','wx_sending')",(),int(time.time()*1000) if now is None else now)

    def cancel_queued(self,rid,now=None):
        # Backend must hold exclusive stopped-worker lock. CAS additionally
        # prevents cancellation of a concurrently claimed/sent task.
        if not isinstance(rid,str) or not re.fullmatch(r"[0-9a-f]{32}",rid):return False
        return self.phase(rid,"queued","cancelled",now=now,body=None,ctx=None)

    def phase(self,rid,old,new,*,now=None,safe_retry=False,**fields):
        if not set(fields)<=set("ctx body thread sent_id inbound_id fragment_count fragment_next".split()):raise ValueError
        if safe_retry and (old,new)!=("mail_sending","queued"):raise ValueError
        now=int(time.time()*1000) if now is None else now
        args=[new,*fields.values(),rid,old]
        with self.tx():
            changed=self.c.execute("UPDATE jobs SET phase=?"+''.join(","+k+"=?" for k in fields)+" WHERE rid=? AND phase=?",args).rowcount==1
            if changed:
                metric={"mail_sending":"smtp_claim_ms","mailed":"smtp_receipt_ms","reply_ready":"reply_matched_ms","wx_sending":"wx_claim_ms","mail_unknown":"terminal_ms","expired":"terminal_ms","cancelled":"terminal_ms"}.get(new)
                # Rolling back a write claim on stop isn't a fresh match.
                if metric and (old,new)!=("wx_sending","reply_ready"):
                    self._metric(rid,metric,now)
                if safe_retry:
                    self.c.execute("INSERT OR IGNORE INTO job_metrics(rid) VALUES(?)",(rid,))
                    self.c.execute("UPDATE job_metrics SET retries=COALESCE(retries,0)+1 WHERE rid=?",(rid,))
            return changed
    def claim_wx(self,rid,index,count,*,now):
        """CAS exact next part and phase in one transaction, including legacy."""
        with self.tx():
            if count is None and index is None:
                changed=self.c.execute("UPDATE jobs SET phase='wx_sending',fragment_count=1,fragment_next=0 WHERE rid=? AND phase='reply_ready' AND fragment_count IS NULL AND fragment_next IS NULL",(rid,)).rowcount
            else:
                changed=self.c.execute("UPDATE jobs SET phase='wx_sending' WHERE rid=? AND phase='reply_ready' AND fragment_count=? AND fragment_next=?",(rid,count,index)).rowcount
            if changed:self._metric(rid,"wx_claim_ms",now)
            return changed==1

    def finish_wx(self,rid,phase,diagnostic,*,now=None):
        if phase not in ("done","wx_accepted_unconfirmed","wx_unknown"):raise ValueError
        # Commit an explicit ACK and the next index together. If a process
        # dies after the network call but before this transaction commits,
        # recovery sees wx_sending and will never repeat that fragment.
        with self.tx():
            row=self.c.execute("SELECT fragment_count,fragment_next FROM jobs WHERE rid=? AND phase='wx_sending'",(rid,)).fetchone()
            if row is None:raise BridgeError("unexpected_wechat_send_state")
            count,index=row
            if count is None and index is None:
                count,index=1,0
            if type(count) is not int or type(index) is not int or not 1<=count<=MAX_FRAGMENTS or not 0<=index<count:
                raise BridgeError("invalid_wechat_fragment_state")
            if phase=="done":
                index+=1
                if index<count:
                    self.c.execute("UPDATE jobs SET phase='reply_ready',fragment_count=?,fragment_next=? WHERE rid=? AND phase='wx_sending'",(count,index,rid))
                    self.put("last_wx_response",json.dumps(safe_wx_diagnostic(diagnostic)))
                    return
            elif phase=="wx_accepted_unconfirmed" and index+1<count:
                # The attempted part might have been delivered. No retry and
                # no later fragment: continuity can no longer be established.
                phase="wx_unknown"
            self.c.execute("UPDATE jobs SET phase=?,body=NULL,ctx=NULL,fragment_count=?,fragment_next=? WHERE rid=? AND phase='wx_sending'",(phase,count,index,rid))
            self._metric(rid,"terminal_ms",int(time.time()*1000) if now is None else now)
            self.put("last_wx_response",json.dumps(safe_wx_diagnostic(diagnostic)))
    def sweep(self,now):
        with self.tx():
            self._terminal_many("created<=? AND phase IN ('queued','mailed','reply_ready')",(now-WINDOW*1000,),now)
            self.c.execute("UPDATE jobs SET phase='expired',ctx=NULL,body=NULL WHERE created<=? AND phase IN ('queued','mailed','reply_ready')",(now-WINDOW*1000,))
            self.c.execute("UPDATE jobs SET body=NULL,ctx=NULL WHERE phase IN ('mail_unknown','wx_unknown') AND created<?",(now-WINDOW*1000,))
            self.c.execute("DELETE FROM jobs WHERE created<?",(now-7*WINDOW*1000,))
            self.c.execute("DELETE FROM job_metrics WHERE NOT EXISTS(SELECT 1 FROM jobs WHERE jobs.rid=job_metrics.rid)")
    def recover(self):
        with self.tx():
            self._terminal_many("phase IN ('mail_sending','wx_sending')",(),int(time.time()*1000))
            self.c.execute("UPDATE jobs SET phase='mail_unknown',body=NULL,ctx=NULL WHERE phase='mail_sending'")
            self.c.execute("UPDATE jobs SET phase='wx_unknown',body=NULL,ctx=NULL WHERE phase='wx_sending'")

def fragment_reply(text):
    """Deterministic UTF-8 split. Single replies retain existing presentation."""
    if not isinstance(text,str):raise BridgeError("no_plaintext_reply")
    text=text.strip()
    if not text:raise BridgeError("no_plaintext_reply")
    try:raw=text.encode("utf8")
    except UnicodeError:raise BridgeError("invalid_reply_utf8") from None
    if len(raw)<=MAX_WX_BYTES:return [text]
    # Count/index are one decimal digit; reserve first-part notice space
    # throughout for simple deterministic splitting.
    note="\uff08\u672a\u6536\u9f50\u8bf7\u67e5\u770b Gmail \u539f\u90ae\u4ef6\uff09\n"
    capacity=MAX_WX_BYTES-len(("[1/8]\n"+note).encode("utf8"))
    suffix="\n\n\uff08\u56de\u590d\u5df2\u622a\u65ad\uff0c\u5b8c\u6574\u5185\u5bb9\u8bf7\u67e5\u770b Gmail \u539f\u90ae\u4ef6\uff09".encode("utf8")
    chunks=[]
    while raw and len(chunks)<MAX_FRAGMENTS:
        n=capacity
        if len(chunks)==MAX_FRAGMENTS-1 and len(raw)>capacity:
            n-=len(suffix)
        chunk=raw[:n].decode("utf8",errors="ignore")
        consumed=len(chunk.encode("utf8"))
        if not consumed:raise BridgeError("invalid_reply_utf8")
        raw=raw[consumed:]
        if raw and len(chunks)==MAX_FRAGMENTS-1:
            chunk+=suffix.decode("utf8")
        chunks.append(chunk)
    count=len(chunks)
    return [f"[{i+1}/{count}]\n"+(note if i==0 else "")+chunk for i,chunk in enumerate(chunks)]

def render_reply(text):
    """Compatibility helper returning the first numbered part for long replies."""
    return fragment_reply(text)[0]

def _reply_payload(store,text):
    parts=fragment_reply(text)
    return store.seal(parts[0] if len(parts)==1 else json.dumps(parts,ensure_ascii=False)),len(parts)

def _fragment_for(store,j):
    body=store.unseal(j["body"])
    count,index=j["fragment_count"],j["fragment_next"]
    if count is None and index is None:
        # Never attempt to reassemble or reinterpret a legacy truncated body.
        count,index=1,0
    if type(count) is not int or type(index) is not int or not 1<=count<=MAX_FRAGMENTS or not 0<=index<count:
        raise BridgeError("invalid_wechat_fragment_state")
    if count==1:
        part=body
    else:
        try:parts=json.loads(body)
        except (TypeError,ValueError):raise BridgeError("invalid_wechat_fragment_body") from None
        if not isinstance(parts,list) or len(parts)!=count or any(not isinstance(part,str) or not part.startswith(f"[{i+1}/{count}]\n") or not 0<len(part.encode("utf8"))<=MAX_WX_BYTES for i,part in enumerate(parts)):
            raise BridgeError("invalid_wechat_fragment_body")
        part=parts[index]
    if not isinstance(part,str) or not part.strip() or len(part.encode("utf8"))>MAX_WX_BYTES:
        raise BridgeError("invalid_wechat_fragment_body")
    request_id=j["rid"] if count==1 else digest("wx-fragment-v1",j["rid"],index,count)[:32]
    return part,request_id

def _send_ready(store,weixin,clock,stop,budget=None):
    # Limit external sends, not jobs: each fragment consumes a budget slot.
    sent=0
    jobs=store.rows("reply_ready",limit=budget) if budget is not None else store.rows("reply_ready")
    for initial in jobs:
        j=initial
        while j is not None and j["phase"]=="reply_ready":
            if stop() or (budget is not None and sent>=budget):return sent
            if clock()-j["created"]>=WINDOW*1000:
                store.phase(j["rid"],"reply_ready","expired",now=clock(),body=None,ctx=None)
                break
            ctx=store.unseal(j["ctx"])
            body,request_id=_fragment_for(store,j)
            if not store.claim_wx(j["rid"],j["fragment_next"],j["fragment_count"],now=clock()):break
            if stop():
                store.phase(j["rid"],"wx_sending","reply_ready",now=clock());return sent
            # Recheck expiration immediately before the network boundary.
            if clock()-j["created"]>=WINDOW*1000:
                store.phase(j["rid"],"wx_sending","expired",now=clock(),body=None,ctx=None)
                break
            try:
                sent+=1
                receipt=weixin.send(ctx,body,request_id)
                if receipt not in ("done","wx_accepted_unconfirmed"):
                    raise BridgeError("invalid_wechat_send_receipt")
            except Exception as exc:
                store.finish_wx(j["rid"],"wx_unknown",getattr(weixin,"last_send_diagnostic",None),now=clock())
                if isinstance(exc,RetryableNetworkError):
                    raise BridgeError("wechat_write_outcome_unknown") from None
                raise
            store.finish_wx(j["rid"],receipt,getattr(weixin,"last_send_diagnostic",None),now=clock())
            j=store.c.execute("SELECT * FROM jobs WHERE rid=?",(j["rid"],)).fetchone()
    return sent

def _pending_read_window(store,budget,cursor):
    # Indexed, two bounded queries give a fair cyclic window without loading
    # all pending context tokens or restarting from the head if mark vanished.
    if budget is None:return store.rows("mailed")
    mark=cursor[0] if cursor else None
    result=store.rows("mailed",limit=budget,after=mark)
    if mark is not None and len(result)<budget:
        seen={j["rid"] for j in result}
        for j in store.rows("mailed",limit=budget-len(result)):
            if j["rid"] not in seen:result.append(j)
    return result


def process(store,mail,weixin,clock=lambda:int(time.time()*1000),stop=None,*,send_mail=True,read_mail=True,
            send_budget=None,read_budget=None,read_cursor=None,wx_budget=None):
    # Budgets limit per-pass external operations, not total retained history.
    # Defaults remain compatible with deterministic/offline callers.
    for b in (send_budget,read_budget,wx_budget):
        if b is not None and (type(b) is not int or not 1<=b<=1000):raise BridgeError("invalid_processing_budget")
    stop=stop or (lambda: False)
    if stop():return
    store.sweep(clock())
    # Previously verified replies need not wait behind a new SMTP connection,
    # especially while the mail side is experiencing a transient outage.
    wx_used=_send_ready(store,weixin,clock,stop,wx_budget)
    queued=(store.rows("queued",limit=send_budget) if send_budget is not None else store.rows("queued")) if send_mail else ()
    for j in queued:
        if stop():return
        if clock()-j["created"]>=WINDOW*1000:continue
        body=store.unseal(j["body"])
        if not store.phase(j["rid"],"queued","mail_sending",now=clock()):continue
        if stop():
            store.phase(j["rid"],"mail_sending","queued",now=clock());return
        try:
            thread,msgid=mail.send(j["rid"],body)
            if not thread or not msgid:raise BridgeError("missing_mail_receipt")
        except PreSendNetworkError:
            # Adapter proved message data was never attempted. Preserve both
            # encrypted inputs and return to the pending state atomically.
            if not store.phase(j["rid"],"mail_sending","queued",now=clock(),safe_retry=True):
                raise BridgeError("unexpected_mail_send_state") from None
            raise
        except Exception as exc:
            store.phase(j["rid"],"mail_sending","mail_unknown",now=clock(),body=None,ctx=None)
            # Any retryable classification other than the narrowly proven
            # pre-send class cannot authorize a retry at a write boundary.
            if isinstance(exc,RetryableNetworkError):
                raise BridgeError("mail_write_outcome_unknown") from None
            raise
        store.phase(j["rid"],"mail_sending","mailed",now=clock(),body=None,thread=thread,sent_id=msgid)
    pending=_pending_read_window(store,read_budget,read_cursor) if read_mail else ()
    if pending:
        # App-password IMAP adapter may reuse one read-only session across
        # this snapshot. Legacy adapters continue to read each job separately.
        batch=getattr(mail,"reply_batch",None)
        known={j["rid"]:j for j in pending}
        seen=set()
        if stop():return
        replies=iter(batch(pending,stop=stop) if callable(batch) else ((j,mail.reply(j)) for j in pending))
        try:
            while not stop():
                try:presented,reply=next(replies)
                except StopIteration:break
                if stop():return
                try:rid=presented["rid"]
                except (KeyError,IndexError,TypeError):
                    raise BridgeError("invalid_reply_batch_job") from None
                if not isinstance(rid,str) or rid not in known or rid in seen:
                    raise BridgeError("invalid_reply_batch_job")
                j=known[rid]
                seen.add(rid)
                if read_cursor is not None:
                    read_cursor[:]=[(j["created"],rid)]
                if reply:
                    mid,body=reply
                    payload,count=_reply_payload(store,body)
                    store.phase(j["rid"],"mailed","reply_ready",now=clock(),body=payload,inbound_id=mid,fragment_count=count,fragment_next=0)
        finally:
            close=getattr(replies,"close",None)
            if callable(close):close()
    if not store.has_phase("mailed"):
        close=getattr(mail,"close",None)
        if callable(close):close()
    if wx_budget is None or wx_used<wx_budget:
        _send_ready(store,weixin,clock,stop,None if wx_budget is None else wx_budget-wx_used)

