"""Shared layout and visual system for the native desktop."""
import tkinter as tk
from tkinter import ttk
FONT="Microsoft YaHei UI"
BG="#F0F4F9"; CARD="#FFFFFF"; INK="#14283D"; MUTED="#536B7E"
SIDE="#102A3E"; ACCENT="#167B77"; LINE="#DCE5EE"; WARN="#98541C"; ERR="#A33737"

class Views:
    def setup_theme(self):
        s=ttk.Style(self.root);s.theme_use("clam")
        for name,bg,fg,hover in [
            ("Primary",ACCENT,"#FFFFFF","#106461"),("Secondary","#E8F0F5",INK,"#D8E8F1"),
            ("Danger","#FCECE9",ERR,"#F3DCD7"),("Nav",SIDE,"#D6E5F0","#24485C"),
            ("NavActive","#2A4E63","#FFFFFF","#355D73")]:
            style=name+".TButton"
            s.configure(style,background=bg,foreground=fg,borderwidth=0,padding=(13,9),
                        font=(FONT,10,"bold"),focusthickness=2,focuscolor="#83A6B7")
            s.map(style,background=[("disabled","#E7EBEF"),("pressed",hover),("active",hover)],
                  foreground=[("disabled","#7E8B97"),("!disabled",fg)])
    def label(self,parent,text="",*,bg=CARD,fg=INK,size=10,bold=False,var=None,wrap=None):
        o=dict(bg=bg,fg=fg,font=(FONT,size,"bold" if bold else "normal"),anchor="w",justify="left")
        if wrap:o["wraplength"]=wrap
        if var is not None:o["textvariable"]=var
        else:o["text"]=text
        return tk.Label(parent,**o)
    def value(self,k):
        if k not in self.vars:self.vars[k]=tk.StringVar()
        return self.vars[k]
    def button(self,parent,text,command,key=None,style="Secondary",**pack):
        b=ttk.Button(parent,text=text,command=command,style=style+".TButton")
        if key:self.buttons[key]=b
        if pack:b.pack(**pack)
        return b
    def card(self,parent):
        return tk.Frame(parent,bg=CARD,highlightthickness=1,highlightbackground=LINE)
    def shell(self):
        side=tk.Frame(self.root,bg=SIDE,width=180);side.pack(side="left",fill="y");side.pack_propagate(False)
        self.label(side,"小牛马",bg=SIDE,fg="#FFFFFF",size=21,bold=True).pack(anchor="w",padx=21,pady=(28,1))
        self.label(side,"微信中转桌面端",bg=SIDE,fg="#B1CBD8",size=10).pack(anchor="w",padx=21,pady=(0,28))
        self.label(side,"工作台",bg=SIDE,fg="#8AABB8",size=9,bold=True).pack(anchor="w",padx=25,pady=(0,5))
        for p,t in [("home","控制台"),("connect","连接与授权"),("tasks","任务与日志"),("help","使用与安全")]:
            self.nav[p]=self.button(side,t,lambda x=p:self.switch(x),style="Nav",fill="x",padx=12,pady=3)
        bottom=tk.Frame(side,bg=SIDE);bottom.pack(side="bottom",fill="x",padx=12,pady=13)
        self.label(bottom,"本机运行 · v0.5",bg=SIDE,fg="#ACCCD8",size=9).pack(anchor="w",padx=10,pady=7)
        self.button(bottom,"最小化",self.minimize,style="Nav",fill="x",pady=2)
        self.button(bottom,"退出程序",self.close_request,style="Nav",fill="x",pady=2)
        main=tk.Frame(self.root,bg=BG);main.pack(side="left",fill="both",expand=True)
        top=tk.Frame(main,bg=CARD,height=52,highlightthickness=1,highlightbackground=LINE)
        top.pack(fill="x");top.pack_propagate(False)
        self.label(top,"个人微信  /  专属 Dot",size=11,bold=True).pack(side="left",padx=23)
        self.label(top,fg=ACCENT,bold=True,var=self.value("state")).pack(side="right",padx=22)
        outer=tk.Frame(main,bg=BG);outer.pack(fill="both",expand=True)
        self.canvas=tk.Canvas(outer,bg=BG,highlightthickness=0,borderwidth=0)
        bar=ttk.Scrollbar(outer,orient="vertical",command=self.canvas.yview);bar.pack(side="right",fill="y")
        self.canvas.configure(yscrollcommand=bar.set);self.canvas.pack(side="left",fill="both",expand=True)
        self.body=tk.Frame(self.canvas,bg=BG);w=self.canvas.create_window((0,0),window=self.body,anchor="nw")
        self.body.bind("<Configure>",lambda e:self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>",lambda e:self.canvas.itemconfigure(w,width=e.width))
        self.root.bind("<MouseWheel>",lambda e:self.canvas.yview_scroll(int(-e.delta/120),"units") if e.widget!=getattr(self,"logbox",None) else None,add="+")
    def switch(self,name):
        self.page=name;self.buttons={}
        for w in self.body.winfo_children():w.destroy()
        for p,b in self.nav.items():b.configure(style=("NavActive" if p==name else "Nav")+".TButton")
        self.canvas.yview_moveto(0)
        {"home":self.home,"connect":self.connect,"tasks":self.tasks,"help":self.help}[name]()
        self.render();self.render_logs()
    def header(self,title,desc):
        c=tk.Frame(self.body,bg=BG);c.pack(fill="x",padx=22,pady=(19,14))
        self.label(c,title,bg=BG,size=22,bold=True).pack(anchor="w")
        self.label(c,desc,bg=BG,fg=MUTED,wrap=720).pack(anchor="w",pady=(4,0))
    def card_info(self,parent,title,detail,status,button=None,key=None,action=None):
        c=self.card(parent);r=tk.Frame(c,bg=CARD);r.pack(fill="x",padx=15,pady=(14,6))
        self.label(r,title,size=13,bold=True).pack(side="left")
        self.label(r,fg=ACCENT,bold=True,var=self.value(status)).pack(side="right")
        self.label(c,detail,fg=MUTED,wrap=280).pack(fill="x",padx=15,pady=(0,11))
        if button:self.button(c,button,action,key,fill="x",padx=15,pady=(0,14))
        return c
    def home(self):
        self.header("控制台","在本人微信机器人私聊直接发新文字，交给专属小牛马，再回传符合条件的答复。")
        hero=tk.Frame(self.body,bg=SIDE);hero.pack(fill="x",padx=22)
        left=tk.Frame(hero,bg=SIDE);left.pack(side="left",fill="both",expand=True,padx=20,pady=16)
        self.label(left,"当前桥接状态",bg=SIDE,fg="#B3CCD9").pack(anchor="w")
        self.label(left,bg=SIDE,fg="#FFFFFF",size=20,bold=True,var=self.value("state")).pack(anchor="w",pady=(4,5))
        self.label(left,bg=SIDE,fg="#D7E6EA",wrap=400,var=self.value("hint")).pack(anchor="w")
        self.label(left,bg=SIDE,fg="#B9D8D5",size=9,var=self.value("chat_policy")).pack(anchor="w",pady=(3,0))
        right=tk.Frame(hero,bg=SIDE);right.pack(side="right",padx=18,pady=13)
        self.button(right,"开始监听",self.primary,"primary","Primary",fill="x",pady=3)
        self.button(right,"停用转发",self.disable,"disable",fill="x",pady=3)
        r=tk.Frame(self.body,bg=BG);r.pack(fill="x",padx=22,pady=(13,0));r.columnconfigure((0,1),weight=1,uniform="conn")
        self.card_info(r,"01  Gmail","应用专用密码连接 Gmail。也支持原来的 OAuth 高级授权方式。","gmail","管理 Gmail 连接",None,lambda:self.switch("connect")).grid(row=0,column=0,sticky="nsew",padx=(0,6))
        self.card_info(r,"02  微信机器人","只接收本人扫码绑定的机器人私聊纯文本。忽略群聊、他人、引用和非文字消息。","wechat","管理微信绑定",None,lambda:self.switch("connect")).grid(row=0,column=1,sticky="nsew",padx=(6,0))
        self.stats()
        self.runtime_panel()
        c=self.card(self.body);c.pack(fill="x",padx=22,pady=(13,20));r=tk.Frame(c,bg=CARD);r.pack(fill="x",padx=15,pady=(10,4))
        self.label(r,"最近动态",size=12,bold=True).pack(side="left")
        self.button(r,"查看全部",lambda:self.switch("tasks"),side="right")
        self.logs(c,4)
    def runtime_panel(self):
        c=self.card(self.body);c.pack(fill="x",padx=22,pady=(13,0))
        self.label(c,"本次监听 · 网络连接",size=12,bold=True).pack(anchor="w",padx=15,pady=(12,6))
        r=tk.Frame(c,bg=CARD);r.pack(fill="x",padx=15,pady=(0,6))
        r.columnconfigure((0,1),weight=1,uniform="net")
        for i,(title,key) in enumerate([("微信","runtime_wx"),("Gmail","runtime_gmail")]):
            b=tk.Frame(r,bg="#F4F7FA");b.grid(row=0,column=i,sticky="nsew",padx=(0,4) if i==0 else (4,0))
            self.label(b,title,bg="#F4F7FA",fg=MUTED,size=9).pack(anchor="w",padx=10,pady=(7,0))
            self.label(b,var=self.value(key),bg="#F4F7FA",bold=True).pack(anchor="w",padx=10,pady=(2,7))
        self.label(c,var=self.value("runtime_mail_detail"),fg=MUTED,wrap=620,size=9).pack(fill="x",padx=15,pady=(0,4))
        self.label(c,var=self.value("runtime_retry"),fg=WARN,wrap=620).pack(fill="x",padx=15,pady=(0,4))
        self.label(c,var=self.value("runtime_stats"),fg=MUTED,wrap=620,size=9).pack(fill="x",padx=15,pady=(0,5))
        if self.page=="tasks":
            self.label(c,var=self.value("runtime_timing"),fg=MUTED,wrap=620,size=9).pack(fill="x",padx=15,pady=(0,5))
            self.label(c,"以上为本机请求与处理轮次耗时，长轮询包含正常等待，均非手机端到端时延。",fg=MUTED,wrap=620,size=9).pack(fill="x",padx=15,pady=(0,5))
        self.label(c,"网络恢复后继续安全步骤，提交结果未知的任务不会自动重发。通信成功不代表手机实收。",fg=MUTED,wrap=620,size=9).pack(fill="x",padx=15,pady=(0,12))
    def stats(self):
        r=tk.Frame(self.body,bg=BG);r.pack(fill="x",padx=22,pady=(13,0));r.columnconfigure((0,1,2,3),weight=1,uniform="stat")
        for i,(k,t,color) in enumerate([("mail","待发邮件",INK),("reply","等待回信",INK),("done","服务端确认","#117750"),("attention","待核对",WARN)]):
            c=self.card(r);c.grid(row=0,column=i,sticky="nsew",padx=(0 if i==0 else 4,0 if i==3 else 4))
            self.label(c,fg=color,size=22,bold=True,var=self.value(k)).pack(anchor="w",padx=13,pady=(8,1))
            self.label(c,t,fg=MUTED).pack(anchor="w",padx=13,pady=(0,9))
    def connect(self):
        self.header("连接与授权","凭据只在本机用户身份下加密保存。需要本人授权、确认启用和手动启动。")
        c=self.card(self.body);c.pack(fill="x",padx=22)
        r=tk.Frame(c,bg=CARD);r.pack(fill="x",padx=17,pady=(14,6))
        self.label(r,"01  邮件连接",size=14,bold=True).pack(side="left")
        self.label(r,fg=ACCENT,bold=True,var=self.value("gmail")).pack(side="right")
        self.label(c,var=self.value("addresses"),fg=MUTED,wrap=710).pack(fill="x",padx=17,pady=4)
        self.label(c,var=self.value("gmail_route"),fg=ACCENT,wrap=710,size=9).pack(fill="x",padx=17,pady=(0,5))
        self.label(c,"请生成一组专用的新应用密码，仅在本机隐藏输入。原 OAuth 流程依然可选。Google 更推荐 OAuth；应用密码权限较广。",fg=MUTED,wrap=710).pack(fill="x",padx=17,pady=(0,12))
        r=tk.Frame(c,bg=CARD);r.pack(fill="x",padx=17,pady=(0,13))
        self.button(r,"授权 Gmail",self.gmail,"gmail_auth","Primary",side="left")
        self.button(r,"获取应用密码",lambda:self.open_url("https://myaccount.google.com/apppasswords"),side="left",padx=5)
        self.button(r,"OAuth 高级",self.oauth,"oauth",side="left")
        self.button(r,"清除本机授权",lambda:self.forget("gmail"),"forget_gmail","Danger",side="right")
        c=self.card(self.body);c.pack(fill="x",padx=22,pady=(13,0))
        r=tk.Frame(c,bg=CARD);r.pack(fill="x",padx=17,pady=(14,6))
        self.label(r,"02  微信绑定",size=14,bold=True).pack(side="left")
        self.label(r,fg=ACCENT,bold=True,var=self.value("wechat")).pack(side="right")
        self.label(c,"确认本人 → 本机显示二维码 → 手机微信扫码 → 必要时输入 PIN → 确认 BIND。",fg=MUTED,wrap=710).pack(fill="x",padx=17,pady=(2,12))
        r=tk.Frame(c,bg=CARD);r.pack(fill="x",padx=17,pady=(0,13))
        self.button(r,"扫码绑定",lambda:self.begin("pair"),"pair","Primary",side="left")
        self.button(r,"清除本机绑定",lambda:self.forget("wechat"),"forget_wechat","Danger",side="right")
        c=self.card(self.body);c.pack(fill="x",padx=22,pady=(13,20))
        self.label(c,"03  启用与运行",size=14,bold=True).pack(anchor="w",padx=17,pady=(14,5))
        self.label(c,"启用前核对完整 Dot 邮箱，确认转发本人机器人私聊的新纯文本，无需前缀；不补发历史消息。暂停只结束本次监听。",fg=MUTED,wrap=710).pack(fill="x",padx=17,pady=(0,6))
        self.label(c,var=self.value("chat_policy"),fg=ACCENT,size=9).pack(fill="x",padx=17,pady=(0,8))
        r=tk.Frame(c,bg=CARD);r.pack(fill="x",padx=17,pady=(0,13))
        self.button(r,"启用转发",self.primary,"primary","Primary",side="left")
        self.button(r,"停用转发",self.disable,"disable",side="left",padx=7)
        self.button(r,"升级自然私聊",lambda:self.begin("natural_mode"),"natural_upgrade",side="left",padx=4)
        self.label(r,fg=MUTED,var=self.value("hint"),wrap=330,size=9).pack(side="left",padx=3)
    def tasks(self):
        self.header("任务与日志","计数来自本机状态库。日志仅显示运行阶段，不记录聊天内容、密码或令牌。")
        self.stats()
        self.runtime_panel()
        c=self.card(self.body);c.pack(fill="x",padx=22,pady=(13,0))
        self.label(c,"任务状态明细",size=13,bold=True).pack(anchor="w",padx=16,pady=(13,6))
        self.label(c,var=self.value("phase_detail"),fg=MUTED,wrap=710).pack(fill="x",padx=16,pady=(0,10))
        self.label(c,"缺明确回执的合法提交会继续监听；真正拒绝或网络结果未知会安全停止。均不自动重发。",fg=WARN,wrap=710).pack(fill="x",padx=16,pady=(0,7))
        self.label(c,var=self.value("last_wx_response"),fg=ACCENT,size=9,wrap=710).pack(fill="x",padx=16,pady=(0,13))
        self.recent_panel()
        self.diagnostic_panel()
        c=self.card(self.body);c.pack(fill="x",padx=22,pady=(13,20))
        self.label(c,"本次运行的脱敏动态",size=13,bold=True).pack(anchor="w",padx=16,pady=(13,7));self.logs(c,13)
    def recent_panel(self):
        c=self.card(self.body);c.pack(fill="x",padx=22,pady=(13,0))
        r=tk.Frame(c,bg=CARD);r.pack(fill="x",padx=15,pady=(12,5))
        self.label(r,"最近任务",size=12,bold=True).pack(side="left")
        filters={"全部":"all","处理中":"pending","已提交":"submitted","待核对":"attention","已关闭":"closed"}
        box=ttk.Combobox(r,state="readonly",values=list(filters),width=12)
        box.set(next((k for k,v in filters.items() if v==self.recent_category),"全部"));box.pack(side="right")
        box.bind("<<ComboboxSelected>>",lambda _:self.filter_recent(filters[box.get()]))
        frame=tk.Frame(c,bg=CARD);frame.pack(fill="x",padx=15)
        cols=("id","created","phase","fragment","mail","reply","return","total","retry")
        self.recent_tree=tree=ttk.Treeview(frame,columns=cols,show="headings",height=6,selectmode="browse")
        widths=(68,84,96,70,56,56,56,56,48)
        for k,label,width in zip(cols,("本机编号","创建时间","状态","段回执","邮件 ms","回信 ms","回传 ms","总计 ms","重试"),widths):
            tree.heading(k,text=label);tree.column(k,width=width,minwidth=33,stretch=True,anchor="center")
        bar=ttk.Scrollbar(frame,orient="vertical",command=tree.yview);bar.pack(side="right",fill="y")
        tree.configure(yscrollcommand=bar.set);tree.pack(side="left",fill="x",expand=True)
        tree.bind("<<TreeviewSelect>>",self.update_cancel_button)
        self.label(c,"随机编号仅显示末 8 位；段回执为明确 API 回执数 / 总段数。未知不等于未送达，— 表示无可观测数据。",fg=MUTED,wrap=650,size=9).pack(fill="x",padx=15,pady=5)
        self.label(c,var=self.value("selected_fragment"),fg=MUTED,wrap=650,size=9).pack(fill="x",padx=15,pady=(0,5))
        self.button(c,"取消所选排队任务",self.cancel_selected_job,"cancel_job","Danger",anchor="e",padx=15,pady=(0,12))
        self.recent_cache=[]
    def diagnostic_panel(self):
        c=self.card(self.body);c.pack(fill="x",padx=22,pady=(13,0))
        self.label(c,"网络自检",size=12,bold=True).pack(anchor="w",padx=15,pady=(12,5))
        self.label(c,"手动检测各连接的网络可达性，不读取消息、不发送邮件。",fg=MUTED,wrap=620,size=9).pack(fill="x",padx=15)
        self.label(c,var=self.value("diagnostic"),fg=INK,wrap=620).pack(fill="x",padx=15,pady=8)
        r=tk.Frame(c,bg=CARD);r.pack(fill="x",padx=15,pady=(0,12))
        self.button(r,"执行网络自检",lambda:self.begin("diagnose"),"diagnose",side="left")
        self.button(r,"复制脱敏诊断",self.copy_diagnostic,side="left",padx=8)
    def logs(self,parent,height):
        r=tk.Frame(parent,bg=CARD);r.pack(fill="both",expand=True,padx=15,pady=(0,13))
        bar=ttk.Scrollbar(r,orient="vertical");bar.pack(side="right",fill="y")
        self.logbox=tk.Text(r,height=height,wrap="word",bg="#F4F7FA",fg=MUTED,relief="flat",font=(FONT,10),padx=11,pady=6,state="disabled",yscrollcommand=bar.set)
        self.logbox.pack(side="left",fill="both",expand=True);bar.configure(command=self.logbox.yview)
    def help(self):
        self.header("使用与安全","只处理本人主动发给绑定机器人的新纯文本。所有真实操作均需本人确认。")
        for title,detail in [
            ("01  Gmail","官方页面生成新应用密码，在本机隐藏输入；不共享密码或验证码。"),
            ("02  微信","本人扫码并按官方提示操作；二维码不会保存到文件，禁止转发。"),
            ("03  启用","核对固定 Dot 完整收件地址，确认转发新私聊纯文本，再点击开始监听；不补发旧历史。"),
            ("04  第一次真实测试","私聊直接发“请只回复：联通成功”，无需前缀。仅接收自然模式启用后的新纯文本。"),
            ("05  停止或撤销","先暂停，再停用。清除本机连接不等于服务端撤销；到 Google 官方和微信绑定页面撤销。")]:
            c=self.card(self.body);c.pack(fill="x",padx=22,pady=(0,7))
            self.label(c,title,size=12,bold=True).pack(fill="x",padx=16,pady=(10,3))
            self.label(c,detail,fg=MUTED,wrap=710).pack(fill="x",padx=16,pady=(0,10))
        r=tk.Frame(self.body,bg=BG);r.pack(fill="x",padx=22,pady=(5,20))
        self.button(r,"Google 应用密码管理",lambda:self.open_url("https://myaccount.google.com/apppasswords"),side="left")
        self.button(r,"本机使用指南",self.open_guide,side="left",padx=8)
