using System;
using System.Text.RegularExpressions;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Shapes;

namespace WxDotBridge;

public partial class Shell
{
    Window Dialog(string title,string note,out StackPanel content)
    {
        Restore();
        content=new StackPanel();
        var dialog=new Window {
            Owner=this, Title=title, Width=468, SizeToContent=SizeToContent.Height, ResizeMode=ResizeMode.NoResize,
            WindowStartupLocation=WindowStartupLocation.CenterOwner, ShowInTaskbar=false, Background=Brushes.White,
            FontFamily=FontFamily, FontSize=14, Foreground=Foreground,
            Content=new Border { Padding=new Thickness(26,22,26,24), Background=Brushes.White, Child=content },
            UseLayoutRounding=true, SnapsToDevicePixels=true, Icon=Icon
        };
        dialog.Resources.MergedDictionaries.Add(Resources);
        TextOptions.SetTextFormattingMode(dialog,TextFormattingMode.Display);
        content.Children.Add(new TextBlock { Text=title, FontSize=20, FontWeight=FontWeights.Bold });
        content.Children.Add(new TextBlock { Text=note, TextWrapping=TextWrapping.Wrap, LineHeight=23,
            Foreground=FindBrush("Secondary"), Margin=new Thickness(0,11,0,12) });
        dialog.Closed+=(_,_)=> { if (prompt==dialog) prompt=null; };
        prompt=dialog;
        return dialog;
    }

    Button Actions(StackPanel content,string label,bool single=false)
    {
        var row=new StackPanel { Orientation=Orientation.Horizontal, HorizontalAlignment=HorizontalAlignment.Right, Margin=new Thickness(0,14,0,0) };
        content.Children.Add(row);
        if (!single)
            row.Children.Add(new Button { Content="返回", MinWidth=80, IsCancel=true, Margin=new Thickness(0,0,10,0) });
        var ok=new Button { Content=label, MinWidth=86, Style=(Style)FindResource("Primary") };
        row.Children.Add(ok);
        return ok;
    }

    bool Confirm(string title,string note,string ok)
    {
        var dialog=Dialog(title,note,out var body);
        Actions(body,ok).Click+=(_,_)=>dialog.DialogResult=true;
        return dialog.ShowDialog()==true;
    }
    void HelpClick(object sender,RoutedEventArgs e)
    {
        var dialog=Dialog("使用微信桥",
            "1. 在连接设置里填写本人 Gmail 和小牛马专属 Dot 邮箱。用应用密码或 OAuth 授权 Gmail。\n\n"+
            "2. 请输入 OWN 并用本人微信扫码。按需在本机输入 PIN，核实后输入 BIND。请勿转发二维码。\n\n"+
            "3. 输入完整 Dot 邮箱确认转发，再开始监听。自然私聊只处理本人发给该机器人的新文字。\n\n"+
            "4. 暂停会保留队列。停用会关闭未完成的任务。若回执不明，请先核对微信和 Gmail，不要重复提交。\n\n"+
            "最小化可留在托盘。Ctrl + 1 至 4 切换页面，F5 刷新。",out var body);
        Actions(body,"知道了",true).Click+=(_,_)=>dialog.Close();
        dialog.ShowDialog();
    }

