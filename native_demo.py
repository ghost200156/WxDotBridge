"""Standalone in-memory examples for visual review. No backend calls or account prompts."""
import json
import time
import threading

class DemoSession:
    worker=None
    window=None
    def __init__(self):
        self.lock=threading.Lock()
        self.cancel=threading.Event()
        self.active="run"
        self.stopping=False
        self.diagnostic="尚未执行网络自检"
        self.messages=[]
        self.gmail=self.wechat=self.enabled=True
        now=int(time.time()*1000)
        self.rows=[]
        for i,phase in enumerate(["mailed","done","wx_unknown","queued","done","reply_ready","done","cancelled",
                                  "wx_accepted_unconfirmed","done","expired","done"]+["done"]*23):
            done=phase=="done"
            self.rows.append(dict(rid=f"{(0x73af82d6-i*0x17238a5)%2**32:032x}",created_ms=now-27000-i*201000,
                phase=phase,input_kind="unknown",reply_matched=phase in ("done","reply_ready","wx_unknown","wx_accepted_unconfirmed"),mail_ms=None if phase=="queued" else 346+i*22,reply_ms=14380 if done or phase.startswith("wx") else None,
                return_ms=713 if done else None,total_ms=15439+i*22 if done else None,retries=0,
                fragment_count=3 if done or phase=="wx_unknown" else None,
                fragment_next=3 if done else 1 if phase=="wx_unknown" else None))

    def command(self,action,rid):
        with self.lock:
            if action=="stop":self.active=""
            elif self.active:return
            elif action=="cancel_job":
                for r in self.rows:
                    if r["rid"]==rid and r["phase"]=="queued":r["phase"]="cancelled"
            elif action=="diagnose":self.diagnostic="Gmail 发信 · 连通 · 直连 · 182 ms\nGmail 收信 · 连通 · 直连 · 246 ms\n微信 · 连通 · 直连 · 54 ms"
            elif action=="run" and self.enabled:self.active="run"
            elif action=="disable":
                self.enabled=False
                for row in self.rows:
                    if row["phase"] in ("queued","mailed","reply_ready"):row["phase"]="disabled"
            elif action=="enable" and self.gmail and self.wechat:self.enabled=True
            elif action=="forget_gmail":self.gmail=False
            elif action=="forget_wechat":self.wechat=False
            elif action=="pair":self.wechat=True
            elif action in ("gmail","oauth"):self.gmail=True
            self.messages.append("示例状态已更新，未连接网络。")

    def read(self,category):
        phases={"pending":{"queued","mailed","reply_ready"},"review":{"wx_unknown","wx_accepted_unconfirmed"},
                "closed":{"expired","cancelled","disabled"},"confirmed":{"done"}}
        with self.lock:
            counts={}
            for r in self.rows:counts[r["phase"]]=counts.get(r["phase"],0)+1
            messages,self.messages=self.messages,[]
            return json.dumps(dict(active=self.active,running=bool(self.active),fresh=False,gmail=self.gmail,
                wechat=self.wechat,enabled=self.enabled,natural=True,appPassword=True,owner="li•••@gmail.com",
                dot="do•••@dotmail.com",route="direct",counts=counts,
                rows=[r for r in self.rows if category=="all" or r["phase"] in phases[category]],
                runtime=dict(wechat="online",gmail="online",smtp="online",imap="online",cycles=113,
                    received=26,retries=0,last_poll_ms=20100,last_cycle_ms=346) if self.active else {},
                local_check_summary="离线示例：邮箱、绑定和自然私聊均为模拟状态。请在正式窗口完成真实授权。",diagnostic=self.diagnostic,copyText="微信桥 · 离线示例，无真实诊断数据",messages=messages,
                receipt="最近回传：服务端确认接收（不代表手机实收）"),ensure_ascii=False)
