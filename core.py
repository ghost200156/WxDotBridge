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
            if "outgoing_media" not in columns:
                self.c.execute("ALTER TABLE jobs ADD COLUMN outgoing_media BLOB")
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
        media_since=consent(self,"media")
        with self.tx():
            for m in msgs:
                x=accepted(m,owner,bot,since,now,natural=natural)
                if x:
                    mid,body,ctx,ts=x
                    phase="queued"
                else:
                    extra=media_candidate(m,owner,bot,max(since,media_since),now) if natural and media_since else None
                    if not extra:continue
                    mid,ctx,ts,phase,body=extra
                rid=uuid.uuid4().hex
                changed=self.c.execute("INSERT OR IGNORE INTO jobs(rid,dedup,created,phase,ctx,body) VALUES(?,?,?,?,?,?)",(rid,digest(bot,owner,mid),ts,phase,self.seal(ctx),self.seal(body))).rowcount
                if changed:
                    self.c.execute("INSERT INTO job_metrics(rid,enqueued_ms,retries) VALUES(?,?,0)",(rid,now))
                if changed:capture_context(self,ts,ctx,now)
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
        self._terminal_many("phase IN ('queued','media_queued','mailed','reply_ready','file_reply_ready','mail_sending','wx_sending')",(),int(time.time()*1000) if now is None else now)

    def cancel_queued(self,rid,now=None):
        # Backend must hold exclusive stopped-worker lock. CAS additionally
        # prevents cancellation of a concurrently claimed/sent task.
        if not isinstance(rid,str) or not re.fullmatch(r"[0-9a-f]{32}",rid):return False
        return self.phase(rid,"queued","cancelled",now=now,body=None,ctx=None) or self.phase(rid,"media_queued","cancelled",now=now,body=None,ctx=None)

    def phase(self,rid,old,new,*,now=None,safe_retry=False,**fields):
        if not set(fields)<=set("ctx body thread sent_id inbound_id fragment_count fragment_next outgoing_media".split()):raise ValueError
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
            row=self.c.execute("SELECT fragment_count,fragment_next,outgoing_media FROM jobs WHERE rid=? AND phase='wx_sending'",(rid,)).fetchone()
            if row is None:raise BridgeError("unexpected_wechat_send_state")
            count,index,outgoing=row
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
                if outgoing is not None:
                    self.c.execute("UPDATE jobs SET phase='file_reply_ready',body=NULL,fragment_count=1,fragment_next=0 WHERE rid=? AND phase='wx_sending'",(rid,))
                    self.put("last_wx_response",json.dumps(safe_wx_diagnostic(diagnostic)));return
            elif phase=="wx_accepted_unconfirmed" and index+1<count:
                # The attempted part might have been delivered. No retry and
                # no later fragment: continuity can no longer be established.
                phase="wx_unknown"
            self.c.execute("UPDATE jobs SET phase=?,body=NULL,ctx=NULL,outgoing_media=NULL,fragment_count=?,fragment_next=? WHERE rid=? AND phase='wx_sending'",(phase,count,index,rid))
            self._metric(rid,"terminal_ms",int(time.time()*1000) if now is None else now)
            self.put("last_wx_response",json.dumps(safe_wx_diagnostic(diagnostic)))
    def sweep(self,now):
        with self.tx():
            if self.get("notice_context_v1") and notice_context(self,now) is None:self.c.execute("DELETE FROM meta WHERE k='notice_context_v1'")
            self._terminal_many("created<=? AND phase IN ('queued','media_queued','mailed','reply_ready','file_reply_ready')",(now-WINDOW*1000,),now)
            self.c.execute("UPDATE jobs SET phase='expired',ctx=NULL,body=NULL,outgoing_media=NULL WHERE created<=? AND phase IN ('queued','media_queued','mailed','reply_ready','file_reply_ready')",(now-WINDOW*1000,))
            self.c.execute("UPDATE jobs SET body=NULL,ctx=NULL WHERE phase IN ('mail_unknown','wx_unknown') AND created<?",(now-WINDOW*1000,))
            self.c.execute("UPDATE jobs SET outgoing_media=NULL WHERE outgoing_media IS NOT NULL AND phase NOT IN ('reply_ready','file_reply_ready','wx_sending')")
            self.c.execute("DELETE FROM jobs WHERE created<?",(now-7*WINDOW*1000,))
            self.c.execute("DELETE FROM job_metrics WHERE NOT EXISTS(SELECT 1 FROM jobs WHERE jobs.rid=job_metrics.rid)")
    def recover(self):
        with self.tx():
            self._terminal_many("phase IN ('mail_sending','wx_sending')",(),int(time.time()*1000))
            self.c.execute("UPDATE jobs SET phase='mail_unknown',body=NULL,ctx=NULL WHERE phase='mail_sending'")
            self.c.execute("UPDATE jobs SET phase='wx_unknown',body=NULL,ctx=NULL,outgoing_media=NULL WHERE phase='wx_sending'")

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
                store.phase(j["rid"],"reply_ready","expired",now=clock(),body=None,ctx=None,outgoing_media=None)
                break
            ctx=store.unseal(j["ctx"])
            body,request_id=_fragment_for(store,j)
            if not store.claim_wx(j["rid"],j["fragment_next"],j["fragment_count"],now=clock()):break
            if stop():
                store.phase(j["rid"],"wx_sending","reply_ready",now=clock());return sent
            # Recheck expiration immediately before the network boundary.
            if clock()-j["created"]>=WINDOW*1000:
                store.phase(j["rid"],"wx_sending","expired",now=clock(),body=None,ctx=None,outgoing_media=None)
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
            send_budget=None,read_budget=None,read_cursor=None,wx_budget=None,report=lambda _:None):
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
    if send_mail and not stop() and (send_budget is None or len(queued)<send_budget):process_media(store,mail,weixin,clock,stop,(max(1,send_budget-len(queued)) if send_budget is not None else None),report)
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
                    asset=None
                    if len(reply)==3:mid,body,asset=reply
                    else:mid,body=reply
                    attachment=None
                    cutoff=consent(store,"media")
                    if asset is not None:
                        if cutoff and j["created"]>cutoff:
                            try:attachment=attachment_payload(store,asset)
                            except (BridgeError,ValueError,TypeError):pass
                        if attachment is None:
                            report("media_reply_omitted")
                            body+="\n\n（附件未转发，请查看 Gmail 原邮件。）"
                    if attachment is not None:body+="\n\n（附件将另行尝试回传，未收到请查看 Gmail。）"
                    payload,count=_reply_payload(store,body)
                    store.phase(j["rid"],"mailed","reply_ready",now=clock(),body=payload,inbound_id=mid,fragment_count=count,fragment_next=0,outgoing_media=attachment)
        finally:
            close=getattr(replies,"close",None)
            if callable(close):close()
    if not store.has_phase("mailed"):
        close=getattr(mail,"close",None)
        if callable(close):close()
    if wx_budget is None or wx_used<wx_budget:
        wx_used+=_send_ready(store,weixin,clock,stop,None if wx_budget is None else wx_budget-wx_used)
    if not stop() and (wx_budget is None or wx_used<wx_budget):send_files(store,weixin,clock,stop,None if wx_budget is None else wx_budget-wx_used,report)


