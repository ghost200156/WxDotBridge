"""Desktop bridge controller. All mutations use the same lock as the CLI."""
from pathlib import Path
import json, sqlite3, contextlib, re
from bridge import config, dpapi, exclusive, millis, binding, fingerprint
from core import Store, BridgeError, process, safe_wx_diagnostic, set_scope

BASE=Path(__file__).resolve().parent/"private-state"
PHASES={"media_queued","file_reply_ready","queued","mailed","reply_ready","done","expired","mail_unknown","wx_unknown","mail_sending","wx_sending","disabled","wx_accepted_unconfirmed","cancelled"}

def busy(base):
    import msvcrt
    p=base/"instance.lock"
    try:
        with p.open("r+b") as f:
            try: msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
            except OSError: return True
            msvcrt.locking(f.fileno(),msvcrt.LK_UNLCK,1)
        return False
    except FileNotFoundError: return False
    except OSError: return True

def snapshot(base=BASE):
    base=Path(base)
    out=dict(gmail=False,wechat=False,enabled=False,busy_external=busy(base),mode="",counts={},error="",owner="",dot="")
    try:
        from gmail_net import route_observation
        out["gmail_route"],out["_route_marker"]=route_observation()
        cfg=config(base);out.update(owner=cfg["owner_email"],dot=cfg["dot_email"])
        if not (base/"state.db").exists():return out
        # No token/password blobs selected. Only flags, mode and aggregate counts.
        with contextlib.closing(sqlite3.connect((base/"state.db").resolve().as_uri()+"?mode=ro",uri=True,timeout=.15)) as c:
            decode=dpapi()[1]
            flags=dict(c.execute("SELECT k,v FROM meta WHERE k IN ('enabled','mail_transport','last_wx_response','chat_policy','wx_pause_until','notices_v1','media_v1','identity','enabled_since')"))
            if "wx_pause_until" in flags:
                out["cooldown"]=max(0,(int(decode(flags["wx_pause_until"]) or "0")-millis()+999)//1000)
            out["enabled"]=decode(flags["enabled"])=="yes" if "enabled" in flags else False
            out["mode"]=decode(flags["mail_transport"]) if "mail_transport" in flags else ""
            policy=decode(flags["chat_policy"]) if "chat_policy" in flags else "prefix"
            if policy not in ("prefix","natural"):raise BridgeError("natural_chat_state_invalid")
            out["chat_policy"]=policy
            for feature in ("media","notices"):
                try:
                    item=json.loads(decode(flags[feature+"_v1"]))
                    out[feature]=out["enabled"] and item.get("identity")==decode(flags["identity"]) and type(item.get("since")) is int and item["since"]>0 and item["since"]>=int(decode(flags["enabled_since"]) or "0") and out["mode"]=="app-password" and policy=="natural"
                except (ValueError,KeyError,TypeError,AttributeError):out[feature]=False

            if "last_wx_response" in flags:
                try: out["last_wx_response"]=safe_wx_diagnostic(json.loads(decode(flags["last_wx_response"])))
                except Exception: out["last_wx_response"]=None

            keys={k for (k,) in c.execute("SELECT k FROM meta WHERE k IN ('gmail_app_password','gmail_credentials','wx_binding')")}
            out["gmail"]=(out["mode"]=="app-password" and "gmail_app_password" in keys) or (out["mode"] in ("oauth","") and "gmail_credentials" in keys)
            out["wechat"]="wx_binding" in keys
            out["counts"]={k:v for k,v in c.execute("SELECT phase,COUNT(*) FROM jobs GROUP BY phase") if k in PHASES}
    except Exception:out["error"]="state_unavailable"
    return out

def recent_tasks(base=BASE,category="all",limit=100):
    from task_metrics import read_recent
    db=Path(base)/"state.db"
    if not db.exists():return []
    with contextlib.closing(sqlite3.connect(db.resolve().as_uri()+"?mode=ro",uri=True,timeout=.15)) as c:
        c.row_factory=sqlite3.Row
        return read_recent(c,category=category,limit=limit)

def safe_error(e):
    # Never include raw remote exception text or credentials.
    if isinstance(e,BridgeError) and e.args and isinstance(e.args[0],str) and re.fullmatch(r"[a-z][a-z0-9_]{1,79}",e.args[0]):return e.args[0]
    return "operation_failed"

def check_cancel(cancel):
    if cancel.is_set():raise BridgeError("cancelled")

def persist_pause(s):
    with s.tx():
        s.put("wx_pause_until",str(max(int(s.get("wx_pause_until","0") or "0"),millis()+3_600_000)))

def disable(s,forget=""):
    with s.tx():
        s.put("enabled","no");s.put("enabled_since","");s.put("cursor","")
        s.c.execute("DELETE FROM meta WHERE k IN ('media_v1','notices_v1','notice_context_v1')")
        s.record_disabled()
        # Preserve uncertain delivery and dedup records; never resend.
        s.c.execute("UPDATE jobs SET phase='mail_unknown',body=NULL,ctx=NULL WHERE phase='mail_sending'")
        s.c.execute("UPDATE jobs SET phase='wx_unknown',body=NULL,ctx=NULL,outgoing_media=NULL WHERE phase='wx_sending'")
        s.c.execute("UPDATE jobs SET phase='disabled',body=NULL,ctx=NULL,outgoing_media=NULL WHERE phase IN ('queued','media_queued','mailed','reply_ready','file_reply_ready')")
        if forget=="gmail":
            s.c.execute("DELETE FROM meta WHERE k IN ('gmail_app_password','gmail_credentials','mail_transport')")
        elif forget=="wechat":
            s.c.execute("DELETE FROM meta WHERE k='wx_binding'")

def mailbox(cfg,s):
    mode=s.get("mail_transport") or "oauth"
    if mode=="app-password":
        from appmail import AppMail
        return AppMail(cfg,s)
    if mode=="oauth":
        from mail import Mail
        return Mail(cfg,s)
    raise BridgeError("unknown_mail_transport")

def action(name,*,emit,ask,cancel,password=None,base=BASE,enable_natural_chat=False,rid=None,
           retry_requests=None,continuous_recovery=False,drain=None,drained=None):
    if enable_natural_chat and name!="run":raise BridgeError("invalid_natural_chat_action")
    base=Path(base)
    check_cancel(cancel)
    if name=="diagnose":
        from local_diagnostics import network_check
        result=network_check(cancel=cancel)
        if not cancel.is_set():emit("diagnostic",result)
        return
    with exclusive(base):
        s=Store(base/"state.db",*dpapi())
        try:
            if name=="cancel_job":
                if not isinstance(rid,str) or not re.fullmatch(r"[0-9a-f]{32}",rid):
                    raise BridgeError("invalid_job_id")
                if not s.cancel_queued(rid):
                    raise BridgeError("job_not_cancellable")
                emit("success","排队任务已取消；不会再发送。")
                return
            if name in ("disable","forget_gmail","forget_wechat"):
                disable(s,{"forget_gmail":"gmail","forget_wechat":"wechat"}.get(name,""));emit("success","已停用；历史任务不会补发");return
            cfg=config(base)
            if name in ("gmail","oauth","pair") and s.get("enabled")=="yes":
                raise BridgeError("disable_before_reauth")
            if name=="gmail":
                from appmail import AppMail,_normalize_password,_addresses
                owner,dot=_addresses(cfg);secret=_normalize_password(password)
                emit("progress","正在验证 Gmail 连接…")
                AppMail(cfg,s,password=secret)
                check_cancel(cancel)
                with s.tx():
                    s.put("gmail_app_password",json.dumps(dict(owner=owner,dot=dot,password=secret)))
                    s.put("mail_transport","app-password")
                    s.c.execute("DELETE FROM meta WHERE k='gmail_credentials'")
                emit("success","Gmail 已授权；未发送邮件");return
            if name=="oauth":
                from mail import login
                emit("progress","请在浏览器中授权本人 Gmail")
                login(cfg,s)
                with s.tx():
                    s.put("mail_transport","oauth")
                    s.c.execute("DELETE FROM meta WHERE k='gmail_app_password'")
                emit("success","OAuth 已授权；未发送邮件");return
            if name in ("pair","run") and millis()<int(s.get("wx_pause_until","0") or "0"):
                raise BridgeError("wechat_session_paused_1h")
            if name=="pair":
                from weixin import pair,SessionPaused
                try:b=pair(interact=ask,cancel=cancel)
                except SessionPaused:
                    persist_pause(s)
                    raise
                finally:
                    with contextlib.suppress(Exception):ask("clear_qr",{})
                check_cancel(cancel)
                old=s.get("wx_binding")
                if old and any(json.loads(old)[k]!=b[k] for k in ("owner","bot")):raise BridgeError("different_binding_refused")
                identity=s.get("identity")
                if identity and identity!=fingerprint(cfg,b):raise BridgeError("identity_changed")
                with s.tx():s.put("wx_binding",json.dumps(b))
                emit("success","微信已绑定；尚未启动桥接");return
            b=binding(s)
            ident=fingerprint(cfg,b)
            if s.get("identity") and s.get("identity")!=ident:raise BridgeError("identity_changed")
            if name=="enable":
                if s.get("enabled")=="yes":return
                if ask("confirm",dict(text="启用后，你在本人绑定机器人私聊中发送的所有新纯文本（无需前缀）会经 Gmail 转给固定 Dot；不会补发旧消息。请输入下方完整 Dot 邮箱以确认。",expected=cfg["dot_email"]))!=cfg["dot_email"]:
                    raise BridgeError("not_confirmed")
                check_cancel(cancel)
                mailbox(cfg,s)
                check_cancel(cancel)
                s.activate_natural(ident,millis(),enable=True)
                emit("success","已同意桥接；尚未启动监听");return
            if name=="natural_mode":
                if s.get("enabled")!="yes":raise BridgeError("forwarding_disabled")
                if ask("confirm",dict(text="切换后，你发给本人绑定机器人的所有新私聊纯文本会转给固定 Dot，无需前缀；旧消息不补发，已排队任务保留。请输入完整 Dot 邮箱确认。",expected=cfg["dot_email"]))!=cfg["dot_email"]:
                    raise BridgeError("not_confirmed")
                check_cancel(cancel)
                s.activate_natural(ident,millis())
                emit("success","已启用自然私聊模式，尚未启动监听");return
            if name in ("media_on","media_off","notices_on","notices_off"):
                feature,setting=name.split("_")
                if setting=="off":set_scope(s,feature,False,millis());return
                if s.get("enabled")!="yes" or s.get("chat_policy")!="natural" or s.get("mail_transport")!="app-password" or s.get("identity")!=ident:
                    raise BridgeError("optional_scope_requires_app_password_natural_chat")
                words=("允许此机器人把本人新私聊中单张 PNG/JPEG、PDF 或官方语音转写发送到固定 Dot 邮箱。每件附件上限 2 MiB；匹配的 Dot 回复中的单个 PNG/JPEG/PDF 附件尝试回传，上限 128 KiB；未验证 Dot 实际读图或微信文件送达能力。不转发此前、其他人或群聊的文件。"
                    if feature=="media" else "试验性主动通知：允许已配置的 Dot 邮箱发出严格主题的任务、岗位或面试通知，使用最近本人新私聊的有效上下文回传。依赖 Gmail 的认证结果；未验真机主动推送。")
                if ask("confirm",dict(text=words+" 请输入完整 Dot 邮箱以确认。",expected=cfg["dot_email"]))!=cfg["dot_email"]:raise BridgeError("not_confirmed")
                check_cancel(cancel);set_scope(s,feature,True,millis());return
            if name!="run":raise BridgeError("unknown_action")
            if s.get("enabled")!="yes" or not s.get("enabled_since") or s.get("identity")!=ident:raise BridgeError("forwarding_disabled")
            from weixin import WX,SessionPaused
            check_cancel(cancel)
            from relay_runtime import run_relay
            check_cancel(cancel)
            if enable_natural_chat:s.activate_natural(ident,millis())
            emit("running","监听已启动；仅处理本人已授权的机器人私聊新文字")
            try:
                # System-proxy observation is local and applies only to the
                # SMTP/IMAP adapter, which can close a stale read-only session.
                from gmail_net import route_observation
                route_probe=route_observation if continuous_recovery and s.get("mail_transport")=="app-password" else None
                run_relay(s,lambda:mailbox(cfg,s),lambda:WX(b),b,cancel,emit,on_pause=lambda:persist_pause(s),
                          retry_requests=retry_requests,continuous_recovery=continuous_recovery,route_probe=route_probe,drain=drain,drained=drained)
            except SessionPaused:
                persist_pause(s)
                raise
            emit("stopped","监听已安全暂停")
        finally:s.c.close()
