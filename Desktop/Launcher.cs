using System;
using System.Diagnostics;
using System.IO;
using System.Windows;

namespace WxDotBridge;

static class Launcher
{
    [STAThread]
    static int Main(string[] args)
    {
        string root = Path.GetFullPath(Path.Combine(AppContext.BaseDirectory, ".."));
        var start = new ProcessStartInfo(Path.Combine(root, @".venv\Scripts\pythonw.exe"))
        {
            WorkingDirectory = root, UseShellExecute = false
        };
        start.ArgumentList.Add("-E");
        start.ArgumentList.Add("-B");
        start.ArgumentList.Add(Path.Combine(root, "native_desktop.py"));
        foreach (var arg in args)
        {
            if (arg is not ("--demo" or "--start-listener" or "--enable-natural-chat")) return 2;
            start.ArgumentList.Add(arg);
        }
        try
        {
            if (!File.Exists(start.ArgumentList[2])) throw new FileNotFoundException();
            Process.Start(start)?.Dispose();
            return 0;
        }
        catch
        {
            MessageBox.Show("请从完整的微信桥目录运行，并先按 README.md 准备本地环境。", "微信桥");
            return 1;
        }
    }
}