NOTICE_KINDS={"task":"任务完成","job":"岗位通知","interview":"面试提醒"}
NOTICE_WINDOW=30*60*1000
NOTICE_CONTEXT=23*60*60*1000
NOTICE_PERIOD=60*1000
NOTICE_TOPIC=re.compile(r"\[WXD-NOTIFY:(task|job|interview):([0-9a-f]{32})\]")
def consent(store,feature):
    """Optional scopes are explicit, versioned and tied to the existing binding."""
    if feature not in ("notices","media"):return 0
    try:
        raw=store.get(feature+"_v1")
        if not raw or store.get("enabled")!="yes" or store.get("mail_transport")!="app-password" or store.get("chat_policy")!="natural":return 0
        x=json.loads(raw)
        if x.get("identity")!=store.get("identity") or not x.get("identity"):return 0
        cutoff=x.get("since")
        return cutoff if type(cutoff) is int and cutoff>0 and cutoff>=int(store.get("enabled_since","0") or "0") else 0
    except (ValueError,TypeError,AttributeError):return 0
def set_scope(store,feature,allow,now):
    if feature not in ("notices","media") or not store.get("identity"):raise BridgeError("invalid_optional_scope")
    with store.tx():
        if allow:store.put(feature+"_v1",json.dumps(dict(identity=store.get("identity"),since=now)))
        else:store.c.execute("DELETE FROM meta WHERE k=?",(feature+"_v1",))
        if feature=="notices":store.c.execute("DELETE FROM meta WHERE k='notice_context_v1'")
        if feature=="media" and not allow:
            store.c.execute("UPDATE jobs SET phase='cancelled',body=NULL,ctx=NULL,outgoing_media=NULL WHERE phase IN ('media_queued','file_reply_ready')")
            store.c.execute("UPDATE jobs SET outgoing_media=NULL WHERE outgoing_media IS NOT NULL")
