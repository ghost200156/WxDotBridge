"""Native Windows GUI. All Tk interaction stays on its main thread."""
import argparse, datetime, hashlib, pathlib, queue, re, threading, tkinter as tk
from tkinter import messagebox
import webbrowser
from desktop_views import Views,BG
from desktop_dialogs import Dialogs
from desktop_state import ACTIONS,PHASES,model,mask,safe_code,error_text,demo_snapshot,wx_summary,sanitize_runtime,runtime_model,recent_rows,sanitize_diagnostic,diagnostic_summary,diagnostic_clipboard,fragment_progress,fragment_summary
ROOT=pathlib.Path(__file__).resolve().parent

class Desktop(Views,Dialogs):
    def __init__(self,root,snapshot_fn,action_fn,smoke=False,dialog_fn=None,recent_fn=None):
        self.root=root;self.snapshot_fn=snapshot_fn;self.action_fn=action_fn;self.smoke=smoke;self.dialog_fn=dialog_fn
        self.active=None;self.cancel=None;self.running=False;self.stopping=False;self.quit_after=False
        self.tray=None;self.qr_window=None;self.qr_canvas=None;self.closed=False;self.page="home"
        self.modal_prompt=None;self.recent_fn=recent_fn;self.recent_cache=[];self.recent_category="all";self.diagnostic={};self.runtime={};self.heartbeat_id=None;self.thread=None;self.events=queue.Queue();self.entries=[];self.s={};self.vars={};self.buttons={};self.nav={}
        root.title("小牛马 · 微信中转");root.geometry("1120x760");root.minsize(880,610);root.configure(bg=BG)
        root.protocol("WM_DELETE_WINDOW",self.close_request)
        self.setup_theme();self.shell();self.refresh();self.switch("home")
        self.log("桌面端已就绪。不会自动启动转发。");self.heartbeat()
    def refresh(self):
        try:self.s=self.snapshot_fn() or {}
        except Exception:self.s={"error":"state_unavailable","busy_external":True}
    def set_button(self,key,enabled,text=None):
        if key in self.buttons:
            b=self.buttons[key];b.configure(state="normal" if enabled else "disabled")
            if text is not None:b.configure(text=text)
    def render(self):
        s=self.s;m=model(s,self.active,self.stopping,self.running)
        c=s.get("counts") or {}
        if not isinstance(c,dict):c={}
        c={k:v for k,v in c.items() if k in PHASES and type(v) is int and 0<=v<=1_000_000_000}
        vals={"state":m["state"],"hint":m["hint"],
              "gmail":("已授权 · "+("应用密码" if s.get("mode")=="app-password" else "OAuth")) if s.get("gmail") else "未授权",
              "wechat":"已绑定本人" if s.get("wechat") else "未绑定",
              "addresses":"发件 "+mask(s.get("owner"))+"  →  "+mask(s.get("dot")),
              "chat_policy":("自然私聊 · 直接发新文字" if s.get("chat_policy")=="natural" else ("旧版授权模式 · 可在连接页升级" if s.get("enabled") else "启用时确认自然私聊")),

              "gmail_route":{"socks5":"网络：自动使用系统本机 SOCKS5 代理",
                "http":"网络：自动使用系统本机 HTTP CONNECT 代理",
                "direct":"网络：系统未配置 Gmail 代理，使用 TLS 直连",
                "mixed":"网络：按系统代理和例外规则连接",
                "unsupported":"网络：系统代理不支持或不是本机无认证代理"}.get(s.get("gmail_route"),"网络：正在读取系统代理状态"),
              "phase_detail":"   ·   ".join(f"{v} {c.get(k,0)}" for k,v in PHASES.items()),
              "last_wx_response":wx_summary(s.get("last_wx_response")),
              **{k:str(m[k]) for k in ("mail","reply","done","attention")}}
        vals["diagnostic"]=diagnostic_summary(self.diagnostic)
        vals.update(runtime_model(self.runtime,self.active=="run" and not self.stopping))
        for k,v in vals.items():self.value(k).set(v)
        self.set_button("primary",m["can_primary"],m["primary"]);self.set_button("disable",m["can_disable"])
        for k in ("gmail_auth","oauth","pair"):self.set_button(k,m["can_connect"])
        self.set_button("forget_gmail",m["can_connect"] and bool(s.get("gmail")))
        self.set_button("forget_wechat",m["can_connect"] and bool(s.get("wechat")))
        self.set_button("diagnose",not m["busy"])
        self.refresh_recent()
        self.set_button("natural_upgrade",m["ready"] and not m["busy"] and bool(s.get("enabled")) and s.get("chat_policy")!="natural")
    def refresh_recent(self):
        tree=getattr(self,"recent_tree",None)
        if self.page!="tasks" or tree is None or not tree.winfo_exists():return
        try:rows=recent_rows(self.recent_fn(category=self.recent_category,limit=100)) if self.recent_fn else []
        except Exception:rows=[]
        if rows!=self.recent_cache or len(tree.get_children())!=len(rows):
            selection=tree.selection();tree.delete(*tree.get_children())
            for row in rows:
                try:t=datetime.datetime.fromtimestamp(row["created_ms"]/1000).strftime("%m-%d %H:%M") if row["created_ms"] is not None else "—"
                except (ValueError,OSError,OverflowError):t="—"
                def fmt(k):return "—" if row[k] is None else str(row[k])
                if tree.exists(row["rid"]):continue
                tree.insert("","end",iid=row["rid"],values=(row["rid"][-8:],t,PHASES[row["phase"]],fragment_progress(row),fmt("mail_ms"),fmt("reply_ms"),fmt("return_ms"),fmt("total_ms"),fmt("retries")))
            for rid in selection:
                if tree.exists(rid):tree.selection_set(rid)
            self.recent_cache=rows
        self.update_cancel_button()
    def filter_recent(self,category):
        self.recent_category=category;self.recent_cache=[];self.refresh_recent()
    def selected_job(self):
        t=getattr(self,"recent_tree",None)
        if self.page!="tasks" or t is None or not t.winfo_exists():return None
        sel=t.selection()
        return next((r for r in self.recent_cache if len(sel)==1 and r["rid"]==sel[0]),None)
    def update_cancel_button(self,event=None):
        r=self.selected_job()
        self.set_button("cancel_job",bool(r and r["phase"]=="queued" and not model(self.s,self.active)["busy"]))
        self.value("selected_fragment").set(fragment_summary(r) if r else "选中任务查看分段确认情况。")
    def cancel_selected_job(self):
        r=self.selected_job()
        if not r or r["phase"]!="queued" or model(self.s,self.active)["busy"]:return False
        if not messagebox.askyesno("取消所选排队任务","仅取消尚未提交邮件的所选任务，已提交、状态未知的任务不会取消。继续？",parent=self.root):return False
        return self.begin("cancel_job",rid=r["rid"])
    def copy_diagnostic(self):
        text=diagnostic_clipboard(self.s,self.runtime,self.diagnostic)
        try:
            self.root.clipboard_clear();self.root.clipboard_append(text);self.log("已复制脱敏诊断。")
        except tk.TclError:self.log("无法复制诊断。")
    def log(self,known_text):
        # Caller supplies only local action/status vocabulary, not external text.
        self.entries.append(datetime.datetime.now().strftime("%H:%M:%S")+"  "+known_text)
        self.entries=self.entries[-160:];self.render_logs()
    def render_logs(self):
        b=getattr(self,"logbox",None)
        if b is None:return
        try:
            if b.winfo_exists():
                b.configure(state="normal");b.delete("1.0","end")
                b.insert("end","\n".join(self.entries[-4:] if self.page=="home" else self.entries))
                b.configure(state="disabled");b.see("end")
        except tk.TclError:pass
    def open_url(self,url):
        if self.smoke:return
        try:webbrowser.open_new_tab(url)
        except Exception:self.log("未能打开官方页面，请手动打开。")
    def open_guide(self):
        if self.smoke:return
        try:
            import os
            os.startfile(str(ROOT/"DESKTOP_GUIDE.md"))
        except Exception:messagebox.showinfo("使用指南","请在程序所在文件夹打开 DESKTOP_GUIDE.md。",parent=self.root)
    def gmail(self):
        if not model(self.s,self.active)["can_connect"]:return
        p=self.prompt("授权 Gmail 应用密码","使用 Google 官方新生成的应用密码。\n"+mask(self.s.get("owner"))+"\n密码仅在本机隐藏输入，验证授权时不会发邮件。",secret=True,password=True)
        if p is not None:self.begin("gmail",password=p)
    def oauth(self):
        if not (ROOT/"private-state"/"client_secret.json").is_file() and not self.smoke:
            messagebox.showinfo("OAuth 高级","可选 OAuth：先按 GOOGLE_SETUP.md 准备 private-state\\client_secret.json。\n应用密码方式不需要此文件。",parent=self.root);return
        if messagebox.askyesno("OAuth 授权","将打开 Google 官方授权页，由本人确认权限。继续？",parent=self.root):self.begin("oauth")
    def primary(self):
        m=model(self.s,self.active,self.stopping,self.running)
        if self.active:self.stop();return
        if not m["can_primary"]:return
        if not m["ready"]:
            if self.page!="connect":self.switch("connect")
            else:messagebox.showinfo("连接未完成","请先授权 Gmail 并绑定本人微信。",parent=self.root)
        elif not self.s.get("enabled"):self.begin("enable")
        else:self.begin("run")
    def disable(self):
        if self.active:return
        if messagebox.askyesno("停用转发","停用会取消未完成的任务，也不会补发停用期间的消息。确认停用？",parent=self.root):self.begin("disable")
    def forget(self,kind):
        if self.active:return
        title="Gmail 授权" if kind=="gmail" else "微信绑定"
        if messagebox.askyesno("清除本机连接",f"确认清除本机保存的{title}？\n本机清除不等于服务端撤销，请在官方账号管理中撤销。",parent=self.root):self.begin("forget_"+kind)
    def begin(self,name,*,password=None,natural=False,rid=None):
        if self.active or self.s.get("busy_external") or self.s.get("error"):return False
        self.active=name;self.cancel=ev=threading.Event();self.stopping=self.running=False
        if name=="run":self.runtime={}
        if name=="diagnose":self.diagnostic={}
        self.log(ACTIONS.get(name,"本机操作")+"：开始。");self.render()
        def emit(kind,text=""):
            # Backend texts are intentionally not rendered; only allowlisted statuses.
            if kind=="error":
                code=text if isinstance(text,str) and re.fullmatch(r"[A-Za-z0-9_-]{1,80}",text) else "operation_failed"
                self.events.put(("error",code))
            elif kind=="diagnostic":self.events.put(("diagnostic",sanitize_diagnostic(text)))
            elif kind=="runtime":self.events.put(("runtime",sanitize_runtime(text)))
            elif kind in ("running","stopped","warning","success","progress"):self.events.put(("stage",kind))
        def ask(kind,payload):
            if kind=="clear_qr":self.events.put(("clear_qr",));return None
            if ev.is_set():return None
            answer=[];done=threading.Event()
            self.events.put(("ask",kind,payload,answer,done))
            while not done.wait(.1):
                if ev.is_set():return None
            return answer.pop() if answer else None
        def worker():
            try:
                kwargs={"emit":emit,"ask":ask,"cancel":ev,"password":password}
                if natural:kwargs["enable_natural_chat"]=True
                if name=="cancel_job":kwargs["rid"]=rid
                self.action_fn(name,**kwargs)
            except Exception as exc:self.events.put(("finish",name,safe_code(exc)))
            else:self.events.put(("finish",name,None))
        self.thread=threading.Thread(target=worker,name="wx-dot-worker",daemon=True);self.thread.start()
        return True
    def start_listener_if_ready(self,*,natural=False):
        # Explicit process flag only. Never performs auth, binding or enabling.
        self.refresh();self.render()
        m=model(self.s,self.active,self.stopping,self.running)
        if not m["ready"] or not self.s.get("enabled") or m["busy"]:
            self.log("启动请求未执行：需要已授权、本人微信已绑定、已启用，且无其他客户端占用或状态错误。")
            return False
        return self.begin("run",natural=natural)
    def stop(self):
        if self.cancel and self.active:
            self.stopping=True;self.cancel.set();self.hide_qr()
            self.log("已请求安全停止。等待当前请求结束。");self.render()
    def handle_events(self):
        while True:
            try:x=self.events.get_nowait()
            except queue.Empty:break
            if x[0]=="ask":self.ask_ui(*x[1:])
            elif x[0]=="clear_qr":self.hide_qr()
            elif x[0]=="diagnostic":
                if self.active=="diagnose":self.diagnostic.update(sanitize_diagnostic(x[1]))
            elif x[0]=="runtime":
                if self.active=="run":self.runtime.update(sanitize_runtime(x[1]))
            elif x[0]=="stage":
                if x[1]=="running":self.running=True;self.log("监听已开始。")
                elif x[1]=="warning":self.log("有需要关注的状态，请查看任务计数。")
            elif x[0]=="error":self.log(error_text(x[1]))
            elif x[0]=="finish":
                _,name,err=x
                self.active=None;self.cancel=None;self.thread=None;self.running=False;self.stopping=False;self.hide_qr()
                self.log(ACTIONS.get(name,"操作")+"："+(error_text(err) if err else "已结束。"))
                self.refresh();self.render()
                if self.quit_after:self.destroy();return
            elif x[0]=="restore":
                self.root.deiconify();self.root.lift()
                if not self.focus_modal():self.root.focus_force()
            elif x[0]=="quit":self.close_request()
    def heartbeat(self):
        if self.closed:return
        self.handle_events()
        if self.closed:return
        self.refresh();self.render();self.heartbeat_id=self.root.after(800,self.heartbeat)
    def minimize(self):
        if self.focus_modal():return
        if self.smoke:self.root.iconify();return
        try:
            from desktop_tray import Tray
            if self.tray is None:
                t=Tray(lambda:self.events.put(("restore",)),lambda:self.events.put(("quit",)))
                if t.start():self.tray=t
            if self.tray and self.tray.available():
                self.root.withdraw();self.log("已最小化到托盘，运行状态保持不变。");return
        except Exception:pass
        self.root.iconify();self.log("已最小化到任务栏，运行状态保持不变。")
    def close_request(self):
        if self.focus_modal():return
        if self.active:
            self.root.deiconify();self.root.lift()
            v=messagebox.askyesnocancel("结束或最小化","正在进行操作。\n是：保持运行并最小化。\n否：安全停止后退出。\n取消：留在桌面。",parent=self.root)
            if v is None:return
            if v:self.minimize();return
            self.quit_after=True;self.stop();return
        self.destroy()
    def destroy(self):
        if self.closed:return
        self.closed=True
        if self.heartbeat_id is not None:
            try:self.root.after_cancel(self.heartbeat_id)
            except tk.TclError:pass
            self.heartbeat_id=None
        self.hide_qr()
        self.dismiss_modal()
        if self.tray is not None:
            try:self.tray.stop()
            except Exception:pass
        self.root.destroy()

