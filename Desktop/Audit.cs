using System;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Interop;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Threading;

namespace WxDotBridge;

public partial class Shell
{
    [DllImport("user32.dll")] static extern uint GetDpiForWindow(IntPtr hwnd);
    [DllImport("user32.dll")] static extern IntPtr GetWindowDpiAwarenessContext(IntPtr hwnd);
    [DllImport("user32.dll")] static extern bool AreDpiAwarenessContextsEqual(IntPtr a,IntPtr b);
    [DllImport("user32.dll")] static extern int GetSystemMetrics(int index);
    readonly Stopwatch startup=Stopwatch.StartNew();
    int step;
    string auditPath="";
    void Capture(string file)
    {
        Surface.UpdateLayout();
        double device=VisualTreeHelper.GetDpi(this).DpiScaleX;
        foreach(double scale in new[]{1d,device}.Distinct())
        {
            int w=(int)Math.Round(Surface.ActualWidth*scale);
            int h=(int)Math.Round(Surface.ActualHeight*scale);
            var bmp=new RenderTargetBitmap(w,h,96*scale,96*scale,PixelFormats.Pbgra32);
            bmp.Render(Surface);
            var encoder=new PngBitmapEncoder();
            encoder.Frames.Add(BitmapFrame.Create(bmp));
            using var output=File.Create(Path.Combine(auditPath,$"{file}-{scale*100:0}.png"));
            encoder.Save(output);
        }
    }
    static void Require(bool condition,string reason)
    {
        if (!condition) throw new InvalidOperationException(reason);
    }
    void FailAudit(Exception ex)
    {
        Console.Error.WriteLine(ex);
        result=1;allowClose=true;Close();
    }
    void AdvanceAudit()
    {
        if (step<0) return;
        int n=step;step=-1;
        tick.Stop();
        Dispatcher.BeginInvoke(DispatcherPriority.ApplicationIdle,new Action(()=>{
            try
            {
                Dismiss(this,new RoutedEventArgs());
                switch (n)
                {
                    case 0:
                        auditPath=Path.GetFullPath("wpf-audit");
                        Directory.CreateDirectory(auditPath);
                        var hwnd=new WindowInteropHelper(this).Handle;
                        uint dpi=GetDpiForWindow(hwnd);
                        bool perMonitor=AreDpiAwarenessContextsEqual(GetWindowDpiAwarenessContext(hwnd),new IntPtr(-4));
                        File.WriteAllText(Path.Combine(auditPath,"qa.txt"),$"Display {GetSystemMetrics(0)}x{GetSystemMetrics(1)}, HWND DPI {dpi}, PMv2 {perMonitor}, WPF {VisualTreeHelper.GetDpi(this).PixelsPerInchX}, shell ready {startup.ElapsedMilliseconds} ms\n");
                        Require(perMonitor && dpi==VisualTreeHelper.GetDpi(this).PixelsPerInchX,"DPI mismatch");
                        Require(state.Running && state.Pending==3,"initial state");
                        Capture("overview"); ShowJobs("all"); break;
                    case 1:
                        Require(jobs.Count==35 && detailed!=null,"jobs");
                        var target=jobs[3];
                        JobSearch.Text=target.Number.ToLowerInvariant();
                        Require(jobs.Count==1 && detailed?.Rid==target.Rid,"short-number search");
                        Require(!RetryQueued.IsEnabled,"demo must not force retry");
                        JobSearch.Text="回传未知";
                        Require(jobs.Count==1 && detailed?.Review==true && !RetryQueued.IsVisible,"unknown search");
                        JobSearch.Clear();
                        Require(jobs.Count==35,"clear search");
                        JobSearch.Text="no-result";
                        Require(jobs.Count==0 && NoJobs.IsVisible,"empty search");
                        JobSearch.Clear();
                        Jobs.SelectedIndex=2;
                        Require(detailed?.Review==true && !CancelJob.IsVisible,"unknown state");
                        Require(JobLink.Text=="回信已按任务编号匹配","persisted reply association");
                        Capture("tasks"); ShowJobs("review");break;
                    case 2:
                        Require(jobs.Count==2 && jobs.All(j=>j.Review),"review");
                        ShowJobs("pending");break;
                    case 3:
                        Require(jobs.Count==3,"pending");
                        Begin("stop");break;
                    case 4:
                        Jobs.SelectedIndex=1;
                        Require(detailed?.Phase=="queued" && CancelJob.IsEnabled && state.Idle,"pause");
                        Begin("cancel_job",detailed!.Rid);break;
                    case 5:
                        Require(jobs.Count==2,"cancel");
                        ShowJobs("closed");break;
                    case 6:
                        Require(jobs.Count==3 && jobs.All(j=>j.Closed),"closed");
                        ShowJobs("confirmed");break;
                    case 7:
                        Require(jobs.Count==state.Confirmed,"confirmed");
                        SetPage(2);break;
                    case 8:
                        Require(WizardProgress.Text=="4 / 5" && wizardAction=="run","wizard readiness");
                        Capture("connections"); SetPage(3);break;
                    case 9:
                        Begin("diagnose");break;
                    case 10:
                        Require(TestResult.Text.Contains("SMTP")||TestResult.Text.Contains("连通"),"diagnostic");
                        Capture("diagnostics");
                        Width=790;Height=580;
                        SetPage(0);break;
                    case 11:
                        Capture("compact-home");ShowJobs("all");break;
                    case 12:
                        Capture("compact-tasks");SetPage(2);break;
                    case 13:
                        Capture("compact-connections");SetPage(3);break;
                    case 14:
                        Capture("compact-diagnostics");
                        File.AppendAllText(Path.Combine(auditPath,"qa.txt"),"PASS  four pages, compact, filters, local search, safe retry UI guards, reply association, wizard readiness, details, pause, cancellation, diagnostics (offline)\n");
                        allowClose=true;Close();return;
                }
                step=n+1;
            }
            catch(Exception ex) { FailAudit(ex); }
        }));
    }
}
