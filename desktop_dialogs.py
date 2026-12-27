"""Modal local prompts and in-memory QR drawing. No secrets written to disk."""
import re
import tkinter as tk
from tkinter import ttk
from desktop_views import FONT,CARD,MUTED,ERR,ACCENT,LINE

class Dialogs:
    def prompt(self,title,text,*,secret=False,expected=None,password=False):
        if self.dialog_fn:return self.dialog_fn(title,text,secret=secret,expected=expected,password=password)
        if self.focus_modal():return None
        d=tk.Toplevel(self.root);self.modal_prompt=d;d.title(title);d.configure(bg=CARD);d.resizable(False,False);d.transient(self.root)
        self.label(d,title,size=16,bold=True).pack(fill="x",padx=22,pady=(19,8))
        if expected is not None:text+='\n\n请核对并输入：'+expected
        self.label(d,text,fg=MUTED,wrap=430).pack(fill="x",padx=22,pady=(0,12))
        e=ttk.Entry(d,width=49,show="●" if secret else "",font=(FONT,12));e.pack(fill="x",padx=22,ipady=5)
        if secret:
            for seq in ("<<Copy>>","<<Cut>>","<Control-c>","<Control-x>","<Shift-Delete>","<Control-Insert>"):
                e.bind(seq,lambda ev:"break")
        error=tk.StringVar()
        self.label(d,fg=ERR,var=error,wrap=430,size=9).pack(fill="x",padx=22,pady=(6,0))
        out=[]
        def finish(ok):
            v=e.get() if ok else None
            if ok and expected is not None and v.strip()!=expected:
                error.set("输入内容与要求不一致，请再核对。");return
            if ok and password and not re.fullmatch(r"[A-Za-z0-9]{16}",v.replace(" ","")):
                error.set("请输入 16 字符应用密码（可带分组空格）。");return
            if ok and (not v or not v.strip()):
                error.set("请输入所要求的内容。");return
            out.append(v);e.delete(0,"end");d.destroy()
        r=tk.Frame(d,bg=CARD);r.pack(fill="x",padx=22,pady=(8,19))
        self.button(r,"取消",lambda:finish(False),side="right")
        self.button(r,"确认",lambda:finish(True),style="Primary",side="right",padx=7)
        d.bind("<Return>",lambda ev:finish(True));d.bind("<Escape>",lambda ev:finish(False))
        d.protocol("WM_DELETE_WINDOW",lambda:finish(False))
        d.update_idletasks()
        d.geometry(f"+{max(0,self.root.winfo_x()+(self.root.winfo_width()-d.winfo_reqwidth())//2)}+{max(0,self.root.winfo_y()+105)}")
        try:
            d.grab_set();e.focus_set();d.wait_window()
        finally:
            if self.modal_prompt is d:self.modal_prompt=None
        return out[0] if out else None
    def focus_modal(self):
        d=getattr(self,"modal_prompt",None)
        try:
            if d is not None and d.winfo_exists():
                d.deiconify();d.lift();return True
        except tk.TclError:pass
        return False
    def dismiss_modal(self):
        d,self.modal_prompt=getattr(self,"modal_prompt",None),None
        if d is not None:
            try:d.destroy()
            except tk.TclError:pass
    def show_qr(self,content):
        self.hide_qr()
        if not isinstance(content,str) or not 0<len(content)<=4096:raise ValueError("invalid qr content")
        import qrcode
        qr=qrcode.QRCode(border=4);qr.add_data(content);qr.make(fit=True);matrix=qr.get_matrix()
        scale=max(2,min(7,330//len(matrix)));size=scale*len(matrix)
        d=tk.Toplevel(self.root);self.qr_window=d;d.title("本人微信扫码");d.configure(bg=CARD);d.resizable(False,False);d.transient(self.root)
        self.label(d,"请用你本人的微信扫码",size=16,bold=True).pack(padx=23,pady=(19,5))
        self.label(d,"二维码仅在此电脑显示，不要截图或转发。",fg=MUTED,wrap=340).pack(padx=23,pady=(0,11))
        canvas=tk.Canvas(d,width=size,height=size,bg="#FFFFFF",highlightthickness=1,highlightbackground=LINE)
        self.qr_canvas=canvas;canvas.pack(padx=23)
        for y,r in enumerate(matrix):
            # Run-length horizontal rectangles reduce Tk display-list size.
            start=None
            for x,bit in enumerate(r+[False]):
                if bit and start is None:start=x
                if not bit and start is not None:
                    canvas.create_rectangle(start*scale,y*scale,x*scale,(y+1)*scale,fill="#111A20",outline="")
                    start=None
        self.label(d,"等待微信确认，必要时会提示输入 PIN。",fg=ACCENT,bold=True).pack(pady=11)
        self.button(d,"取消扫码",self.stop,pady=(0,18))
        d.protocol("WM_DELETE_WINDOW",self.stop);d.lift()
    def hide_qr(self):
        d,self.qr_window=self.qr_window,None;self.qr_canvas=None
        if d is not None:
            try:d.destroy()
            except tk.TclError:pass
    def ask_ui(self,kind,payload,answer,done):
        value=None
        try:
            if self.cancel and self.cancel.is_set():return
            if kind=="qr":
                self.show_qr(payload.get("content"));value=True;self.log("本机二维码已显示，等待本人扫码。")
            elif kind=="pin":
                self.hide_qr();value=self.prompt("输入微信 PIN",payload.get("text",""),secret=True)
            elif kind=="confirm":
                self.hide_qr();value=self.prompt("请本人确认",payload.get("text",""),expected=payload.get("expected"))
            elif kind=="clear_qr":self.hide_qr()
        except Exception:
            self.log("本机交互未完成，已停止本次操作。")
            if self.cancel:self.cancel.set()
        finally:
            answer.append(value);done.set()