def smoke():
    root=tk.Tk();root.withdraw()
    d=Desktop(root,demo_snapshot,lambda *a,**k:None,smoke=True)
    for page in ("connect","tasks","help","home"):d.switch(page);root.update_idletasks()
    assert d.value("state").get()=="等待连接"
    d.destroy()
    print("Desktop Tk smoke OK: four pages, initial disabled state, no network or user data.")

def main():
    p=argparse.ArgumentParser();g=p.add_mutually_exclusive_group();g.add_argument("--smoke-test",action="store_true");g.add_argument("--start-listener",action="store_true");p.add_argument("--enable-natural-chat",action="store_true");opts=p.parse_args()
    if opts.enable_natural_chat and not opts.start_listener:p.error("--enable-natural-chat requires --start-listener")
    if opts.smoke_test:smoke();return
    import win32api,win32event,winerror
    if (ROOT/"WXD_UPGRADE_IN_PROGRESS.json").exists():
        win32api.MessageBox(0,"源码升级未完成，请查看升级指南及备份后再启动。","小牛马 · 微信中转",0x10)
        return

    mutex=win32event.CreateMutex(None,False,"Local\\WxDotBridgeDesktop-"+hashlib.sha256(str(ROOT).lower().encode()).hexdigest()[:16])
    if win32api.GetLastError()==winerror.ERROR_ALREADY_EXISTS:
        win32api.MessageBox(0,"桌面端已打开，请查看任务栏或托盘。","小牛马 · 微信中转",0x40);mutex.Close();return
    try:
        from desktop_backend import snapshot,action,recent_tasks
        root=tk.Tk();app=Desktop(root,snapshot,action,recent_fn=recent_tasks)
        if opts.start_listener:root.after_idle(lambda:app.start_listener_if_ready(natural=opts.enable_natural_chat))
        root.mainloop()
    finally:mutex.Close()
if __name__=="__main__":main()
