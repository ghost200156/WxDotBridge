"""Presentation-only status model and privacy-safe event vocabulary."""
import re
from core import BridgeError
ACTIONS={"media_on":"启用附件实验","media_off":"关闭附件实验","notices_on":"启用通知实验","notices_off":"关闭通知实验","natural_mode":"切换自然私聊","gmail":"Gmail 应用密码授权","oauth":"Gmail OAuth 授权","pair":"微信扫码绑定","enable":"启用转发","run":"监听","disable":"停用转发","forget_gmail":"清除本机 Gmail 授权","forget_wechat":"清除本机微信绑定"}
PHASES={"file_reply_ready":"附件待回传","media_queued":"附件待处理","queued":"待发","mail_sending":"发信中","mailed":"待回信","reply_ready":"待回传","wx_sending":"回传中","done":"服务确认","wx_accepted_unconfirmed":"已提交·待确认","mail_unknown":"发信未知","wx_unknown":"回传未知","expired":"过期","disabled":"停用"}
ERRORS={
"gmail_smtp_pre_send_network_interrupted":"Gmail 连接在提交前中断，邮件任务仍待发送；恢复后继续处理。",
"gmail_imap_read_network_interrupted":"Gmail 读取回信中断，等待网络恢复；不会再次发送原请求。",
"wechat_tls_verification_failed":"微信 TLS 证书验证失败，已安全停止；不要关闭证书验证。",
"wechat_connection_failed":"微信连接未成功，未确认发出；请查看网络状态和重连提示。",

"natural_chat_state_invalid":"自然私聊授权状态异常，未扩大转发范围。请检查本机状态。",
"wechat_invalid_send_envelope":"微信回传响应结构异常，送达不确定，已停止且不会重发。",
"invalid_wechat_send_receipt":"未验证到合法微信发送回执，已安全停止且不会重发。",

"wechat_invalid_poll_envelope":"微信返回无法验证的消息同步结构，未保存新游标并安全停止。",
"gmail_local_proxy_required":"系统代理不是本机无认证 SOCKS5 / HTTP 代理，已安全拒绝。请检查代理设置。",
"gmail_system_proxy_unavailable":"无法读取系统代理设置，请检查代理软件。",
"gmail_proxy_connection_failed":"连接系统代理失败，请保持本机代理软件运行，然后重试。",
"gmail_proxy_rejected":"本机代理拒绝 Gmail 官方连接。请检查代理规则及网络。",
"gmail_tls_verification_failed":"Gmail TLS 证书验证失败，已停止；不要关闭证书验证。",

"already_running_stop_with_ctrl_c":"另一个窗口正在使用中转，请先在原窗口正常停止。",
"gmail_app_password_rejected":"Google 拒绝应用密码，请核对账户并重新生成应用密码。",
"invalid_app_password_format":"需要 16 字符应用专用密码（允许分组空格）。",
"app_password_authorization_required":"请先授权 Gmail。",
"gmail_imap_auth_or_protocol_failed":"Gmail IMAP 登录或协议检查未通过，请核对授权与网络。",
"gmail_smtp_connection_or_outcome_unknown":"邮件连接失败或送达结果未知，不自动重发。",
"gmail_imap_connection_failed":"无法连接 Gmail，检查网络后再启动。",
"gmail_identity_mismatch":"Gmail 身份不匹配，已拒绝。",
"gmail_authorization_or_permission_required":"Google 授权已失效，先停用再重新授权。",
"gmail_reauthorization_required":"Google OAuth 已失效，请重新授权。",
"identity_changed":"身份与历史绑定不一致，已拒绝切换。",
"different_binding_refused":"扫码身份与已绑定身份不一致，未覆盖。",
"wechat_not_paired":"请先绑定本人微信。",
"wechat_pair_cancelled":"扫码已取消。",
"wechat_invalid_pin_cancelled":"PIN 无效或已取消。",
"wechat_qr_expired_blocked_or_already_bound":"二维码失效、受限或已绑定其他宿主，未自动绕过。",
"wechat_session_paused_1h":"微信要求冷却一小时，已安全停止。",
"wechat_network_failed":"微信网络连接中断，已停止。",
"wechat_server_rejected_or_uncertain":"微信请求失败或结果未知，不自动重发。",
"not_confirmed":"尚未确认同意，未启用转发。",
"forwarding_disabled":"请先启用转发。",
"disable_before_reauth":"先停用转发，再重新授权。",
"disable_before_repair":"先停用转发，再重新绑定。",
"cancelled":"操作已取消。",
"operation_cancelled":"操作已取消。",
"gmail_authorization_failed":"Google OAuth 未完成或被拒绝。",
"state_unavailable":"本机状态暂不可用，请检查连接和其他窗口。"
}
def safe_code(exc):
    if isinstance(exc,BridgeError) and exc.args and isinstance(exc.args[0],str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,80}",exc.args[0]):
        return exc.args[0]
    return "operation_failed"
