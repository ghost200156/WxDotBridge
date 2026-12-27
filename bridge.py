"""WxDotBridge: opt-in text bridge; all live commands are Windows-only."""
import argparse, contextlib, json, os, pathlib, re, sys, time
from core import Store, BridgeError, process, digest

APP = "WxDotBridge"
def millis(): return int(time.time()*1000)

def config(base):
    path=base/"config.json"
    if not path.is_file(): raise BridgeError("config_missing")
    return validate_config(base,json.loads(path.read_text(encoding="utf-8-sig")))

def validate_config(base,cfg):
    for k in ("owner_email","dot_email"):
        v=cfg.get(k,"")
        if not isinstance(v,str) or not re.fullmatch(r"[a-zA-Z0-9_.+\-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}",v) or v.upper().startswith("REPLACE"):
            raise BridgeError("invalid_config_email")
        cfg[k]=v.lower()
    if cfg["owner_email"]==cfg["dot_email"]:raise BridgeError("same_address")
    host=cfg["dot_email"].split("@",1)[1]
    if not re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)*dotmail\.com",host):raise BridgeError("recipient_not_dotmail")
    cfg["oauth_client_file"]=str(base/"client_secret.json")
    return cfg

def dpapi():
    import win32crypt
    # User-scope DPAPI, no roaming plaintext key or service identity.
    def seal(s):return win32crypt.CryptProtectData(s.encode("utf8"),None,None,None,None,1)
    def unseal(b):return win32crypt.CryptUnprotectData(b,None,None,None,1)[1].decode("utf8")
    return seal,unseal

@contextlib.contextmanager
def exclusive(base):
    import msvcrt
    f=(base/"instance.lock").open("a+b")
    if not f.tell():f.write(b"0");f.flush()
    f.seek(0)
    try:msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
    except OSError:
        f.close()
        raise BridgeError("already_running_stop_with_ctrl_c")
    try:yield
    finally:
        f.seek(0);msvcrt.locking(f.fileno(),msvcrt.LK_UNLCK,1);f.close()

def binding(s):
    v=s.get("wx_binding")
    if not v:raise BridgeError("wechat_not_paired")
    return json.loads(v)

def fingerprint(cfg,b):
    return digest(cfg["owner_email"],cfg["dot_email"],b["owner"],b["bot"])

def main(argv=None):
    ap=argparse.ArgumentParser(description="Windows 私聊文字中转；默认不转发。")
    ap.add_argument("command",choices=["demo","init","status","auth-gmail","auth-app-password","pair","enable","run","disable"])
    opts=ap.parse_args(argv)
    if opts.command=="demo":
        from demo import demo
        demo()
        return
    if (pathlib.Path(__file__).resolve().parent/"WXD_UPGRADE_IN_PROGRESS.json").exists():raise BridgeError("source_upgrade_incomplete")
    if os.name!="nt":raise BridgeError("live_commands_require_windows")
    base=pathlib.Path(__file__).resolve().parent/"private-state"
    base.mkdir(parents=True,exist_ok=True)
    if opts.command=="init":
        f=base/"config.json"
        if not f.exists():
            with f.open("x",encoding="utf8") as o:o.write((pathlib.Path(__file__).parent/"config.example.json").read_text(encoding="utf8"))
        print("私有配置目录：",base);print("编辑 config.json，另放入自己的 Google 桌面应用 client_secret.json。未注册开机启动。")
        return
    with exclusive(base):
        s=Store(base/"state.db",*dpapi())
        try:live(opts.command,base,s)
        finally:s.c.close()

def live(cmd,base,s):
    if cmd=="status":
        print("允许转发：",s.get("enabled")=="yes","；已绑定微信：",bool(s.get("wx_binding")))
        for r in s.c.execute("SELECT phase,COUNT(*) FROM jobs GROUP BY phase"):print(r[0],r[1])
        return
    if cmd=="disable":
        from desktop_backend import disable
        # Share GUI semantics: a crashed write claim is uncertain, not
        # retroactively "cancelled" or prevented from reaching the service.
        disable(s)
        print("已停用；不会补发停用期间消息。");return
    cfg=config(base)
    if cmd in ("auth-gmail","auth-app-password"):
        if s.get("enabled")=="yes":raise BridgeError("disable_before_reauth")
        if cmd=="auth-app-password":
            from appmail import login
            login(cfg,s)
        else:
            from mail import login
            login(cfg,s)
            with s.tx():
                s.put("mail_transport","oauth")
                s.put("gmail_app_password","")
        print("已核实邮件帐户；未发送邮件。");return
    if cmd in ("pair","run") and millis()<int(s.get("wx_pause_until","0")):raise BridgeError("wechat_session_paused_1h")
    if cmd=="pair":
        if s.get("enabled")=="yes":raise BridgeError("disable_before_repair")
        from weixin import pair,SessionPaused
        from desktop_backend import persist_pause
        try:b=pair()
        except SessionPaused:
            persist_pause(s)
            raise
        old=s.get("wx_binding")
        if old and any(json.loads(old)[k]!=b[k] for k in ("owner","bot")):raise BridgeError("different_binding_refused")
        with s.tx():s.put("wx_binding",json.dumps(b))
        print("已在本机记录绑定。");return
    b=binding(s)
    ident=fingerprint(cfg,b)
    if s.get("identity") and s.get("identity")!=ident:raise BridgeError("identity_changed")
    mode=s.get("mail_transport") or "oauth" # backward-compatible with initial OAuth installs
    if mode=="app-password":
        from appmail import AppMail as Mail
    elif mode=="oauth":
        from mail import Mail
    else:
        raise BridgeError("unknown_mail_transport")
    if cmd=="enable":
        if s.get("enabled")=="yes":print("已启用。");return
        Mail(cfg,s) # Verifies Gmail profile before opt-in; no send
        print("请核对下列地址：",cfg["owner_email"]," → ",cfg["dot_email"])
        print("启用后，你发给本人绑定机器人的所有新私聊纯文本会经 Gmail 转给该 Dot，不需要前缀；不补发旧消息。")
        if input("若同意，逐字输入上面的 Dot 完整邮箱：").strip()!=cfg["dot_email"]:raise BridgeError("not_confirmed")
        s.activate_natural(ident,millis(),enable=True)
        print("已启用，尚未启动。运行 run 后监听；Ctrl+C 停止。");return
    if s.get("enabled")!="yes" or not s.get("enabled_since"):raise BridgeError("forwarding_disabled")
    from weixin import WX,SessionPaused
    import threading
    from relay_runtime import run_relay
    from desktop_backend import persist_pause
    print("正在监听本人已授权的机器人私聊新文字。按 Ctrl+C 停止；不写聊天日志。",flush=True)
    try:
        run_relay(s,lambda:Mail(cfg,s),lambda:WX(b),b,threading.Event(),on_pause=lambda:persist_pause(s))
    except SessionPaused:
        persist_pause(s)
        raise

if __name__=="__main__":
    try:main()
    except KeyboardInterrupt:
        print("已停止。")
    except Exception as e:
        # Never print remote responses, URLs, access tokens, raw exceptions or user text.
        k=e.args[0] if isinstance(e,BridgeError) and e.args and isinstance(e.args[0],str) and re.fullmatch(r"[A-Za-z0-9_-]{2,80}",e.args[0]) else type(e).__name__
        print("已安全停止：",k,"。请参阅 README 的排查部分。",file=sys.stderr)
        sys.exit(2)

