using System;
using System.Collections.ObjectModel;
using System.ComponentModel;
using System.Diagnostics;
using System.Linq;
using System.Text.Json;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Media.Animation;
using System.Windows.Threading;
using Forms = System.Windows.Forms;

namespace WxDotBridge;

public partial class Shell : Window
{
    readonly Func<string,string> read;
    readonly Action<string,string> command;
    readonly bool demo;
    readonly ObservableCollection<Job> jobs = [];
    readonly ObservableCollection<string> log = [];
    readonly DispatcherTimer tick = new() { Interval = TimeSpan.FromSeconds(2) };
    readonly DispatcherTimer noticeTimer = new() { Interval = TimeSpan.FromSeconds(5) };
    readonly JsonSerializerOptions json = new() { PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower };
    readonly RadioButton[] nav;
    readonly FrameworkElement[] pages;
    readonly RadioButton[] filters;
    State state = new() { Error = true };
    string wizardAction="";
    string category = "all", primary = "", loadedCategory = "", appliedRequest = "";
    Job[] latestRows = [];
    bool jobsError;
    bool TrayHidden => WindowState==WindowState.Minimized || !IsVisible;
    string CurrentCategory => current==1 ? category : "all";
    string CurrentRequest => demo ? CurrentCategory : (TrayHidden ? "connections|all" :
        (current switch { 0=>"home",1=>"jobs",2=>"connections",_=>"diagnostics" })+"|"+CurrentCategory);
    string? selectRid;
    bool reading, again, compact, quitting, allowClose, audit, handingOff, quitRequested;
    int current, generation, result;
    Forms.NotifyIcon? tray;
    Window? prompt;

    public Shell(Func<string,string> reader, Action<string,string> action, bool demo)
    {
        this.demo = demo;
        read = reader;
        command = action;
        Application.ResourceAssembly = typeof(Shell).Assembly;
        new Application { ShutdownMode = ShutdownMode.OnMainWindowClose };
        InitializeComponent();
        LocalVersion.Text="小牛马  ·  v"+typeof(Shell).Assembly.GetName().Version?.ToString(3);
        nav = [NavHome,NavTasks,NavConnect,NavHealth];
        pages = [Overview,QueuePage,Connections,Health];
        filters = [All,Pending,Confirmed,Review,ClosedTab];
        NavHome.IsChecked = All.IsChecked = true;
        Jobs.ItemsSource = jobs;
        Events.ItemsSource = log;
        if (demo)
        {
            Title += " · 离线示例";
            SampleTag.Visibility = Visibility.Visible;
            LocalText.Text = "示例数据";
        }
        Log(demo ? "离线示例仅在内存中运行，不读取本机连接。" : "桌面端已打开。");
        Width = Math.Min(Width,SystemParameters.WorkArea.Width-40);
        Height = Math.Min(Height,SystemParameters.WorkArea.Height-40);
        SizeChanged += (_,_) => Fit();
        PreviewKeyDown += Shortcuts;
        StateChanged += (_,_) => WindowChanged();
        Closing += ClosingWindow;
        Closed += (_,_) => { tick.Stop(); noticeTimer.Stop(); tray?.Dispose(); };
        noticeTimer.Tick += (_,_) => Dismiss(this,new RoutedEventArgs());
        tick.Tick += (_,_) => Refresh();
        Loaded += (_,_) => { Fit(); tick.Start(); Refresh(); };
    }

    public int Run(bool smoke)
    {
        audit = smoke && demo;
        Application.Current.Run(this);
        return result;
    }

    void Fit()
    {
        compact = ActualWidth < 1010;
        Tag = compact ? "compact" : "full";
        SideWidth.Width = new GridLength(compact ? 78 : 214);
        Brand.Visibility = LocalNote.Visibility = VisibleWhen(!compact);
        TaskBadge.Visibility = VisibleWhen(!compact && state.Pending>0);
        HelpButton.Content = compact ? null : "使用帮助";
        double pad = compact ? 18 : 34;
        Header.Margin = new Thickness(pad,0,pad,12);
        Pages.Margin = new Thickness(pad,0,pad,compact ? 16 : 26);
        DetailWidth.Width = new GridLength(ActualWidth<925 ? 256 : 306);
        RowLimit.Visibility = VisibleWhen(ActualWidth>=1100);
        Hint.MaxWidth = Math.Min(376,Math.Max(251,(ActualWidth-SideWidth.Width.Value-2*pad)*.395));
        Hero.Height = Math.Clamp((ActualWidth-SideWidth.Width.Value-2*pad)*.216,172,248);
    }

    void HeroResized(object sender, SizeChangedEventArgs e)
    {
        double w=e.NewSize.Width, h=e.NewSize.Height;
        Hero.Clip=Geometry.Parse(FormattableString.Invariant($"M0,14Q0,0 14,0H{w-14}Q{w},0 {w},14V{h}H0Z"));
    }