    // Called by the local Python worker. Inputs never enter State, the clipboard or the event log.
    public string? Ask(string kind,string message,string expected) => Dispatcher.Invoke(()=>{
        if (quitting || demo) return null;
        ClearPrompt();
        bool setup=kind=="setup", secret=kind is "gmail" or "pin";
        string title=kind switch { "setup"=>"设置转发地址","gmail"=>"授权 Gmail","pin"=>"输入微信 PIN",_=>"确认本人授权" };
        string note=kind switch {
            "setup"=>"填写已获小牛马认可的本人邮箱，以及这个 Dot 的完整专属地址。此步骤只保存地址，不启用监听。",
            "gmail"=>"请为 "+message+" 输入 16 位 Google 应用密码，可保留分组空格。验证时不会发送邮件。",
            _=>message+(expected.Length>0 ? "\n\n请核对并输入  "+expected : "")
        };
        var dialog=Dialog(title,note,out var body);
        void Field(string label,Control box)
        {
            body.Children.Add(new TextBlock { Text=label, Margin=new Thickness(0,6,0,6), FontWeight=FontWeights.SemiBold });
            box.Padding=new Thickness(10,8,10,8);
            box.Template=(ControlTemplate)FindResource("Entry");
            box.FontSize=16;
            body.Children.Add(box);
        }
        var owner=new TextBox { MaxLength=254 };
        var destination=new TextBox { MaxLength=254 };
        var password=new PasswordBox { MaxLength=32 };
        if (secret) Field(kind=="gmail" ? "应用密码" : "PIN",password);
        else
        {
            Field(setup ? "发件邮箱" : "确认内容",owner);
            if (setup) Field("Dot 收件邮箱",destination);
        }
        var error=new TextBlock { Foreground=FindBrush("Danger"), Margin=new Thickness(0,6,0,0), TextWrapping=TextWrapping.Wrap };
        body.Children.Add(error);
        string? answer=null;
        var submit=Actions(body,setup?"保存地址":"确认");
        submit.IsDefault=true;
        submit.Click+=(_,_)=>{
            string text=secret?password.Password:owner.Text.Trim();
            if (setup && (!text.Contains('@') || !Regex.IsMatch(destination.Text.Trim(),@"^[^@\s]+@([\w-]+\.)*dotmail\.com$",RegexOptions.IgnoreCase)))
                error.Text="请检查发件邮箱和专属 Dot 邮箱的格式。";
            else if (kind=="gmail" && !Regex.IsMatch(text.Replace(" ",""),"^[a-zA-Z0-9]{16}$"))
                error.Text="请填写完整的 16 位应用密码。";
            else if (kind=="pin" && !Regex.IsMatch(text,"^[0-9]{1,16}$")) error.Text="请输入微信提示的数字 PIN。";
            else if (kind=="confirm" && (text=="" || text!=expected)) error.Text="输入内容不一致，请再核对。";
            else { answer=setup?text+"\n"+destination.Text.Trim():text; dialog.DialogResult=true; }
        };
        dialog.ContentRendered+=(_,_)=>Keyboard.Focus(secret ? password : owner);
        dialog.ShowDialog();
        password.Clear();owner.Clear();destination.Clear();
        return answer;
    });

    public void ShowQr(string bits) => Dispatcher.Invoke(()=>{
        if (quitting || demo) return;
        ClearPrompt();
        var dialog=Dialog("本人微信扫码","仅在此电脑显示二维码，请勿截图或转发。等待手机确认，如有需要会提示输入 PIN。",out var body);
        string[] rows=bits.Split('\n');
        int unit=Math.Max(2,354/rows.Length);
        var g=new StreamGeometry();
        using (var ctx=g.Open())
        {
            for (int y=0;y<rows.Length;y++)
                for (int x=0;x<rows[y].Length;x++)
                {
                    if (rows[y][x]!='1') continue;
                    int start=x;
                    while (x+1<rows[y].Length && rows[y][x+1]=='1') x++;
                    ctx.BeginFigure(new Point(start*unit,y*unit),true,true);
                    ctx.LineTo(new Point((x+1)*unit,y*unit),false,false);
                    ctx.LineTo(new Point((x+1)*unit,(y+1)*unit),false,false);
                    ctx.LineTo(new Point(start*unit,(y+1)*unit),false,false);
                }
        }
        var qr=new Path { Data=g, Width=unit*rows.Length, Height=unit*rows.Length, HorizontalAlignment=HorizontalAlignment.Center, Fill=Brushes.Black };
        RenderOptions.SetEdgeMode(qr,EdgeMode.Aliased);
        body.Children.Add(qr);
        Actions(body,"取消扫码",true).Click+=(_,_)=>dialog.Close();
        dialog.Closing+=(_,_)=> { if (prompt==dialog) command("stop",""); };
        dialog.Show();
    });

    public void ClearPrompt() => Dispatcher.Invoke(()=>{
        var currentPrompt=prompt;
        prompt=null;
        currentPrompt?.Close();
    });
}