def capture_context(store,ts,ctx,now):
    # Must run in the same commit as the accepted owner message & cursor.
    since=consent(store,"notices")
    if not since or not since<ts<=now or now-ts>=NOTICE_CONTEXT:return
    prev=notice_context(store,now)
    if prev and prev[0]>=ts:return
    store.put("notice_context_v1",json.dumps(dict(when=ts,token=ctx,identity=store.get("identity"))))
def notice_context(store,now):
    since=consent(store,"notices")
    if not since:return
    try:
        x=json.loads(store.get("notice_context_v1") or "{}")
        t,c=x["when"],x["token"]
        if x["identity"]!=store.get("identity") or not isinstance(c,str) or not 0<len(c)<=16384:return
        if type(t) is int and since<t<=now and now-t<NOTICE_CONTEXT:return t,c,since
    except (ValueError,TypeError,AttributeError,KeyError):pass
def notices(store,mail,weixin,clock,stop):
    """One explicit low-rate push, no Gmail write, no extension of context window."""
    ctx=notice_context(store,clock())
    getter=getattr(mail,"notices",None)
    if not ctx or not callable(getter) or stop():return
    now=clock()
    # A terminal or uncertain notice is still a send attempt. Never retry it.
    if store.c.execute("SELECT 1 FROM jobs WHERE thread='notice-v1' AND created>? LIMIT 1",(now-NOTICE_PERIOD,)).fetchone():return
    if store.c.execute("SELECT COUNT(*) FROM jobs WHERE thread='notice-v1' AND created>?",(now-WINDOW*1000,)).fetchone()[0]>=12:return
    def seen(ident):return store.c.execute("SELECT 1 FROM jobs WHERE dedup=?",(digest("notice-v1",ident),)).fetchone() is not None
    for kind,ident,body,received in getter(max(ctx[2],now-NOTICE_WINDOW),now,stop=stop,seen=seen):
        if stop():return
        current=notice_context(store,clock())
        if not current:return
        if kind not in NOTICE_KINDS or type(received) is not int or not max(current[2],clock()-NOTICE_WINDOW)<received<=clock():continue
        if not isinstance(ident,str) or not re.fullmatch("[0-9a-f]{32}",ident) or not isinstance(body,str):continue
        body=body.strip()
        text="【"+NOTICE_KINDS[kind]+"】\n"+body
        if not body or len(text.encode("utf8"))>MAX_WX_BYTES:continue
        dedup=digest("notice-v1",ident)
        rid=dedup[:32]
        with store.tx():
            inserted=store.c.execute("INSERT OR IGNORE INTO jobs(rid,dedup,created,phase,thread,fragment_count,fragment_next) VALUES(?,?,?,'wx_sending','notice-v1',1,0)",(rid,dedup,clock())).rowcount
            if inserted:store.c.execute("INSERT INTO job_metrics(rid,enqueued_ms,wx_claim_ms,retries) VALUES(?,?,?,0)",(rid,clock(),clock()))
        if not inserted:continue
        if stop() or not notice_context(store,clock()):
            store.phase(rid,"wx_sending","expired",now=clock());return
        try:
            ack=weixin.send(current[1],text,rid)
            if ack not in ("done","wx_accepted_unconfirmed"):raise BridgeError("invalid_wechat_send_receipt")
        except Exception:
            store.finish_wx(rid,"wx_unknown",getattr(weixin,"last_send_diagnostic",None),now=clock())
            raise
        store.finish_wx(rid,ack,getattr(weixin,"last_send_diagnostic",None),now=clock());return