    void Shortcuts(object sender,KeyEventArgs e)
    {
        if (prompt!=null || quitting || handingOff) return;
        if (Keyboard.Modifiers==ModifierKeys.Control && e.Key>=Key.D1 && e.Key<=Key.D4) SetPage(e.Key-Key.D1);
        else if (e.Key==Key.F5) Refresh();
        else if (e.Key==Key.F1) HelpClick(sender,e);
        else return;
        e.Handled=true;
    }

    void Navigate(object sender,RoutedEventArgs e) => SetPage(Array.IndexOf(nav,sender));
    void SetPage(int index)
    {
        if (index==current) return;
        current=index;
        generation++;
        Pages.IsEnabled=false;
        for(int i=0;i<pages.Length;i++) pages[i].Visibility=VisibleWhen(i==current);
        nav[index].IsChecked=true;
        Heading.Text=(string)nav[index].Content;
        if (!audit && SystemParameters.ClientAreaAnimation)
            pages[index].BeginAnimation(OpacityProperty,new DoubleAnimation(.68,1,TimeSpan.FromMilliseconds(125)){FillBehavior=FillBehavior.Stop});
        Landscape.SetListening(current==0 && !TrayHidden && state.Running && !state.Stopping);
        Refresh();
    }

    public void RefreshSoon()
    {
        if (!Dispatcher.HasShutdownStarted) Dispatcher.BeginInvoke(Refresh);
    }

    async void Refresh()
    {
        if (allowClose) return;
        if (reading) { again=true; return; }
        reading=true;
        try
        {
            do
            {
                again=false;
                string requested=CurrentRequest;
                string requestedCategory=CurrentCategory;
                int stamp=generation;
                State? next;
                try
                {
                    next = await Task.Run(()=>JsonSerializer.Deserialize<State>(read(requested),json));
                    if (next==null) throw new JsonException();
                }
                catch (Exception ex)
                {
                    if (audit) { FailAudit(ex); return; }
                    next=new State { Error=true,Active=state.Active };
                }
                foreach (string m in next.Messages) Notify(m);
                if (stamp!=generation || requested!=CurrentRequest) { again=true; continue; }
                state=next;
                appliedRequest=requested;
                Pages.IsEnabled=!quitting && !handingOff;
                if (!TrayHidden || audit) ApplyState(next,requestedCategory);
                if (next.UpdateCommitted) { allowClose=true; Close(); return; }
                if (handingOff && !next.Error)
                {
                    handingOff=false;
                    Pages.IsEnabled=!quitting;
                    HelpButton.IsEnabled=true;
                }
                if (quitting && next.Active=="") { allowClose=true; Close(); return; }
                if (!demo && !audit && !quitting && !quitRequested && prompt==null && OwnedWindows.Count==0 && !next.Error)
                {
                    command("restart_ready","");
                    if (next.UpdateExitReady)
                    {
                        // This dispatcher event is the cancellation cutoff:
                        // no user quit/stop prompt can interleave with a
                        // half-started handoff. The claim itself runs off UI.
                        handingOff=true;
                        Pages.IsEnabled=false;
                        HelpButton.IsEnabled=false;
                        Notify("安装器正在接管，请稍候。");
                        try { await Task.Run(()=>command("commit_auto_install","")); }
                        catch { Notify("安装交接未完成，保留当前版本。"); }
                        again=true;
                        continue;
                    }
                    else if (next.UpdateInstallRequested) command("prepare_auto_install","");
                }
                if (audit) AdvanceAudit();
            } while (again && !allowClose);
        }
        finally { reading=false; }
    }

    static Visibility VisibleWhen(bool condition) => condition ? Visibility.Visible : Visibility.Collapsed;

