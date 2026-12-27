"""Read-only local task summaries. Never select text, context or remote identifiers."""
import re
import sqlite3

GROUPS={
    "pending":("queued","media_queued","file_reply_ready","mail_sending","mailed","reply_ready","wx_sending"),
    "submitted":("done","wx_accepted_unconfirmed"),
    "attention":("mail_unknown","wx_unknown"),
    "closed":("expired","disabled","cancelled"),
    "confirmed":("done",),
    "review":("mail_unknown","wx_unknown","wx_accepted_unconfirmed"),
}
PHASES=tuple(dict.fromkeys(p for phases in GROUPS.values() for p in phases))
def _time(x):
    return x if type(x) is int and 0<x<2**63 else None
def _delta(a,b):
    a,b=_time(a),_time(b)
    return b-a if a is not None and b is not None and b>=a else None
def read_recent(conn,category="all",limit=100):
    """Return only bounded stage summaries. Does not change row_factory or schema."""
    if category!="all" and category not in GROUPS:raise ValueError("invalid_task_category")
    if type(limit) is not int or limit<1:raise ValueError("invalid_task_limit")
    limit=min(limit,100)
    phases=PHASES if category=="all" else GROUPS[category]
    exists=conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='job_metrics'").fetchone()
    names=("enqueued_ms","smtp_claim_ms","smtp_receipt_ms","reply_matched_ms","wx_claim_ms","terminal_ms","retries")
    fields=",".join("m."+n for n in names) if exists else ",".join("NULL" for _ in names)
    join=" LEFT JOIN job_metrics AS m ON m.rid=j.rid" if exists else ""
    columns={r[1] for r in conn.execute("PRAGMA table_info(jobs)")}
    parts="j.fragment_count,j.fragment_next" if {"fragment_count","fragment_next"}<=columns else "NULL,NULL"
    source_sql="CASE WHEN j.thread='notice-v1' THEN 'notice-v1' ELSE NULL END" if "thread" in columns else "NULL"
    cursor=conn.execute("SELECT j.rid,j.created,j.phase,"+source_sql+","+fields+","+parts+" FROM jobs AS j"+join+
                        " WHERE j.phase IN ("+",".join("?" for _ in phases)+") ORDER BY j.created DESC,j.rid DESC LIMIT ?",
                        (*phases,limit))
    result=[]
    for rid,created,phase,source,enqueued,claim,sent,matched,wx_claim,terminal,retries,fragment_count,fragment_next in cursor:
        if not isinstance(rid,str) or re.fullmatch(r"[a-f0-9]{32}",rid) is None or phase not in PHASES or _time(created) is None:continue
        row=dict(rid=rid,created_ms=created,phase=phase,
                           mail_ms=_delta(enqueued,sent),reply_ms=_delta(sent,matched),
                           return_ms=_delta(matched,terminal) if _time(wx_claim) is not None and phase in ("done","wx_accepted_unconfirmed","wx_unknown") else None,
                           total_ms=_delta(enqueued,terminal),
                           retries=retries if type(retries) is int and retries>=0 else None)
        if source=="notice-v1":row["source"]="notice-v1"
        if type(fragment_count) is int and 1<=fragment_count<=8 and type(fragment_next) is int and 0<=fragment_next<=fragment_count:
            row.update(fragment_count=fragment_count,fragment_next=fragment_next)
        result.append(row)
    return result

def duration_stats(rows):
    """Nearest-rank percentiles of OBSERVED, confirmed jobs in the most recent 100 rows."""
    import math
    values=sorted(r["total_ms"] for r in rows[:100] if isinstance(r,dict) and r.get("phase")=="done" and r.get("source")!="notice-v1"
        and type(r.get("total_ms")) is int and 0<=r["total_ms"]<2**53)
    n=len(values)
    return {"n":n,"p50":values[math.ceil(n*.5)-1] if n else None,
        "p95":values[math.ceil(n*.95)-1] if n>=20 else None}
