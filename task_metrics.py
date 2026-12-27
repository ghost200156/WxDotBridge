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
        # Use only local metrics, not message bodies or provider IDs. Old records
        # without timing are unknown; an active pre-match phase is definitive.
        if source=="notice-v1":
            row.update(source="notice-v1",input_kind="notice",reply_matched=None)
        else:
            match=True if _time(matched) is not None else (
                False if phase in ("queued","media_queued","mail_sending","mail_unknown","mailed") else None)
            row.update(reply_matched=match,input_kind="unknown")

        if type(fragment_count) is int and 1<=fragment_count<=8 and type(fragment_next) is int and 0<=fragment_next<=fragment_count:
            row.update(fragment_count=fragment_count,fragment_next=fragment_next)
        result.append(row)
    return result

def stage_stats(rows):
    """Nearest rank by stage, confirmed requests only, newest 100 input rows."""
    import math
    result={}
    confirmed=[r for r in rows[:100] if isinstance(r,dict) and r.get("phase")=="done" and r.get("source")!="notice-v1"]
    for field in ("mail_ms","reply_ms","return_ms","total_ms"):
        nums=sorted(r[field] for r in confirmed if type(r.get(field)) is int and 0<=r[field]<2**53)
        n=len(nums)
        result[field]={"n":n,"p50":nums[math.ceil(n*.5)-1] if n else None,
                       "p95":nums[math.ceil(n*.95)-1] if n>=20 else None}
    return result

def duration_stats(rows):
    return stage_stats(rows)["total_ms"]

class ProcessSampler:
    """CPU in one-core equivalents; idle = no queued/in-flight jobs at both observations.
    Keep only aggregates. Ignore long observation gaps, including sleep or a hidden window.
    """
    def __init__(self):
        self.previous=None
        self.cpu=None
        self.idle_cpu=self.idle_wall=0.
        self.idle_n=0

    def observe(self,wall,cpu,idle):
        if self.previous is not None:
            w,c,i=self.previous
            if 0<=wall-w<1.:return
            self.cpu=None
            if 1.<=wall-w<=60. and cpu>=c:
                self.cpu=100.*(cpu-c)/(wall-w)
                if idle and i:
                    self.idle_cpu+=cpu-c;self.idle_wall+=wall-w;self.idle_n+=1
        self.previous=(wall,cpu,idle)

def process_working_set():
    """Current process only, Windows working set in bytes. Unsupported is unknown."""
    try:
        import win32api, win32process
        value=win32process.GetProcessMemoryInfo(win32api.GetCurrentProcess())["WorkingSetSize"]
        return value if type(value) is int and value>0 else None
    except (ImportError,AttributeError,OSError,KeyError):return None

def performance_summary(stats, sampler, rss, runtime):
    def dur(v):
        return "—" if v is None else (f"{v} ms" if v<1000 else f"{v/1000:.1f} 秒")
    def pct(v):return "—" if v is None else f"{v:.1f}%"
    lines=[]
    for key,label in (("mail_ms","入队 → 发信"),("reply_ms","发信 → 收到回复"),("return_ms","收到回复 → 微信确认"),("total_ms","端到端")):
        d=stats[key]
        lines.append(f"{label}：n={d['n']}  ·  P50 {dur(d['p50'])}  ·  P95 {dur(d['p95'])}")
    lines.append("最近 100 条记录中的已确认请求；少于 20 个有效样本不报 P95。")
    idle=(100*sampler.idle_cpu/sampler.idle_wall if sampler.idle_wall else None)
    memory="—" if rss is None else f"{rss/(1024**2):.1f} MiB"
    lines.append(f"本进程：CPU {pct(sampler.cpu)}（按单核计） · 工作集 {memory}")
    lines.append(f"无待处理任务时 CPU {pct(idle)}（{sampler.idle_n} 个观测区间，累计 {sampler.idle_wall:.0f} 秒）")
    def count(k):return str(runtime[k]) if type(runtime.get(k)) is int and 0<=runtime[k]<=10**9 else "—"
    lines.append(f"本次监听：连接重建 {count('reconnects')} · 代理变化 {count('route_changes')} · 长间隔恢复 {count('wake_recoveries')}")
    return "\n".join(lines)