    void ApplyState(State s,string requested)
    {
        bool connected=s.Active=="run" && s.Running && !s.Stopping;
        bool cooling=s.Cooldown>0;
        string wait=$"微信冷却中，约 {(s.Cooldown+59)/60} 分钟后可再试。";
        (string title,string hint,string button,string action,string icon) =
            s.Stopping ? ("正在安全停止","等待当前请求结束，已提交的任务不会重复发送。","请稍候","","Clock") :
            s.Active=="run" && s.Backoff ? ("等待网络恢复",$"约 {s.Metric("retry_in")} 秒后重连，未确认的任务不会重发。","暂停监听","stop","Pause") :
            connected ? ("正在监听",s.Natural ? "只转发本人发给微信机器人的新私聊文字。" : "当前为旧版前缀模式，暂停后可升级自然私聊。","暂停监听","stop","Pause") :
            s.Active=="run" ? ("正在连接","正在核对本机授权和微信连接。","暂停监听","stop","Pause") :
            s.Active!="" ? (ActionName(s.Active),s.Active=="oauth" ? "请在浏览器中确认，等待授权返回或超时。" : "请按本机窗口的提示操作。","取消操作","stop","Stop") :
            s.Error ? ("状态暂不可用","请检查本机配置、文件权限或升级状态。","重新读取","refresh","Refresh") :
            s.Busy ? ("其他窗口正在使用","请先在原来的窗口安全停止监听。","重新读取","refresh","Refresh") :
            cooling ? ("微信暂时暂停",wait,"查看设置","settings","Link") :
            s.Fresh ? ("等待连接","设置邮箱并绑定本人微信，即可与小牛马私聊。","设置连接","settings","Link") :
            !s.Ready ? ("继续连接",!s.Gmail ? "先授权 Gmail，再绑定本人微信。" : "请用本人微信扫码，完成机器人绑定。","继续设置","settings","Link") :
            !s.Enabled ? ("等待启用","连接已就绪，请核对 Dot 邮箱并确认转发范围。","启用转发","enable","Right") :
            ("监听已暂停","开始监听后会继续处理队列。","开始监听","run","Play");
        Status.Text=title;
        Hint.Text=hint;
        primary=action;
        Dot.Fill=Halo.Fill=FindBrush(s.Error||s.Busy||cooling||s.Backoff ? "Amber" : connected ? "Accent":"Secondary");
        MainAction.Content=button;
        MainAction.Tag=FindResource(icon);
        MainAction.IsEnabled=action!="" && s.Active!="oauth";
        Landscape.SetListening(current==0 && connected && !s.Backoff && !TrayHidden);
        Updated.Text=s.Error ? "读取失败" : "更新于  "+DateTime.Now.ToString("HH:mm:ss");
        WxStatus.Text=s.Error ? "未知" : !s.Wechat ? "未绑定" : connected ? s.Channel("wechat") : "已绑定";
        GmailStatus.Text=s.Error ? "未知" : !s.Gmail ? "未授权" : connected ? s.Channel("gmail") : "已授权";
        DotStatus.Text=s.Error ? "未知" : s.Fresh ? "未设置" : s.Enabled ? "已启用转发" : "已设置地址";
        WxStatus.Foreground=FindBrush(s.Wechat ? "Accent":"Secondary");
        GmailStatus.Foreground=FindBrush(s.Gmail ? "Accent":"Secondary");
        DotStatus.Foreground=FindBrush(s.Enabled ? "Accent":"Secondary");
        PendingCount.Text=s.Error ? "—" : s.Pending.ToString("N0");
        DoneCount.Text=s.Error ? "—" : s.Confirmed.ToString("N0");
        ReviewCount.Text=s.Error ? "—" : s.Review.ToString("N0");
        BadgeCount.Text=s.Pending>99 ? "99+" : s.Pending.ToString();
        TaskBadge.Visibility=VisibleWhen(s.Pending>0&&!compact);
        if (current==0 && requested=="all")
        {
            var recent=s.Rows.Take(3).ToArray();
            if (Recent.ItemsSource is not Job[] old || !old.SequenceEqual(recent)) Recent.ItemsSource=recent;
            Empty.Visibility=VisibleWhen(recent.Length==0);
            EmptyTitle.Text=s.Error ? "暂时无法读取任务" : "还没有消息任务";
            EmptyHint.Text=s.Error ? "请检查本机状态，然后刷新。" : connected ? "收到本人微信的新文字后，这里会显示转发进度。" : "连接并开始监听后，这里会显示最近的转发进度。";
        }
        if (current==1) UpdateJobs(s,requested);

        if (current==2) {
        UpdateWizard(s);
        NoticeScope.Content=s.NoticesEnabled?"关闭主动通知实验":"启用主动通知实验";
        MediaScope.Content=s.MediaEnabled?"关闭附件实验":"启用附件实验";
        NoticeScope.IsEnabled=!demo && s.Idle && (s.NoticesEnabled || s.Enabled && s.Natural && s.AppPassword);
        MediaScope.IsEnabled=!demo && s.Idle && (s.MediaEnabled || s.Enabled && s.Natural && s.AppPassword);
        Address.Text=s.Fresh ? "设置发件 Gmail 和专属 Dot 邮箱" : s.Owner+"   →   "+s.Dot;
        Setup.Visibility=VisibleWhen(s.Fresh);
        Setup.IsEnabled=s.Idle;
        bool canConnect=s.Idle && !s.Enabled && !s.Fresh;
        MailConnection.Text=s.Gmail ? "已授权  ·  "+(s.AppPassword?"应用密码":"OAuth") : "可使用应用密码或 OAuth";
        WxConnection.Text=cooling ? wait : s.Wechat ? "已绑定  ·  仅限本人机器人私聊" : "使用本人微信扫描本机二维码";
        Authorize.Content=s.Gmail?"重新授权":"授权 Gmail";
        Pair.Content=s.Wechat?"重新扫码":"扫码绑定";
        ForgetWx.Visibility=VisibleWhen(s.Wechat && !s.Enabled);
        ForgetGmail.Visibility=VisibleWhen(s.Gmail && !s.Enabled);
        Authorize.IsEnabled=OAuth.IsEnabled=ForgetWx.IsEnabled=ForgetGmail.IsEnabled=canConnect;
        Pair.IsEnabled=canConnect && !cooling;
        Consent.Text=!s.Enabled ? "未启用  ·  不会自动转发" : s.Natural ? "自然私聊  ·  无需前缀，不补发旧消息" : "旧版授权  ·  需要 /dot 前缀";
        Enable.Visibility=VisibleWhen(!s.Enabled);
        Disable.Visibility=VisibleWhen(s.Enabled);
        Natural.Visibility=VisibleWhen(s.Enabled && !s.Natural);
        Disable.IsEnabled=Natural.IsEnabled=s.Idle;
        Enable.IsEnabled=s.Ready && s.Idle;
        Listen.Content=s.Active=="run" ? button : "开始监听";
        Listen.IsEnabled=(s.Active=="run" && MainAction.IsEnabled) || (s.Idle && s.Ready && s.Enabled && !cooling);
        ListenState.Text=title;
        }

        if (current==3) {
        WxLive.Text=s.Channel("wechat");
        SmtpLive.Text=s.Channel("smtp");
        ImapLive.Text=s.Channel("imap");
        RuntimeStats.Text=$"接收 {s.Metric("received")} 条     ·     处理 {s.Metric("cycles")} 轮     ·     重连 {s.Metric("retries")} 次"+
            (s.Backoff ? $"     ·     约 {s.Metric("retry_in")} 秒后重试" : "");
        Timings.Text=$"最近微信长轮询  {s.Metric("last_poll_ms")} ms     ·     最近队列处理  {s.Metric("last_cycle_ms")} ms";
        Observed.Text=s.ObservedN==0 ? "近期没有已确认且耗时完整的样本。" :
            $"最近 100 条中有 {s.ObservedN} 条可测：入队至微信接口确认 · 中位数 {Job.Duration(s.ObservedP50)} · "+
            (s.ObservedN<20 ? "不足 20 条，不显示 P95。" : $"P95 {Job.Duration(s.ObservedP95)}。");
        Performance.Text=s.PerformanceSummary.Length>0 ? s.PerformanceSummary : demo ?
            "离线示例：不采集真实进程开销。\n阶段样本和 CPU / 内存指标只在正式监听时提供。" : Observed.Text;
        WxReceipt.Text=s.Receipt=="" ? "暂无微信回传记录" : s.Receipt;
        Route.Text="Gmail  ·  "+s.RouteText;
        TestHint.Text=demo ? "仅演示检测结果，不会连接网络。" : s.Active=="run" ? "请先暂停监听，再测试三个服务的 TLS 连接。" : "只测试 TLS 连接，不登录账号、不读取或发送消息。";
        TestResult.Text=s.Active=="diagnose" ? "正在检查 Gmail 和微信连接…" : s.Diagnostic;
        UpdateLabel.Text=demo?"版本更新 · 离线示例":"当前版本  "+s.AppVersion+
            (s.UpdatePending.Length>0?"　·　已下载  "+s.UpdatePending:"");
        UpdateInfo.Text=demo?"示例不联网。":(s.UpdateDraining?"正在等待已接收的任务安全完成。暂不接收新任务，超时会恢复监听再试。\n":"")+s.UpdateStatus;
        UpdateToggle.Content=s.UpdateEnabled?"暂停自动下载与安装":"开启自动下载与安装";
        // A rate limit affects only the network check, not the user's local preferences.
        UpdateToggle.IsEnabled=!demo && !s.UpdateBusy;
        UpdateCheck.IsEnabled=!demo && !s.UpdateBusy && s.UpdateRetrySeconds<=0;
        UpdateCheck.Content=s.UpdateChecking?"正在检查…":s.UpdateRetrySeconds>0?"稍后可重试":"检查更新";
        UpdateOnce.IsEnabled=!demo && !s.UpdateBusy && s.UpdatePending.Length>0;
        Diagnose.Content=s.Active=="diagnose"?"取消自检":"开始自检";
        Diagnose.IsEnabled=!s.Busy && !s.Stopping && s.Active is "" or "diagnose";
        Copy.IsEnabled=s.CopyText.Length>0;
        }
    }
    void UpdateWizard(State s)
    {
        bool known=!s.Error;
        bool address=known&&!s.Fresh;
        bool mail=address&&s.Gmail;
        bool wx=mail&&s.Wechat;
        bool consent=wx&&s.Enabled;
        bool listening=consent&&s.Active=="run"&&s.Running&&!s.Stopping&&!s.Backoff;
        bool[] done=[address,mail,wx,consent,listening];
        TextBlock[] steps=[Step1,Step2,Step3,Step4,Step5];
        Border[] bars=[StepBar1,StepBar2,StepBar3,StepBar4,StepBar5];
        string[] names=["地址","授权","绑定","确认","监听"];
        int count=done.Count(x=>x);
        for(int i=0;i<steps.Length;i++)
        {
            bool next=known&&!done[i]&&i==count;
            bars[i].Background=FindBrush(done[i]?"Accent":next?"Amber":"Line");
            steps[i].Text=$"{i+1} {names[i]}";
            steps[i].Foreground=FindBrush(done[i]?"Accent":next?"Amber":"Secondary");
            steps[i].FontWeight=next?FontWeights.SemiBold:FontWeights.Normal;
            System.Windows.Automation.AutomationProperties.SetName(steps[i],names[i]+(done[i]?"，已完成":next?"，当前步骤":"，待完成"));
        }
        WizardProgress.Text=known?$"{count} / 5":"— / 5";
        (string title,string note,string label,string action) =
            s.Error?("状态暂不可用","请检查本机配置或文件权限；应用不会覆盖已有身份。","重新读取","refresh"):
            s.Busy?("另一个窗口正在使用","请回到已经打开的窗口安全操作。","", ""):
            s.Stopping?("正在安全停止","等待当前请求结束，不重发未确认任务。","",""):
            s.Active=="run"&&!listening?("正在建立或恢复连接","请等待后台连接状态更新，不需要重复授权。","", ""):
            s.Active=="run"&&listening?("全部完成 · 正在监听","本人微信的转发已启用。更换授权前需先暂停监听、停用转发。","查看运行诊断","diagnostics"):
            s.Active!=""?("请完成当前操作","按本机窗口提示操作，取消后可从当前步骤继续。","",""):
            !address?("第一步 · 设置转发地址","输入本人 Gmail 和小牛马专属 Dot 邮箱。只配置地址，不会开始转发。","设置邮箱","setup"):
            !mail?("第二步 · 授权 Gmail","推荐使用应用专用密码；也可在下方选择 OAuth。输入授权信息前请核对本人邮箱。","授权 Gmail","gmail"):
            !wx?("第三步 · 绑定本人微信","扫描本机显示的二维码并完成确认。"+(s.Cooldown>0?"微信冷却中，请稍后再试。":""),"扫码绑定","pair"):
            !consent?("第四步 · 确认转发范围","核对专属 Dot 邮箱并手动确认；确认不会补发旧消息。","确认转发","enable"):
            ("第五步 · 开始监听","所有本机配置已完成。点击开始监听才会连接服务并处理等待中的任务。","开始监听","run");
        SetupTitle.Text=title;
        SetupNote.Text=note;
        wizardAction=action;
        WizardAction.Content=label;
        WizardAction.Visibility=VisibleWhen(action!="");
        WizardAction.IsEnabled=action!=""&&(action is "refresh" or "diagnostics" || s.Idle&&
            (action!="pair" || s.Cooldown==0)&&(action!="run" || s.Cooldown==0));
        WizardCheck.IsEnabled=!s.Busy;
        LocalCheck.Text=s.LocalCheckSummary.Length>0?s.LocalCheckSummary:
            (s.Error?"无法读取本机状态。":demo?"离线示例：无真实凭据或网络连接。":"本机状态已读取；网络连通性请单独自检。");
    }
    void WizardActionClick(object sender,RoutedEventArgs e)
    {
        if (current!=2 || appliedRequest!=CurrentRequest || !WizardAction.IsEnabled) return;
        if (wizardAction=="diagnostics") SetPage(3);
        else if (wizardAction=="refresh") Refresh();
        else if (wizardAction is "setup" or "gmail" or "pair" or "enable" or "run") Begin(wizardAction);
    }
    void WizardCheckClick(object sender,RoutedEventArgs e) => SetPage(3);