def error_text(code):return ERRORS.get(code,"操作未完成。已保护状态；请检查网络与授权后重试。")
def mask(addr):
    if not isinstance(addr,str) or "@" not in addr:return "未配置"
    a,b=addr.split("@",1);return a[:2]+"•••@"+b
def model(s,active=None,stopping=False,running=False):
    c=s.get("counts") or {}
    if not isinstance(c,dict):c={}
    def n(*keys):return sum(x for k in keys if type(x:=c.get(k,0)) is int and x>=0)
    ready=bool(s.get("gmail") and s.get("wechat"))
    bad=bool(s.get("error"))
    busy=bool(active or s.get("busy_external") or bad)
    if stopping:label,hint="正在安全停止","等待当前网络请求结束，不强制退出。"
    elif active=="run":label,hint=("监听中","只处理本人已授权的机器人私聊新文字；网络异常会安全停止。") if running else ("正在连接","正在核对网络与本人授权。")
    elif active:label,hint="正在处理","请按本机提示操作，密码不写入日志。"
    elif bad:label,hint="状态暂不可用","请检查本机配置或其他窗口。"
    elif s.get("busy_external"):label,hint="其他窗口正在使用","请先在原窗口停止；不会强制结束其他进程。"
    elif not ready:label,hint="等待连接","先授权 Gmail，再扫码绑定本人微信。"
    elif s.get("enabled"):label,hint="已启用 · 未启动","点击开始监听；不会自动运行。"
    else:label,hint="已连接 · 未启用","先核对完整 Dot 邮箱并确认转发。"
    primary=("等待停止" if stopping else ("暂停监听" if active=="run" else "取消当前操作")) if active else ("连接设置" if not ready else ("开始监听" if s.get("enabled") else "启用转发"))
    return dict(state=label,hint=hint,primary=primary,ready=ready,busy=busy,
         mail=n("queued","mail_sending"),reply=n("mailed","reply_ready","wx_sending"),
         done=n("done"),attention=n("mail_unknown","wx_unknown","wx_accepted_unconfirmed"),
         can_primary=not busy or (bool(active) and not stopping),
         can_disable=bool(s.get("enabled")) and not busy,can_connect=not busy and not bool(s.get("enabled")))
def wx_summary(value):
    if not isinstance(value,dict):return "最近回传：暂无新的服务状态"
    labels={"service_ack":"服务端确认接收（不代表手机实收）","unconfirmed":"已提交、缺少明确业务回执，继续监听",
            "no_response":"网络响应不明，已安全停止","paused":"微信要求暂停","rejected_or_malformed":"拒绝或响应无效，已安全停止",
            "not_attempted":"未完成提交","unknown":"结果未知"}
    label=labels.get(value.get("outcome"),"结果未知")
    def part(key):
        v=value.get(key)
        if type(v) is int:return str(v)
        return {"missing":"缺失","invalid":"异常","present":"有"}.get(v,"未知") if isinstance(v,str) else "未知"
    return "最近回传："+label+"    ·    ret "+part("ret")+"  errcode "+part("errcode")+"  消息编号字段 "+part("message_id")

