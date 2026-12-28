using System;
using System.Collections.Generic;
using System.Linq;
using System.Text.Json.Serialization;

namespace WxDotBridge;

public record Job(string Rid, string Phase, long? CreatedMs, int? MailMs, int? ReplyMs,
    int? ReturnMs, int? TotalMs, int? Retries, int? FragmentCount, int? FragmentNext,string? Source=null,
    bool? ReplyMatched=null,string? InputKind=null)
{
    public string Number => (Source=="notice-v1"?"通知 · ":"")+Rid[^8..].ToUpperInvariant();
    public string Time => CreatedMs is long stamp ? DateTimeOffset.FromUnixTimeMilliseconds(stamp).ToLocalTime().ToString("MM-dd  HH:mm") : "—";
    public string Label => Phase switch {
        "queued" => "排队中", "media_queued" => "附件待处理", "file_reply_ready" => "附件待回传", "mail_sending" => "正在发信", "mailed" => "等待回复",
        "reply_ready" => "待回传", "wx_sending" => "正在回传", "done" => "服务已确认",
        "mail_unknown" => "发信未知", "wx_unknown" => "回传未知", "wx_accepted_unconfirmed" => "回执待核对",
        "cancelled" => "已取消", "expired" => "已过期", "disabled" => "已停用", _ => "未知状态"
    };
    public bool Matches(string query) => string.IsNullOrWhiteSpace(query) ||
        Number.Contains(query.Trim(),StringComparison.OrdinalIgnoreCase) ||
        Label.Contains(query.Trim(),StringComparison.OrdinalIgnoreCase) ||
        Phase.Contains(query.Trim(),StringComparison.OrdinalIgnoreCase);
    public bool Review => Phase is "mail_unknown" or "wx_unknown" or "wx_accepted_unconfirmed";
    public bool Closed => Phase is "expired" or "cancelled" or "disabled";
    public string Color => Review ? "#995209" : Closed ? "#5C7078" : Phase=="done" ? "#057558" : "#305EAA";
    public string Tint => Review ? "#FFF2D8" : Closed ? "#ECF1F3" : Phase=="done" ? "#DFF6EA" : "#E7EFFD";
    public string Description => Phase switch {
        "media_queued" => "等待本地校验附件，尚未提交邮件。",
        "file_reply_ready" => "正文已获接口确认，待尝试回传附件。",
        "queued" => "邮件尚未提交。暂停监听后，可以取消这条任务。",
        "mail_sending" => "正在向 Gmail 提交请求，请等待当前操作结束。",
        "mailed" => "邮件已提交，正在等待与本任务匹配的 Dot 回信。",
        "reply_ready" => "回信已匹配，等候回传到本人微信。",
        "wx_sending" => "正在向微信提交回复，请等待服务回执。",
        "done" => "微信服务已确认提交。手机实际接收情况请在微信中查看。",
        "mail_unknown" => "无法确认邮件是否发出。请先查看 Gmail 已发送邮件，系统不会自动重发。",
        "wx_unknown" => "回传结果未知。请检查微信和 Gmail 原信，系统不会自动重发或补发剩余段。",
        "wx_accepted_unconfirmed" => "微信接口未给出明确业务回执。请核对手机，系统不会自动重发。",
        "expired" => "回复时间窗口已过，任务已关闭。",
        "cancelled" => "已在发信前取消，系统不会再次发送。",
        "disabled" => "停用转发时已关闭。已提交的内容无法撤回。", _ => "暂无详情"
    };
    public string InputLabel => InputKind switch {
        "text"=>"文字", "image"=>"图片（实验）", "pdf"=>"PDF（实验）", "transcript"=>"微信已有语音转写", "notice"=>"主动通知（实验）", _=>"历史类型未知"
    };
    public string LinkLabel => Source=="notice-v1" || InputKind=="notice" ? "主动通知，不属于回复配对" :
        ReplyMatched is true ? "回信已按任务编号匹配" : ReplyMatched is false ? "尚无已匹配回信" : "未保存匹配记录";
    public string Fragments => FragmentCount is null ? "—" : $"{FragmentNext} / {FragmentCount}";
    public static string Duration(int? value) => value switch {
        null => "—", <1000 => $"{value} ms", <60000 => $"{value/1000.0:0.##} 秒",
        <3600000 => $"{value/60000} 分 {value/1000%60} 秒",
        _ => $"{value/3600000} 时 {value/60000%60} 分"
    };
    public string Total => Duration(TotalMs);
}

public sealed class State
{
    public string Active { get; set; } = "";
    public bool Running { get; set; }
    public bool Stopping { get; set; }
    public bool Fresh { get; set; }
    public bool Error { get; set; }
    public bool Busy { get; set; }
    public bool Gmail { get; set; }
    public bool Wechat { get; set; }
    public bool Enabled { get; set; }
    public bool Natural { get; set; }
    public string Owner { get; set; } = "";
    public string Dot { get; set; } = "";
    [JsonPropertyName("appPassword")] public bool AppPassword { get; set; }
    public string Route { get; set; } = "";
    public int Cooldown { get; set; }
    public Dictionary<string, int> Counts { get; set; } = [];
    public Job[] Rows { get; set; } = [];
    public Dictionary<string, System.Text.Json.JsonElement> Runtime { get; set; } = [];
    public string Diagnostic { get; set; } = "";
    public string PerformanceSummary { get; set; } = "";
    public string LocalCheckSummary { get; set; } = "";
    [JsonPropertyName("copyText")] public string CopyText { get; set; } = "";
    public string Receipt { get; set; } = "";
    public string[] Messages { get; set; } = [];
    public int ObservedN { get; set; }
    public int? ObservedP50 { get; set; }
    public int? ObservedP95 { get; set; }
    public string UpdateStatus { get; set; } = "";
    public string AppVersion { get; set; } = "";
    public string UpdatePending { get; set; } = "";
    public bool UpdateEnabled { get; set; }
    public bool UpdateBusy { get; set; }
    public bool UpdateChecking { get; set; }
    public bool UpdateInstallRequested { get; set; }
    public bool UpdateDraining { get; set; }
    public bool UpdateExitReady { get; set; }
    public bool UpdateCommitted { get; set; }
    public int UpdateRetrySeconds { get; set; }
    public bool MediaEnabled { get; set; }
    public bool NoticesEnabled { get; set; }
    public bool Idle => !Error && !Busy && Active=="";
    public bool Ready => Gmail && Wechat;
    public int Count(params string[] keys) => keys.Sum(k=>Counts.GetValueOrDefault(k));
    public int Pending => Count("queued","media_queued","file_reply_ready","mail_sending","mailed","reply_ready","wx_sending");
    public int Review => Count("mail_unknown","wx_unknown","wx_accepted_unconfirmed");
    public int Confirmed => Count("done");
    public int Closed => Count("cancelled","disabled","expired");
    public int Total => Pending + Review + Confirmed + Closed;
    public string Metric(string key) => Runtime.TryGetValue(key, out var v) ? v.ToString() : "—";
    public string Channel(string key) => Metric(key) switch {
        "online" => "最近通信成功", "connecting" => "连接中", "backoff" => "等待重连",
        "stopped" => "已停止", _ => "未开始"
    };
    public bool Backoff => new[]{"wechat","gmail","smtp","imap"}.Any(k=>Metric(k)=="backoff");
    public string RouteText => Route switch {
        "socks5"=>"本机 SOCKS5 代理", "http"=>"本机 HTTP CONNECT 代理", "direct"=>"TLS 直连",
        "mixed"=>"按系统代理规则连接", "unsupported"=>"当前系统代理不受支持", _=>"线路未知"
    };
}