    Brush FindBrush(string key) => (Brush)FindResource(key);
    static string ActionName(string action) => action switch {
        "gmail" or "oauth"=>"正在授权 Gmail", "pair"=>"正在绑定微信", "setup"=>"正在设置邮箱",
        "enable" or "natural_mode"=>"正在确认转发", "diagnose"=>"正在自检", _=>"正在处理"
    };

    void UpdateJobs(State s,string requested)
    {
        All.Content=$"全部  {s.Total}";
        Pending.Content=$"处理中  {s.Pending}";
        Confirmed.Content=$"已确认  {s.Confirmed}";
        Review.Content=$"需核对  {s.Review}";
        ClosedTab.Content=$"已关闭  {s.Closed}";
        string? wanted=selectRid ?? (requested==loadedCategory ? (Jobs.SelectedItem as Job)?.Rid : null);
        bool changed=requested!=loadedCategory;
        loadedCategory=requested;
        latestRows=s.Rows;
        jobsError=s.Error;
        RefreshJobsDisplay(wanted,changed || selectRid!=null);
        selectRid=null;
    }

    void SearchChanged(object sender,TextChangedEventArgs e)
    {
        if (Jobs==null || NoJobs==null || SearchCount==null || loadedCategory!=category) return;
        RefreshJobsDisplay((Jobs.SelectedItem as Job)?.Rid,false);
    }
    void ClearSearchClick(object sender,RoutedEventArgs e) => JobSearch.Clear();