def demo_snapshot():
    return {"gmail":False,"wechat":False,"enabled":False,"busy_external":False,"owner":"demo@gmail.com","dot":"demo@sample.dotmail.com","counts":{},"mode":"","error":""}

# Runtime events are transient and never copied to logs. Reject arbitrary strings.
_RUNTIME_STATES = {"online":"最近通信成功", "connecting":"连接中", "backoff":"等待重连", "stopped":"已停止"}
_RUNTIME_COUNTERS = ("reconnects","route_changes","wake_recoveries","retries","received","cycles","last_poll_ms","last_cycle_ms","retry_in","smtp_retry_in","imap_retry_in")
def sanitize_runtime(value):
    if not isinstance(value,dict):return {}
    clean={}
    for key in ("wechat","gmail","smtp","imap"):
        v=value.get(key)
        if isinstance(v,str) and v in _RUNTIME_STATES:clean[key]=v
    for key in _RUNTIME_COUNTERS:
        v=value.get(key)
        if type(v) is int and 0<=v<=1_000_000_000:clean[key]=v
    return clean

def runtime_model(value,active=False):
    v=sanitize_runtime(value) if active else {}
    wx=_RUNTIME_STATES.get(v.get("wechat"),"未开始" if not active else "等待状态")
    gm=_RUNTIME_STATES.get(v.get("gmail"),"未开始" if not active else "等待状态")
    def number(k):
        return str(v[k]) if k in v else "—"
    retry=("等待网络恢复 · 最近一次重连预计 "+number("retry_in")+" 秒") if "backoff" in (v.get("wechat"),v.get("gmail"),v.get("smtp"),v.get("imap")) else "未等待重连"
    if not active:retry="启动监听后显示本次连接状态"
    return {"runtime_wx":wx,"runtime_gmail":gm,"runtime_retry":retry,
            "runtime_mail_detail":"发信 "+_RUNTIME_STATES.get(v.get("smtp"),"未观测")+"   ·   收信 "+_RUNTIME_STATES.get(v.get("imap"),"未观测"),
            "runtime_stats":"本次监听  ·  已接收 "+number("received")+"   |   处理轮次 "+number("cycles")+"   |   重连 "+number("retries"),
            "runtime_timing":"最近微信 HTTP 长轮询 "+number("last_poll_ms")+" ms  ·  最近 Gmail / 队列处理轮次 "+number("last_cycle_ms")+" ms"}

ACTIONS.update({"cancel_job":"取消排队任务","diagnose":"网络自检"})
PHASES["cancelled"]="已取消"
ERRORS.update({"job_not_queued":"任务不再排队，不能取消。",
               "cancel_job_not_queued":"任务不再排队，不能取消。",
               "invalid_job_id":"请选择有效的本机排队任务。"})
_FILTERS={"all":"全部","pending":"处理中","submitted":"已提交","attention":"待核对","closed":"已关闭"}
_DIAG_CHANNELS=("smtp","imap","wechat")
_DIAG_STATES={"ok":"连通","online":"连通","failed":"连接失败","timeout":"超时","blocked":"受限","tls_failed":"TLS 验证失败","tls_error":"TLS 验证失败","unsupported":"不支持","cancelled":"已取消","not_tested":"未检测","unknown":"未知","certificate_error":"TLS 证书验证失败","proxy_error":"代理连接失败","network_error":"网络连接失败"}
_DIAG_ROUTES={"direct":"直连","http":"HTTP 代理","socks5":"SOCKS5 代理","mixed":"混合","unsupported":"不支持","unknown":"未知","system":"系统代理"}
def safe_int(n):
    return n if type(n) is int and 0<=n<=1_000_000_000 else None
