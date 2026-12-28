"""In-process WPF host. Python owns the instance lock, Store and relay lifetime."""
if __name__=="__main__":
    from desktop_boot import main as boot
    raise SystemExit(boot())
from update_engine import home_for
from update_manager import Manager
import argparse
import ctypes
import hashlib
import json
from pathlib import Path
import queue
import re
import time
from task_metrics import ProcessSampler,stage_stats,process_working_set,performance_summary
import threading

import desktop_backend as backend
import desktop_state as ui
from bridge import validate_config, exclusive
from core import BridgeError, safe_wx_diagnostic

ROOT=Path(__file__).resolve().parent
HOME=home_for(ROOT)
MARKER=HOME/"WXD_UPGRADE_IN_PROGRESS.json"
CATEGORIES={"all","pending","confirmed","review","closed"}
ACTIONS={**ui.ACTIONS,"setup":"设置邮箱"}
ERRORS={
    "config_exists":"已有本地配置，未覆盖。请先核对连接设置。",
    "invalid_config_email":"请输入完整的发件邮箱和 Dot 邮箱。",
    "recipient_not_dotmail":"收件地址必须是本人的 dotmail.com 邮箱或其子域邮箱。",
    "same_address":"发件和收件邮箱不能相同。",
    "job_not_cancellable":"任务已经离开队列，无法取消。",
    "source_upgrade_incomplete":"升级未完成。请先恢复本地源码。",
    "oauth_missing":"请先按 GOOGLE_SETUP.md 在本目录的 private-state 中准备 client_secret.json。",
    "app_password_requires_personal_gmail":"应用密码方式需要个人 Gmail 地址。",
    "operation_denied":"当前连接状态已改变，请核对后再试。",
}

def check_location(base):
    if MARKER.exists():raise BridgeError("source_upgrade_incomplete")
    # Never follow a redirected state directory into another installation.
    if base.resolve()!=base.absolute() or any((base/name).resolve().parent!=base.absolute()
            for name in ("config.json","state.db","client_secret.json","instance.lock")):
        raise BridgeError("state_unavailable")

def setup(base,ask,cancel):
    result=ask("setup",{})
    if not result or cancel.is_set():raise BridgeError("cancelled")
    owner,dot=result.split("\n")
    data={"owner_email":owner.strip(),"dot_email":dot.strip()}
    validate_config(base,data.copy())
    base.mkdir(exist_ok=True)
    with exclusive(base):
        if (base/"config.json").exists() or (base/"state.db").exists():raise BridgeError("config_exists")
        if cancel.is_set():raise BridgeError("cancelled")
        with (base/"config.json").open("x",encoding="utf8") as f:
            json.dump(data,f,indent=2)

def local_check_summary(s, fresh, active, running, stopping):
    """Only previously observed local snapshot flags, fixed labels, no paths/IDs."""
    if s.get("error") and not fresh:return "本机状态暂不可读。请确认从原安装目录打开，避免跨目录复制配置；不要重新授权来替代已有状态。"
    if s.get("busy_external") and not active:return "另一个监听器占用本目录。先在原窗口暂停监听，不要再启动第二个实例。"
    if fresh:return "尚未设置邮箱。先在本机填写本人 Gmail 与专属 Dotmail 地址。"
    if not s.get("gmail"):
        return "尚无 Gmail 授权记录。个人 Gmail 可使用应用专用密码（需先启用两步验证），也可按 OAuth 指南授权。"
    if not s.get("wechat"):
        return "已有本机 Gmail 授权记录（不代表仍有效）。下一步：本人微信扫码绑定。"
    if s.get("cooldown",0)>0:return "微信要求冷却，请按界面所示倒计时等待。不要重复扫码或切换账号绕过。"
    if not s.get("enabled"):return "邮箱和微信绑定记录均存在。核对本人邮箱与接收人后，手动启用转发。"
    if stopping:return "正在安全暂停；等待现有操作结束。"
    if running:return "本机监听已启动。上方是已保存的配置与授权状态，真实连通情况请看运行诊断。"
    if active:return "当前操作尚未结束，请等待。"
    if s.get("gmail_route")=="unsupported":return "当前系统代理类型不受支持。请先在运行诊断核对线路。"
    if s.get("chat_policy")!="natural":return "转发已启用，仍是前缀模式。请本人确认切换自然私聊（普通消息无需前缀）。"
    return "转发已启用，自然私聊已设置。请手动开始监听；需要真实连通时先运行网络自检。"