    void RefreshJobsDisplay(string? wanted,bool scroll)
    {
        var filtered=latestRows.Where(j=>j.Matches(JobSearch.Text)).ToArray();
        if (!jobs.SequenceEqual(filtered))
        {
            // Keep containers for unchanged records and move only rows affected by a new arrival.
            for (int i=0;i<filtered.Length;i++)
            {
                Job row=filtered[i];
                if (i<jobs.Count && jobs[i].Rid==row.Rid)
                {
                    if (jobs[i]!=row) jobs[i]=row;
                    continue;
                }
                int old=-1;
                for (int k=i+1;k<jobs.Count;k++)
                    if (jobs[k].Rid==row.Rid) { old=k;break; }
                if (old<0) jobs.Insert(i,row);
                else { jobs.Move(old,i); if (jobs[i]!=row) jobs[i]=row; }
            }
            while (jobs.Count>filtered.Length) jobs.RemoveAt(jobs.Count-1);
        }
        Jobs.SelectedItem=jobs.FirstOrDefault(j=>j.Rid==wanted)??jobs.FirstOrDefault();
        if (scroll && Jobs.SelectedItem!=null) Jobs.ScrollIntoView(Jobs.SelectedItem);
        SearchCount.Text=$"显示 {jobs.Count} / {latestRows.Length} 条";
        NoJobs.Text=jobsError ? "本机任务暂不可用" : string.IsNullOrWhiteSpace(JobSearch.Text) ?
            "这个分类还没有任务" : "没有匹配任务，试试其他关键词";
        NoJobs.Visibility=VisibleWhen(jobs.Count==0);
        DisplayJob();
    }