def recent_rows(raw):
    if not isinstance(raw,(tuple,list)):return []
    rows=[]
    for row in raw[:100]:
        if not isinstance(row,dict):continue
        rid=row.get("rid");phase=row.get("phase")
        if not isinstance(rid,str) or not re.fullmatch(r"[a-f0-9]{32}",rid) or not isinstance(phase,str) or phase not in PHASES:continue
        t=row.get("created_ms")
        if type(t) is not int or not 0<=t<=253402300799999:t=None
        item=dict(rid=rid,phase=phase,created_ms=t,source="notice-v1" if row.get("source")=="notice-v1" else "request",**{k:safe_int(row.get(k)) for k in ("mail_ms","reply_ms","return_ms","total_ms","retries")})
        match=row.get("reply_matched");kind=row.get("input_kind")
        item["reply_matched"]=match if type(match) is bool else None
        item["input_kind"]=kind if isinstance(kind,str) and kind in ("text","image","pdf","transcript","notice","unknown") else "unknown"
        fc,fn=row.get("fragment_count"),row.get("fragment_next")
        if type(fc) is int and 1<=fc<=8 and type(fn) is int and 0<=fn<=fc:
            item.update(fragment_count=fc,fragment_next=fn)
        rows.append(item)
    return rows
def sanitize_diagnostic(value):
    clean={}
    if not isinstance(value,dict):return clean
    for k in _DIAG_CHANNELS:
        row=value.get(k)
        if not isinstance(row,dict):continue
        state=row.get("status");route=row.get("route")
        clean[k]={"status":state if isinstance(state,str) and state in _DIAG_STATES else "unknown",
                  "route":route if isinstance(route,str) and route in _DIAG_ROUTES else "unknown",
                  "elapsed_ms":safe_int(row.get("elapsed_ms"))}
    return clean
def diagnostic_summary(value):
    clean=sanitize_diagnostic(value)
    names={"smtp":"Gmail 发信","imap":"Gmail 收信","wechat":"微信"}
    return "\n".join(names[k]+" · "+_DIAG_STATES[clean[k]["status"]]+" · "+_DIAG_ROUTES[clean[k]["route"]]+" · "+(str(clean[k]["elapsed_ms"])+" ms" if clean[k]["elapsed_ms"] is not None else "—") for k in _DIAG_CHANNELS if k in clean) or "尚未执行网络自检"
def diagnostic_clipboard(snapshot,runtime,diagnostic):
    # Build solely from selected counters/state enums; no addresses, IDs or raw logs.
    m=model(snapshot);r=runtime_model(runtime,True)
    return "\n".join(["微信中转 · 脱敏诊断",
        "待发送："+str(m["mail"])+"；等待回信："+str(m["reply"])+"；服务端确认："+str(m["done"])+"；待核对："+str(m["attention"]),
        "微信："+r["runtime_wx"]+"；Gmail："+r["runtime_gmail"],r["runtime_retry"],r["runtime_stats"],r["runtime_timing"],diagnostic_summary(diagnostic)])

def fragment_progress(row):
    # Visible fraction counts only explicit API ACKs, not phone delivery.
    count,next_=row.get("fragment_count"),row.get("fragment_next")
    if type(count) is not int or type(next_) is not int or not 1<=count<=8 or not 0<=next_<=count:return "—"
    label=f"{next_}/{count}"
    if row.get("phase") in ("wx_unknown","wx_accepted_unconfirmed"):
        label+=" 未确"
    return label

def fragment_summary(row):
    progress=fragment_progress(row)
    if progress=="—":return "所选任务暂没有可确认的分段记录。"
    if row.get("phase") in ("wx_unknown","wx_accepted_unconfirmed"):
        return f"已确认 API 回执 {progress.split()[0]} 段；其余段可能未知或未提交，不自动补发。"
    return f"已确认 API 回执 {progress} 段，不代表手机实收。"