def media_candidate(m,owner,bot,since,now):
    # Only one new direct attachment (optional single caption) or service
    # transcript. Reuse original strict envelope validation, not a second
    # identity/forwarding policy.
    if not isinstance(m,dict) or m.get("message_state")!=2:return
    items=m.get("item_list")
    if not isinstance(items,list) or not 1<=len(items)<=2 or any(not isinstance(i,dict) for i in items):return
    flags=("ref_msg","forward_msg","forwarded","forward_info","forward_message","is_forwarded")
    if any(i.get("ref_msg") is not None or any(i.get(k) for k in flags[1:]) for i in items):return
    captions=[i for i in items if type(i.get("type")) is int and i["type"]==1]
    other=[i for i in items if type(i.get("type")) is int and i["type"] in (2,3,4)]
    if len(captions)>1 or len(other)!=1 or len(captions)+1!=len(items):return
    caption=""
    if captions:
        t=captions[0].get("text_item")
        if not isinstance(t,dict) or not isinstance(t.get("text"),str):return
        caption=t["text"]
        try:
            if len(caption.encode("utf8"))>4000:return
        except UnicodeError:return
    typ=other[0]["type"];item=other[0].get({2:"image_item",3:"voice_item",4:"file_item"}[typ])
    if not isinstance(item,dict):return
    checked=accepted(dict(m,item_list=[{"type":1,"text_item":{"text":caption or "attachment"}}]),owner,bot,since,now,natural=True)
    if not checked:return
    mid,_,ctx,ts=checked
    if typ==3:
        transcript=item.get("text")
        if not isinstance(transcript,str) or not transcript.strip():return
        body="【微信语音转写，未经校对】\n"+transcript.strip()+("\n"+caption if caption else "")
        try:
            if len(body.encode("utf8"))>MAX_TEXT_BYTES:return
        except UnicodeError:return
        return mid,ctx,ts,"queued",body
    from weixin import media_reference
    try:media=media_reference(typ,item)
    except BridgeError:return
    return mid,ctx,ts,"media_queued",json.dumps(dict(caption=caption.strip(),reference=media),ensure_ascii=False)
def process_media(store,mail,weixin,clock,stop,budget,report):
    # Existing v0.9.1 bootstrap treats media_queued as unfinished. If older
    # code is selected unexpectedly, it cannot send the encrypted descriptor
    # as a normal prompt, because it never queries this new queue phase.
    getter=getattr(weixin,"download_media",None)
    sender=getattr(mail,"send_attachment",None)
    for j in store.rows("media_queued",limit=1):
        if stop():return
        cutoff=consent(store,"media")
        if not cutoff or j["created"]<=cutoff or not callable(getter) or not callable(sender):
            store.phase(j["rid"],"media_queued","cancelled",now=clock(),body=None,ctx=None)
            report("media_input_rejected");continue
        if clock()-j["created"]>=WINDOW*1000:
            store.phase(j["rid"],"media_queued","expired",now=clock(),body=None,ctx=None);continue
        try:
            request=json.loads(store.unseal(j["body"]))
            asset=getter(request["reference"])
            caption=request["caption"]
        except (BridgeError,ValueError,TypeError,KeyError):
            store.phase(j["rid"],"media_queued","cancelled",now=clock(),body=None,ctx=None)
            report("media_input_rejected");continue
        if stop():return
        if clock()-j["created"]>=WINDOW*1000 or not consent(store,"media"):
            store.phase(j["rid"],"media_queued","expired",now=clock(),body=None,ctx=None);continue
        if not store.phase(j["rid"],"media_queued","mail_sending",now=clock()):continue
        # A pause can arrive during the durable claim. No SMTP adapter has
        # been entered yet: restore the original encrypted descriptor only
        # at this provably unsent boundary (never after an ambiguous write).
        if stop():
            if not store.phase(j["rid"],"mail_sending","media_queued",now=clock()):
                raise BridgeError("unexpected_mail_send_state")
            return
        if clock()-j["created"]>=WINDOW*1000:
            store.phase(j["rid"],"mail_sending","expired",now=clock(),body=None,ctx=None);continue
        try:
            thread,msgid=sender(j["rid"],caption,asset)
            if not thread or not msgid:raise BridgeError("missing_mail_receipt")
        except PreSendNetworkError:
            store.phase(j["rid"],"mail_sending","cancelled",now=clock(),body=None,ctx=None)
            report("media_mail_unsent")
            raise
        except Exception:
            store.phase(j["rid"],"mail_sending","mail_unknown",now=clock(),body=None,ctx=None)
            report("media_mail_unknown");raise
        store.phase(j["rid"],"mail_sending","mailed",now=clock(),body=None,thread=thread,sent_id=msgid)