    Job? detailed;
    void JobChanged(object sender,SelectionChangedEventArgs e) => DisplayJob();
    void DisplayJob()
    {
        Job? j=Jobs.SelectedItem as Job;
        Details.Visibility=VisibleWhen(j!=null);
        SelectHint.Visibility=VisibleWhen(j==null);
        if (j==null) { detailed=null; return; }
        bool fresh=appliedRequest==CurrentRequest && !state.Error;
        RetryQueued.Visibility=VisibleWhen(j.Phase=="queued" && j.Source!="notice-v1" && state.Active=="run");
        RetryQueued.IsEnabled=fresh && !demo && state.Running && !state.Stopping && !state.Busy;
        CancelJob.Visibility=VisibleWhen(j.Phase is "queued" or "media_queued");
        CancelJob.IsEnabled=fresh && (state.Idle || (state.Active=="run"&&!state.Stopping));
        CancelJob.Content=state.Active=="run" ? "先暂停监听" : "取消排队任务";
        if (detailed==j) return;
        detailed=j;
        JobNumber.Text=j.Number;
        JobTime.Text="创建于  "+j.Time;
        JobPhase.Content=j;
        JobInfo.Text=j.Description;
        JobInputKind.Text="输入类型 · "+j.InputLabel;
        JobLink.Text=j.LinkLabel;
        JobLink.Foreground=FindBrush(j.ReplyMatched==true&&j.Source!="notice-v1"?"Accent":"Secondary");
        SendMs.Text=Job.Duration(j.MailMs);
        ReplyMs.Text=Job.Duration(j.ReplyMs);
        WxMs.Text=Job.Duration(j.ReturnMs);
        OverallMs.Text=j.Total;
        Retries.Text=j.Retries?.ToString()??"—";
        Ack.Text=j.Fragments;
        Segments.Children.Clear();
        Segments.Visibility=VisibleWhen(j.FragmentCount!=null);
        for (int i=0;i<j.FragmentCount;i++)
            Segments.Children.Add(new Border { Background=FindBrush(i<j.FragmentNext ? "Accent":"Line"),CornerRadius=new CornerRadius(3),Margin=new Thickness(0,0,3,0) });
        FragmentNote.Text=j.FragmentCount==null ? "暂无分段记录。" : "仅统计微信服务明确确认的段数，手机实收请在微信中核对。";
    }
    void FilterClick(object sender,RoutedEventArgs e) => ShowJobs((string)((RadioButton)sender).Tag);
    void AllJobsClick(object sender,RoutedEventArgs e) => ShowJobs("all");
    void PendingClick(object sender,RoutedEventArgs e) => ShowJobs("pending");
    void DoneClick(object sender,RoutedEventArgs e) => ShowJobs("confirmed");
    void ReviewClick(object sender,RoutedEventArgs e) => ShowJobs("review");
    void RecentSelected(object sender,SelectionChangedEventArgs e)
    {
        if (Recent.SelectedItem is not Job j) return;
        Recent.SelectedItem=null;
        JobSearch.Clear();
        selectRid=j.Rid;
        ShowJobs("all");
    }
    void ShowJobs(string filter)
    {
        if (category!=filter) { category=filter; generation++; Pages.IsEnabled=false; }
        filters.First(b=>(string)b.Tag==filter).IsChecked=true;
        if (current!=1) SetPage(1);
        else Refresh();
    }
    void RetryQueuedClick(object sender,RoutedEventArgs e)
    {
        if (demo || quitting || !RetryQueued.IsEnabled || appliedRequest!=CurrentRequest || state.Error ||
            state.Active!="run" || !state.Running || state.Stopping || state.Busy ||
            Jobs.SelectedItem is not Job { Phase:"queued" } j || j.Source=="notice-v1") return;
        // This only requests an immediate queue inspection, never reconstructs a submitted task.
        RetryQueued.IsEnabled=false;
        command("retry_queued",j.Rid);
        Refresh();
    }
    void CancelJobClick(object sender,RoutedEventArgs e)
    {
        if (appliedRequest!=CurrentRequest || state.Error) return;
        if (state.Active=="run") { Begin("stop"); return; }
        if (!state.Idle || Jobs.SelectedItem is not Job { Phase:"queued" or "media_queued" } j) return;
        if (Confirm("取消排队任务",$"确认取消 {j.Number}？仅在邮件尚未提交时生效，取消后不会再次发送。","取消任务"))
            Begin("cancel_job",j.Rid);
    }
    void PrimaryClick(object sender,RoutedEventArgs e)
    {
        if (primary=="settings") SetPage(2);
        else if (primary=="refresh") Refresh();
        else if (primary!="") Begin(primary);
    }
    void CommandClick(object sender,RoutedEventArgs e)
    {
        string action=(string)((Button)sender).CommandParameter;
        if (action=="disable" && !Confirm("停用转发","停用会关闭未完成任务，不补发停用期间的消息，也不能撤回已经提交的内容。","停用转发")) return;
        if (action.StartsWith("forget_") && !Confirm("清除本机连接","只清除本机的"+(action=="forget_gmail"?" Gmail 授权":"微信绑定")+"，并关闭未完成的任务。请另行到服务端撤销授权。","确认清除")) return;
        if (action=="oauth" && !demo && !Confirm("Google OAuth","将在浏览器打开 Google 授权页面。请核对本人邮箱和请求的权限。","继续")) return;
        Begin(action);
    }
    void Begin(string action,string rid="")
    {
        if (quitting || (state.Active!="" && action!="stop")) return;
        generation++;
        Pages.IsEnabled=false;
        command(action,rid);
        if (action=="stop") { ClearPrompt(); Log("已请求安全停止。"); }
        else Log(ActionName(action)+"…");
        Refresh();
    }
    void OptionalClick(object sender,RoutedEventArgs e)
    {
        if(demo || !state.Idle)return;
        string key=(string)((Button)sender).Tag;
        bool active=key=="media"?state.MediaEnabled:state.NoticesEnabled;
        Begin(key+(active?"_off":"_on"));
    }
    void UpdateClick(object sender,RoutedEventArgs e)
    {
        if(demo || quitting || state.UpdateBusy) return;
        string action=(string)((Button)sender).CommandParameter;
        if(action=="toggle_updates" && !state.UpdateEnabled && !Confirm("自动更新","仅使用发布者已签名的 GitHub 正式发行版。下载校验后，安全等待当前任务完成，自动安装并重新打开桌面；原连接与监听状态保留。","开启自动更新"))return;
        if(action=="request_update" && !Confirm("安装已校验的更新","任务空闲后尝试本次安装并自动重新打开。若队列未完成或发布无法核验，会继续使用旧版本。","自动安装"))return;
        command(action,""); Refresh();
    }
    void DiagnoseClick(object sender,RoutedEventArgs e) => Begin(state.Active=="diagnose"?"stop":"diagnose");
    void ReloadClick(object sender,RoutedEventArgs e) => Refresh();
    void GoogleClick(object sender,RoutedEventArgs e)
    {
        if (demo) { Notify("离线示例不会打开外部页面。");return; }
        try { Process.Start(new ProcessStartInfo("https://myaccount.google.com/apppasswords"){ UseShellExecute=true }); }
        catch { Notify("请手动打开 Google 账号的应用密码页面。"); }
    }
    void CopyClick(object sender,RoutedEventArgs e)
    {
        if (current!=3 || appliedRequest!=CurrentRequest || state.CopyText.Length==0) return;
        try { Clipboard.SetText(state.CopyText); Notify("已复制脱敏诊断。"); }
        catch { Notify("剪贴板暂不可用，请稍后再试。"); }
    }
    void Log(string msg)
    {
        log.Insert(0,DateTime.Now.ToString("HH:mm:ss")+"     "+msg);
        if (log.Count>160) log.RemoveAt(log.Count-1);
    }
    void Notify(string msg)
    {
        Log(msg); Message.Text=msg;
        Notice.Visibility=Visibility.Visible;
        noticeTimer.Stop();noticeTimer.Start();
    }
    void Dismiss(object sender,RoutedEventArgs e)
    {
        Notice.Visibility=Visibility.Collapsed;
        noticeTimer.Stop();
    }
    void MinimizeClick(object sender,RoutedEventArgs e) => WindowState=WindowState.Minimized;
    void ZoomClick(object sender,RoutedEventArgs e) => WindowState=WindowState==WindowState.Maximized ? WindowState.Normal : WindowState.Maximized;
    void CloseClick(object sender,RoutedEventArgs e) => Close();
    void Restore()
    {
        if (!IsVisible) Show();
        if (WindowState==WindowState.Minimized) WindowState=lastState;
        Activate(); prompt?.Activate();
        RefreshSoon();
    }
    WindowState lastState;
    void WindowChanged()
    {
        Landscape.SetListening(IsVisible && current==0 && state.Running && WindowState!=WindowState.Minimized);
        if (WindowState!=WindowState.Minimized)
        {
            if (tick.Interval>TimeSpan.FromSeconds(2))
            {
                tick.Interval=TimeSpan.FromSeconds(2);
                generation++;
                Pages.IsEnabled=false;
                RefreshSoon();
            }
            lastState=WindowState;
            bool max=WindowState==WindowState.Maximized;
            Surface.Margin=new Thickness(max ? SystemParameters.WindowResizeBorderThickness.Left+4 : 0);
            Zoom.ToolTip=max?"还原":"最大化";
            Zoom.Tag=Geometry.Parse(max ? "M2,2V0H10V8H8 M0,2H8V10H0Z" : "M0,0H10V10H0Z");
            return;
        }
        if (prompt!=null || quitting) { Restore();return; }
        tick.Interval=TimeSpan.FromSeconds(8);
        generation++;
        try
        {
            if (tray==null)
            {
                using var stream=Application.GetResourceStream(new Uri("pack://application:,,,/WxDotBridge;component/bridge.ico")).Stream;
                tray=new Forms.NotifyIcon { Icon=new System.Drawing.Icon(stream,32,32), Text=Title };
                tray.MouseClick+=(_,e)=> { if (e.Button==Forms.MouseButtons.Left) Dispatcher.BeginInvoke(Restore); };
                tray.ContextMenuStrip=new Forms.ContextMenuStrip();
                tray.ContextMenuStrip.Items.Add("打开微信桥",null,(_,_)=>Dispatcher.BeginInvoke(Restore));
                tray.ContextMenuStrip.Items.Add("退出",null,(_,_)=>Dispatcher.BeginInvoke(()=>{Restore();Close();}));
            }
            tray.Visible=true;
            Hide();
        }
        catch { tray?.Dispose();tray=null; }
    }
    void ClosingWindow(object? sender,CancelEventArgs e)
    {
        if (allowClose) return;
        e.Cancel=true;
        if (handingOff) { Notify("安装器正在接管，请稍候。");return; }
        // Leave WM_CLOSE before showing any owned confirmation dialog.
        quitRequested=true;
        Dispatcher.BeginInvoke(RequestExit);
    }
    void RequestExit()
    {
        if (prompt!=null) { quitRequested=false;prompt.Activate();return; }
        if (quitting || handingOff) { quitRequested=false;return; }
        if (state.Active!="" && !Confirm("安全退出微信桥","退出会停止当前操作并等待已发出的请求结束。若要继续监听，请返回后最小化到托盘。","停止并退出")) { quitRequested=false;return; }
        quitting=true;
        Pages.IsEnabled=false;
        generation++;
        command("abort_auto_install","");
        command("stop","");
        RefreshSoon();
    }
}