def allowed(action,s):
    if s.get("busy_external"):return False
    if action=="diagnose":return True
    if s.get("error") or action=="setup":return False
    if action in ("gmail","oauth","pair","forget_wechat","forget_gmail"):return not s["enabled"]
    if action=="disable":return s["enabled"]
    if action=="cancel_job":return True
    if action in ("media_off","notices_off"):return True
    if action in ("media_on","notices_on"):return s["enabled"] and s.get("chat_policy")=="natural" and s.get("mode")=="app-password"
    if not (s["gmail"] and s["wechat"]):return False
    if action=="enable":return not s["enabled"]
    if action=="natural_mode":return s["enabled"] and s.get("chat_policy")!="natural"
    return action=="run" and s["enabled"]

class Session:
    def __init__(self,base=None):
        if base is None:base=HOME/"private-state"
        self.base=base
        self.window=None
        self.worker=None
        self.cancel=threading.Event()
        self.active=""
        self.running=False
        self.runtime={}
        self.diagnostic={}
        self.events=queue.SimpleQueue()
        self.guard=threading.RLock()
        self.local_receipts=0
        self.last_route=None
        self.samples=ProcessSampler()
        self.retry_requests=queue.Queue(maxsize=1)
        self.updates=Manager(self.base.parent,self.notify)
        self.drain=threading.Event()
        self.drained=threading.Event()
        self.install_since=0.0
        self.install_retry=0.0
        self.install_resume=False
        self.install_committed=False
        self.restart_marked=False
        self.resume_after_drain=False

    def abandon_install(self, *, resume=True):
        """Undo a local drain, never the forwarding authorization."""
        with self.guard:
            was_running=self.install_resume
            self.drain.clear()
            self.install_since=0.0
            self.install_resume=False
            self.resume_after_drain=bool(resume and was_running and self.active=="run")
            self.install_retry=time.monotonic()+300
            if resume and was_running and not self.active:
                # The relay already drained; restore its prior active state.
                self.command("run")

    def install_state(self,s):
        """Only the WPF dispatcher may prepare/commit a verified pending update."""
        with self.guard:
            if self.install_committed:
                return dict(update_install_requested=False,update_draining=False,update_exit_ready=False,update_committed=True)
            requested=self.updates.install_requested()
            if self.install_since and (not requested or time.monotonic()-self.install_since>=120):
                self.abandon_install()
            fresh=not (self.base/"config.json").exists() and not (self.base/"state.db").exists()
            safe=(fresh or not s.get("error")) and (not s.get("busy_external") or self.running)
            idle=(self.active=="" and not s.get("busy_external") and not (self.worker and self.worker.is_alive()))
            pending=any(s.get("counts",{}).get(p,0) for p in backend.PHASES if p not in ("done","cancelled","expired","disabled","mail_unknown","wx_unknown","wx_accepted_unconfirmed"))
            ready=bool(self.install_since and idle and not pending and safe)
            can_prepare=bool(requested and not self.install_since and time.monotonic()>=self.install_retry
                         and safe and ((idle and not pending) or (self.active=="run" and self.running and not self.cancel.is_set())))
            return dict(update_install_requested=can_prepare, update_draining=bool(self.install_since),update_exit_ready=ready,update_committed=False)

    def install_command(self,action):
        with self.guard:
            if self.install_committed:return
            if action=="abort_auto_install":
                if self.install_since:self.abandon_install(resume=False)
                return
            if action=="restart_ready":
                if not self.restart_marked:
                    from update_manager import mark_restart_healthy
                    if mark_restart_healthy(self.base.parent,self.running):
                        self.restart_marked=True
                return
            try:check_location(self.base)
            except (OSError,BridgeError):return
            s=backend.snapshot(self.base)
            flags=self.install_state(s)
            if action=="prepare_auto_install" and flags["update_install_requested"]:
                self.install_since=time.monotonic()
                self.install_resume=self.running
                self.resume_after_drain=False
                self.drained.clear()
                self.drain.set()
            elif action=="commit_auto_install" and flags["update_exit_ready"]:
                # handoff claims and starts the separate, bounded worker. It
                # waits for this process/mutex/CLI lock before activation.
                if self.updates.handoff_if_idle(self.install_resume):
                    self.install_committed=True
                else:
                    self.abandon_install()
            self.notify()


    def notify(self):
        if self.window is not None:self.window.RefreshSoon()

    def ask(self,kind,payload):
        if kind=="clear_qr":
            self.window.ClearPrompt()
            return
        if self.cancel.is_set():return
        if kind=="qr":
            import qrcode
            content=payload["content"]
            if not isinstance(content,str) or not 0<len(content)<=4096:raise BridgeError("wechat_invalid_qr")
            qr=qrcode.QRCode(border=4)
            qr.add_data(content)
            qr.make(fit=True)
            bits="\n".join("".join("1" if pixel else "0" for pixel in row) for row in qr.get_matrix())
            self.window.ShowQr(bits)
            return True
        if kind not in ("setup","gmail","pin","confirm"):raise BridgeError("cancelled")
        return self.window.Ask(kind,payload.get("text",""),payload.get("expected",""))

    def emit(self,kind,value):
        with self.guard:
            if kind=="runtime":
                old=self.runtime.get("received",0)
                self.runtime=ui.sanitize_runtime(value)
                self.local_receipts+=max(0,self.runtime.get("received",0)-old)
            elif kind=="retry":
                message={"retry_wake_requested":"已唤醒发信队列，仍按顺序处理；这不代表邮件已发出。","retry_not_safe":"任务不再符合条件，未重试。","retry_not_needed":"队列已在正常处理，无需再次提交。"}.get(value)
                if message:self.events.put(message)
            elif kind=="notice":self.events.put("主动通知未通过校验或回传结果不明；未自动重发。")
            elif kind=="media":
                message={"media_input_rejected":"有个附件未通过本机格式或大小检查，未提交邮件。",
                         "media_mail_unsent":"附件邮件确认未提交，任务已关闭；检查原因后本人可重新主动发送。",
                         "media_mail_unknown":"附件邮件提交结果未知，请核对 Gmail；不会自动重发。",
                         "media_reply_omitted":"收到回复，但有附件未进入回传队列；请查看 Gmail 原邮件。",
                         "media_file_skipped":"附件未尝试回传或已失去有效授权，请查看 Gmail 原邮件。",
                         "media_file_unknown":"附件回传结果未知，请核对微信和 Gmail；不会自动重发。",
                         "media_file_confirmed":"微信服务确认附件提交，不代表手机已收到。",
                         "media_file_unconfirmed":"附件提交后缺少明确业务回执，请在微信核对，不会自动重发。"}
                self.events.put(message.get(value,"有附件未完成处理；请核对任务和 Gmail 原邮件。"))
            elif kind=="diagnostic":self.diagnostic=ui.sanitize_diagnostic(value)
            elif kind=="running":self.running=True
            elif kind=="warning":self.events.put("有需要核对的任务，请查看消息任务。")
            elif kind=="error":self.events.put(ui.error_text(value))
            else:return
        if kind!="runtime":self.notify()

    def command(self,action,rid="",*,natural=False):
        if action in ("prepare_auto_install","commit_auto_install","abort_auto_install","restart_ready") and not rid:
            self.install_command(action);return
        with self.guard:
            if self.install_committed:return
            if action=="stop":self.resume_after_drain=False
            if self.install_since and action=="stop":
                self.abandon_install(resume=False)
            elif self.install_since and action not in ("toggle_updates","check_update","request_update"):
                return
        if action in ("toggle_updates","check_update","request_update") and not rid:
            self.updates.begin(action);return
        if action=="retry_queued":
            if not isinstance(rid,str) or not re.fullmatch("[a-f0-9]{32}",rid):return
            with self.guard:
                if self.active!="run" or not self.running or self.cancel.is_set():return
                try:self.retry_requests.put_nowait(rid)
                except queue.Full:self.events.put("已有排队检查待处理，请稍候。")
            self.notify();return
        if action=="stop":
            with self.guard:
                if self.active:self.cancel.set()
            return
        if action not in ACTIONS or (action!="cancel_job" and rid):return
        with self.guard:
            if self.active:return
            self.cancel=threading.Event()
            self.active=action
            if action=="run":
                self.runtime={};self.retry_requests=queue.Queue(maxsize=1)
                self.drain.clear();self.drained.clear()
            if action=="diagnose":self.diagnostic={}
            self.worker=threading.Thread(target=self._work,args=(action,rid,natural),name="bridge-action",daemon=False)
            self.worker.start()

    def _work(self,action,rid,natural):
        ok=False
        try:
            check_location(self.base)
            if action=="setup":
                setup(self.base,self.ask,self.cancel)
            else:
                s=backend.snapshot(self.base)
                if not allowed(action,s):raise BridgeError("operation_denied")
                if action=="run" and natural and s.get("chat_policy")!="natural":
                    backend.action("natural_mode",emit=self.emit,ask=self.ask,cancel=self.cancel,base=self.base)
                if action=="oauth" and not (self.base/"client_secret.json").is_file():raise BridgeError("oauth_missing")
                password=None
                if action=="gmail":
                    password=self.ask("gmail",{"text":ui.mask(s.get("owner"))})
                    if not password:raise BridgeError("cancelled")
                backend.action(action,emit=self.emit,ask=self.ask,cancel=self.cancel,
                               base=self.base,password=password,rid=rid or None,
                               **({"retry_requests":self.retry_requests,"continuous_recovery":True,"drain":self.drain,"drained":self.drained} if action=="run" else {}))
        except Exception as exc:
            code=ui.safe_code(exc)
            message=ERRORS.get(code,ui.error_text(code))
        else:
            ok=True
            message={"run":"监听已安全暂停。","cancel_job":"排队任务已取消。",
                     "enable":"已启用转发，点击开始监听后生效。","disable":"已停用转发，未完成任务已关闭。",
                     "diagnose":"网络自检已取消。" if self.cancel.is_set() else "网络自检完成。"}.get(action,ACTIONS[action]+"已完成。")
        with self.guard:
            self.events.put(message)
            self.active=""
            self.running=False
            if self.install_since and action=="run" and not (ok and self.drained.is_set() and not self.cancel.is_set()):
                # An unrelated failure or service pause is not a successful
                # drain; preserve stopped state and do not request a restart.
                self.install_resume=False
            # Cancellation while the read-poller is joining can arrive after
            # the relay reached its drain boundary. Resume only an actual
            # drain, never an ordinary authorization/pause or failed send.
            resume=ok and self.resume_after_drain and self.drained.is_set() and not self.cancel.is_set() and action=="run"
            self.resume_after_drain=False
            if resume:self.command("run")
        self.notify()

    def read(self,category):
        page,sep,chosen=category.partition("|")
        if sep:
            if page not in {"home","jobs","connections","diagnostics","settings","hidden"}:raise ValueError("unknown page")
            category=chosen
        else:page="legacy"
        if category not in CATEGORIES:raise ValueError("unknown category")
        self.updates.begin("check_update",auto=True)
        # Only short state transitions are synchronized. SQLite reads stay on the WPF pool thread.
        with self.guard:
            active=self.active
            stopping=bool(active and self.cancel.is_set())
            running=self.running
            runtime=self.runtime.copy()
            diag=self.diagnostic.copy()
            messages=[]
            while not self.events.empty():messages.append(self.events.get())
            if self.local_receipts:
                messages.append(f"本机已入队 {self.local_receipts} 条消息；这不是 Dot 已开始执行的回执。")
                self.local_receipts=0
        try:
            check_location(self.base)
            s=backend.snapshot(self.base)
            fresh=not (self.base/"config.json").exists() and not (self.base/"state.db").exists()
        except (OSError,BridgeError):
            return json.dumps(dict(error=True,active=active,stopping=stopping,messages=messages))
        token=(s.get("gmail_route"),s.get("_route_marker"))
        with self.guard:
            if self.last_route is not None and self.last_route!=token:
                messages.append("检测到系统代理线路变化。下一次 Gmail 新连接会重新选路，无需重发消息。")
            self.last_route=token
        rows=[]
        if page in ("home","jobs","diagnostics","legacy") and not fresh and not s.get("error"):
            try:rows=ui.recent_rows(backend.recent_tasks(self.base,category,limit=3) if page=="home" else backend.recent_tasks(self.base,category))
            except Exception:s["error"]="state_unavailable"
        stats=stage_stats(rows if page in ("diagnostics","legacy") and category=="all" else [])
        timings=stats["total_ms"]
        safe_counts={p:n for p,n in s["counts"].items() if p in backend.PHASES and ui.safe_int(n) is not None}
        from task_metrics import GROUPS
        report=""
        show_report=page in ("diagnostics","legacy")
        with self.guard:
            idle=not s.get("error") and not s["busy_external"] and active in ("","run") and not any(safe_counts.get(p,0) for p in GROUPS["pending"])
            # While running our own listener the held lock is expected.
            if running and not stopping and not s.get("error") and not any(safe_counts.get(p,0) for p in GROUPS["pending"]):idle=True
            self.samples.observe(time.monotonic(),time.process_time(),idle)
            if show_report:report=performance_summary(stats,self.samples,process_working_set(),runtime)
        wx=s.get("last_wx_response")
        install=self.install_state(s)
        return json.dumps(dict(active=active,running=running,stopping=stopping,fresh=fresh,
            error=bool(s.get("error") and not fresh),busy=bool(not active and s["busy_external"]),
            gmail=s["gmail"],wechat=s["wechat"],enabled=s["enabled"],natural=s.get("chat_policy")=="natural",
            owner=ui.mask(s.get("owner")),dot=ui.mask(s.get("dot")),appPassword=s.get("mode")=="app-password",
            route=s.get("gmail_route","unknown"),cooldown=ui.safe_int(s.get("cooldown")) or 0,
            observed_n=timings["n"],observed_p50=timings["p50"],observed_p95=timings["p95"],
            media_enabled=bool(s.get("media")),notices_enabled=bool(s.get("notices")),
            local_check_summary=(local_check_summary(s,fresh,active,running,stopping) if page in ("connections","legacy") else ""),
            **self.updates.view(),**install,counts=safe_counts,rows=([] if page=="diagnostics" else rows),runtime=runtime,diagnostic=ui.diagnostic_summary(diag),
            performance_summary=report,copyText=(ui.diagnostic_clipboard(s,runtime,diag)+"\n"+report if show_report else ""),messages=messages,
            receipt=ui.wx_summary(safe_wx_diagnostic(wx)) if wx else ""),ensure_ascii=False)