def send_files(store,weixin,clock,stop,budget,report):
    sender=getattr(weixin,"send_file",None);sent=0
    for j in store.rows("file_reply_ready",limit=1):
        if stop():return sent
        cutoff=consent(store,"media")
        if not cutoff or cutoff>=j["created"] or clock()-j["created"]>=WINDOW*1000 or not callable(sender):
            store.phase(j["rid"],"file_reply_ready","expired",now=clock(),ctx=None,body=None,outgoing_media=None)
            report("media_file_skipped");continue
        try:
            import base64
            from weixin import media_bytes
            fmt,encoded=json.loads(store.unseal(j["outgoing_media"]))
            if len(encoded)>180000:raise BridgeError("media_size")
            asset=media_bytes(base64.b64decode(encoded,validate=True),fmt)
            if len(asset[3])>128*1024:raise BridgeError("media_size")
            ctx=store.unseal(j["ctx"])
        except (BridgeError,ValueError,TypeError,KeyError,IndexError):
            store.phase(j["rid"],"file_reply_ready","cancelled",now=clock(),ctx=None,body=None,outgoing_media=None)
            report("media_file_skipped");continue
        # Payload removed before dispatch: even after a crash there's no replay.
        if not store.phase(j["rid"],"file_reply_ready","wx_sending",now=clock(),outgoing_media=None,fragment_count=1,fragment_next=0):continue
        # Before entering the upload adapter, we can still prove nothing was
        # attempted. Do not mistake a user pause during the DB claim for an
        # unknown remote delivery. Keep the encrypted payload for manual resume.
        if stop():
            if not store.phase(j["rid"],"wx_sending","file_reply_ready",now=clock(),outgoing_media=j["outgoing_media"]):
                raise BridgeError("unexpected_wechat_send_state")
            return sent
        if clock()-j["created"]>=WINDOW*1000:
            store.phase(j["rid"],"wx_sending","expired",now=clock(),ctx=None,body=None,outgoing_media=None)
            report("media_file_skipped");continue
        try:
            sent+=1
            receipt=sender(ctx,asset,digest("wx-file-v1",j["rid"])[:32],
                           stop=lambda:stop() or clock()-j["created"]>=WINDOW*1000)
            if receipt not in ("done","wx_accepted_unconfirmed"):raise BridgeError("invalid_wechat_send_receipt")
        except Exception:
            store.finish_wx(j["rid"],"wx_unknown",getattr(weixin,"last_send_diagnostic",None),now=clock())
            report("media_file_unknown");raise
        store.finish_wx(j["rid"],receipt,getattr(weixin,"last_send_diagnostic",None),now=clock())
        report("media_file_confirmed" if receipt=="done" else "media_file_unconfirmed")
    return sent
def attachment_payload(store,asset):
    import base64
    from weixin import media_bytes
    typ,subtype,name,raw=asset
    if media_bytes(raw,subtype)!=asset or len(raw)>128*1024:raise BridgeError("media_size")
    return store.seal(json.dumps([subtype,base64.b64encode(raw).decode("ascii")]))
