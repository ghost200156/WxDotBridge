"""Windows-only end-to-end UI checks using temporary storage and synthetic endpoints."""
import ctypes
import tempfile
import threading
import time
import traceback
from pathlib import Path
from unittest.mock import patch,Mock

import native_desktop as nd

def verify():
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    Shell=nd.load_ui()
    import clr,System
    clr.AddReference("PresentationFramework")
    clr.AddReference("PresentationCore")
    from System.Windows import RoutedEventArgs,WindowState
    from System.Windows.Controls import Button,TextBox,PasswordBox,ScrollViewer
    from System.Windows.Threading import DispatcherTimer
    from System.Windows.Media import PixelFormats,VisualTreeHelper
    from System.Windows.Media.Imaging import RenderTargetBitmap,PngBitmapEncoder,BitmapFrame
    from System.IO import File
    output=Path("wpf-audit").resolve()
    output.mkdir(exist_ok=True)

    def capture(element,name):
        element.UpdateLayout()
        for scale in (1,2):
            img=RenderTargetBitmap(round(element.ActualWidth*scale),round(element.ActualHeight*scale),
                                  96*scale,96*scale,PixelFormats.Pbgra32)
            img.Render(element)
            enc=PngBitmapEncoder()
            enc.Frames.Add(BitmapFrame.Create(img))
            f=File.Create(str(output/(name+"-"+str(100*scale)+".png")))
            try:enc.Save(f)
            finally:f.Close()

    def fake_pair(interact,cancel):
        assert interact("confirm",{"expected":"OWN","text":"本人确认"})=="OWN"
        interact("qr",{"content":"offline-test-only"})
        assert qr_seen.wait(4)
        assert interact("pin",{"text":"测试输入"})=="000000"
        assert interact("confirm",{"expected":"BIND","text":"本人确认"})=="BIND"
        return {"owner":"user-fixture","bot":"bot-fixture","token":"offline-only"}

    def fake_poll(cursor):
        in_poll.set()
        release.wait(5)
        return {"get_updates_buf":"offline","msgs":[]}

    in_poll=threading.Event()
    release=threading.Event()
    qr_seen=threading.Event()
    wx=Mock()
    wx.poll.side_effect=fake_poll
    with tempfile.TemporaryDirectory(dir=".") as tmp, \
         patch("socket.socket.connect",side_effect=AssertionError("no network")), \
         patch("socket.getaddrinfo",side_effect=AssertionError("no DNS")), \
         patch("appmail.AppMail"),patch("weixin.pair",side_effect=fake_pair),patch("weixin.WX",return_value=wx):
        base=Path(tmp).resolve()/"synthetic"
        session=nd.Session(base)
        shell=Shell(System.Func[System.String,System.String](session.read),
                    System.Action[System.String,System.String](session.command),False)
        session.window=shell
        def find(name):return shell.FindName(name)
        def scroll_host(element):
            if isinstance(element,ScrollViewer):return element
            for i in range(VisualTreeHelper.GetChildrenCount(element)):
                host=scroll_host(VisualTreeHelper.GetChild(element,i))
                if host is not None:return host
        def click(control):
            b=find(control) if isinstance(control,str) else control
            assert b.IsEnabled and b.IsVisible,control
            b.RaiseEvent(RoutedEventArgs(Button.ClickEvent))
        def dialog():
            return shell.OwnedWindows[0] if shell.OwnedWindows.Count else None
        def answer(text=None,secret=None,second=None,accept=True):
            body=dialog().Content.Child
            for item in body.Children:
                if isinstance(item,TextBox):
                    item.Text=text or ""
                    text=second
                if isinstance(item,PasswordBox):item.Password=secret or ""
            buttons=body.Children[body.Children.Count-1].Children
            if accept:click(buttons[buttons.Count-1])
            else:dialog().Close()
        def script():
            yield lambda:find("Updated").Text.startswith("更新于")
            assert not base.exists()
            assert find("Status").Text=="等待连接"
            capture(find("Surface"),"first-open")
            # Drive the real button and worker. Only the HTTP response is simulated;
            # network and accounts stay unavailable throughout this test.
            find("NavHealth").RaiseEvent(RoutedEventArgs(Button.ClickEvent))
            yield lambda:find("UpdateCheck").IsEnabled and find("UpdateCheck").IsVisible
            import email.message, io, urllib.error
            headers=email.message.Message()
            headers["X-RateLimit-Remaining"]="0"
            headers["X-RateLimit-Reset"]=str(int(time.time())+120)
            error=urllib.error.HTTPError("https://api.github.com/",403,"Forbidden",headers,io.BytesIO())
            with patch("urllib.request.OpenerDirector.open",side_effect=error) as http:
                click("UpdateCheck")
                yield lambda:not find("UpdateCheck").IsEnabled and find("UpdateToggle").IsEnabled and session.updates.view().get("update_retry_seconds",0)>0
                yield lambda:find("UpdateCheck").Content=="稍后可重试"
                assert "GitHub" in find("UpdateInfo").Text and "最新稳定版" not in find("UpdateInfo").Text
                assert http.call_count==1 and not find("UpdateOnce").IsEnabled
                print("PASS real update button: synthetic HTTP 403 quota=0 -> rate-limit notice, check disabled, preference still available, one request")
            find("NavHome").RaiseEvent(RoutedEventArgs(Button.ClickEvent))
            yield lambda:find("MainAction").IsEnabled and find("MainAction").IsVisible
            click("MainAction")
            yield lambda:find("Setup").IsVisible and find("Setup").IsEnabled
            capture(find("Surface"),"first-settings")
            assert find("WizardProgress").Text=="0 / 5" and find("WizardAction").Content=="设置邮箱"
            assert not session.active and not in_poll.is_set()
            click("WizardAction")
            yield dialog
            capture(dialog().Content,"setup-dialog")
            answer(accept=False)
            yield lambda:not session.active and find("Setup").IsEnabled
            assert not base.exists()
            assert find("WizardProgress").Text=="0 / 5"
            click("WizardAction")
            yield dialog
            answer("sample@gmail.com",second="sample@unit.dotmail.com")
            yield lambda:find("Authorize").IsEnabled and find("WizardProgress").Text=="1 / 5"
            assert find("WizardAction").Content=="授权 Gmail"
            click("WizardAction")
            yield dialog
            answer(secret="invalid")
            assert dialog() is not None
            answer(secret="OFFLINE000000000")
            yield lambda:find("ForgetGmail").IsVisible and find("WizardProgress").Text=="2 / 5"
            assert find("WizardAction").Content=="扫码绑定"
            click("WizardAction")
            yield dialog
            answer("OWN")
            yield lambda:dialog() and "扫码" in dialog().Title
            qr_seen.set()
            yield lambda:dialog() and "PIN" in dialog().Title
            answer(secret="000000")
            yield dialog
            answer("BIND")
            yield lambda:find("Enable").IsEnabled and find("WizardProgress").Text=="3 / 5"
            assert find("WizardAction").Content=="确认转发"
            click("WizardAction")
            yield dialog
            answer("wrong@unit.dotmail.com")
            assert dialog() is not None
            answer("sample@unit.dotmail.com")
            yield lambda:not session.active and find("Listen").IsEnabled and find("ListenState").Text=="监听已暂停"
            assert not in_poll.is_set() and find("WizardProgress").Text=="4 / 5"
            shell.WindowState=WindowState.Minimized
            yield lambda:not shell.IsVisible or shell.WindowState==WindowState.Minimized
            shell.Show()
            shell.WindowState=WindowState.Normal
            yield lambda:find("Listen").IsEnabled and find("WizardAction").Content=="开始监听"
            click("WizardAction")
            yield lambda:in_poll.is_set() and find("ListenState").Text=="正在监听"
            assert find("WizardProgress").Text=="5 / 5"
            print("PASS guided setup, five explicit local steps, consent before start, no network")
            click("Listen")
            yield lambda:find("ListenState").Text=="正在安全停止"
            assert nd.backend.busy(base)
            release.set()
            yield lambda:find("ListenState").Text=="监听已暂停"
            assert not nd.backend.busy(base)
            assert not wx.send.called
            with nd.exclusive(base):
                store=nd.backend.Store(base/"state.db",*nd.backend.dpapi())
                with store.tx():
                    store.c.executemany("INSERT INTO jobs(rid,dedup,created,phase) VALUES (?,?,?,?)",
                        [(f"{i:032x}",str(i),int(time.time()*1000)-i*60000,"done") for i in range(100)])
                    store.c.execute("INSERT INTO job_metrics(rid,reply_matched_ms) VALUES (?,?)",
                        (f"{25:032x}",int(time.time()*1000)))
                store.c.close()
            find("NavTasks").RaiseEvent(RoutedEventArgs(Button.ClickEvent))
            jobs=find("Jobs")
            yield lambda:jobs.Items.Count==100
            jobs.SelectedIndex=70
            jobs.ScrollIntoView(jobs.SelectedItem)
            scroll=scroll_host(jobs)
            yield lambda:scroll.VerticalOffset>0
            offset=scroll.VerticalOffset
            selected=jobs.SelectedItem.Rid
            with nd.exclusive(base):
                store=nd.backend.Store(base/"state.db",*nd.backend.dpapi())
                store.c.execute("UPDATE jobs SET phase='wx_unknown' WHERE rid=?",("0"*32,))
                store.c.commit()
                store.c.close()
            shell.RefreshSoon()
            yield lambda:jobs.Items[0].Phase=="wx_unknown"
            assert selected==jobs.SelectedItem.Rid and scroll.VerticalOffset==offset
            print(f"PASS  100 rows, retained selection and scroll offset {offset} DIP after database refresh")
            search=find("JobSearch")
            search.Text="回传未知"
            assert jobs.Items.Count==1 and jobs.SelectedItem.Phase=="wx_unknown"
            assert not find("RetryQueued").IsVisible
            assert find("JobLink").Text=="未保存匹配记录"
            search.Text="00000019"
            assert jobs.Items.Count==1 and jobs.SelectedItem.Rid.endswith("00000019")
            assert find("JobLink").Text=="回信已按任务编号匹配"
            assert "历史类型未知" in find("JobInputKind").Text
            search.Text=""
            assert jobs.Items.Count==100
            print("PASS task search by phase and short ID; unknown retry unavailable")
            find("NavConnect").RaiseEvent(RoutedEventArgs(Button.ClickEvent))
            yield lambda:find("Listen").IsVisible and find("Listen").IsEnabled
            in_poll.clear()
            release.clear()
            click("Listen")
            yield lambda:in_poll.is_set() and find("ListenState").Text=="正在监听"
            shell.Dispatcher.BeginInvoke(System.Action(shell.Close))
            yield dialog
            answer(accept=False)
            yield lambda:not dialog()
            assert not session.cancel.is_set() and nd.backend.busy(base)
            shell.Dispatcher.BeginInvoke(System.Action(shell.Close))
            yield dialog
            answer()
            yield lambda:session.cancel.is_set()
            assert nd.backend.busy(base) and shell.IsVisible
            release.set()

        sequence=script()
        due=time.monotonic()+10
        expected=lambda:True
        timer=DispatcherTimer()
        timer.Interval=System.TimeSpan.FromMilliseconds(140)
        failed=[]
        finished=False
        def advance(*_):
            nonlocal expected,due,finished
            try:
                assert time.monotonic()<due, ("timeout",sequence.gi_frame.f_lineno,session.active,find("ListenState").Text)
                if expected():
                    expected=next(sequence)
                    due=time.monotonic()+15
            except StopIteration:
                timer.Stop()
                finished=True
            except Exception:
                traceback.print_exc()
                timer.Stop()
                failed.append(True)
                release.set()
                session.cancel.set()
                shell.ClearPrompt()
                from System.Windows import Application
                Application.Current.Shutdown()
        timer.Tick+=advance
        timer.Start()
        try:shell.Run(False)
        finally:
            session.cancel.set()
            release.set()
            if session.worker:session.worker.join(4)
        assert finished and not failed and not nd.backend.busy(base)
        print("PASS  first launch, modal cancel, config, hidden password, OWN/QR/PIN/BIND, consent, tray, start/pause, graceful close (no network)")

if __name__=="__main__":verify()