def load_ui():
    import pythoncom  # Initialize the main thread as an STA before starting WPF.
    import pythonnet
    folder=ROOT/"app"
    pythonnet.load("coreclr",runtime_config=str(folder/"WxDotBridge.runtimeconfig.json"))
    import clr
    clr.AddReference(str(folder/"WxDotBridge.dll"))
    from WxDotBridge import Shell
    return Shell

def main():
    p=argparse.ArgumentParser()
    modes=p.add_mutually_exclusive_group()
    modes.add_argument("--demo",action="store_true")
    modes.add_argument("--smoke-test",action="store_true")
    modes.add_argument("--start-listener",action="store_true")
    p.add_argument("--enable-natural-chat",action="store_true")
    args=p.parse_args()
    if args.enable_natural_chat and not args.start_listener:p.error("requires --start-listener")
    user=ctypes.windll.user32
    if not user.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
        user.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    import win32api,win32event,winerror
    if MARKER.exists():
        win32api.MessageBox(0,"源码升级未完成，请先恢复本地源码。","微信桥",0x10)
        return 2
    demo=args.demo or args.smoke_test
    mutex=None
    if not demo:
        name="Local\\WxDotBridgeDesktop-"+hashlib.sha256(str(HOME).lower().encode()).hexdigest()[:16]
        mutex=win32event.CreateMutex(None,False,name)
        if win32api.GetLastError()==winerror.ERROR_ALREADY_EXISTS:
            win32api.MessageBox(0,"本目录的微信桥已打开，请查看任务栏或托盘。","微信桥",0x40)
            mutex.Close()
            return 1
    try:
        Shell=load_ui()
        if demo:
            from native_demo import DemoSession
            session=DemoSession()
        else:session=Session()
        import System
        window=Shell(System.Func[System.String,System.String](session.read),
                     System.Action[System.String,System.String](session.command),demo)
        session.window=window
        from update_manager import restart_intent
        if args.start_listener or (not demo and restart_intent(HOME)):
            # The native client always keeps the explicit full-address consent dialog.
            session.command("run",natural=args.enable_natural_chat)
        try:
            return window.Run(args.smoke_test)
        finally:
            session.cancel.set()
            if session.worker:session.worker.join()
    finally:
        if mutex:mutex.Close()

if __name__=="__main__":
    try:raise SystemExit(main())
    except Exception:
        if __import__("sys").stderr is not None:raise
        ctypes.windll.user32.MessageBoxW(None,"桌面端未能启动。请检查本目录的 .venv 和 .NET 10 桌面运行时。","微信桥",16)
        raise SystemExit(1)
