# 微信桥 · 小牛马 v0.8

Windows 独立测试版，基于 v0.5 完整源码。这个目录和正式安装彼此独立。不要把本包解压到原来的运行目录，也不要迁移历史状态、授权或会话。

## 打开

| 想做的事 | 双击 | 行为 |
| --- | --- | --- |
| 先看看界面和操作 | `WPF_DEMO.cmd` | 用内存里的示例任务演示筛选、暂停、取消、诊断。不会读取真实连接或访问网络。 |
| 打开完整应用 | `DESKTOP.cmd` 或 `app\WxDotBridge.exe` | 读取本目录的本机状态。全新安装显示「等待连接」，默认不授权、不监听。 |
| 查看本地环境 | `CHECK_LOCAL.cmd` | 默认只检查运行环境和代理类型。 |

原 v0.5 的命令行入口仍可用。使用同一账号前请确认原窗口已安全暂停。两个安装目录各自持有实例锁，无法互相阻止同一账号重复监听。已有正式窗口时，建议在这里使用离线示例。

操作、回执含义和恢复方式见 [桌面使用说明](DESKTOP_GUIDE.md)。旧版材料保留在 `history/v05`，不适用于安装本版。这个目录不提供一键覆盖正式安装的入口。

## 从分发包在新目录运行

本机开发目录已有独立虚拟环境和编译好的应用。分发包包含 `app` 和全部编译源码，不随包复制 Python 虚拟环境。重新解压到普通本机目录后，准备 Windows x64、Python 3.13 x64 和 .NET 10 Desktop Runtime。在解压后的项目根目录执行以下 PowerShell 命令。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\WPF_DEMO.cmd
```

重新编译 WPF 需要 .NET 10 SDK。PowerShell 在项目根目录运行以下命令。

```powershell
dotnet publish .\Desktop\WxDotBridge.csproj -c Release -o .\app
.\.venv\Scripts\python.exe -B -X utf8 -m unittest discover -v
.\DESKTOP.cmd --smoke-test
.\.venv\Scripts\python.exe -B -E -X utf8 .\verify_wpf.py
```

`--smoke-test` 使用离线示例，生成四页大窗口和紧凑窗口的 WPF 渲染图。最后一项使用临时数据库、合成内容和被替换的服务端点，检查真实控件与后端协作。两项验收的渲染结果写入当前工作目录的 `wpf-audit`，请勿把个人截图存到这个目录里。

## 源码与设计

- `native_desktop.py` 使用 Python.NET 在同一 Windows 进程中加载 WPF。界面从后台读取脱敏摘要。所有真实动作都通过单个工作线程调用 v0.5 的控制器。主窗口和本机授权弹窗都用 WPF，登录信息不会发给另一个桌面进程。
- `Desktop/Shell.xaml`、`Theme.xaml` 和 `Scenery.xaml` 定义页面、原生控件样式、矢量图标和原创桥景。[Files](https://files.community/) 的双栏交互启发了任务与详情布局，[WPF UI](https://github.com/lepoco/wpfui) 提供了响应式导航参考。项目不依赖这两个库。
- WPF 入口设置 [Per-Monitor V2](https://learn.microsoft.com/en-us/windows/win32/hidpi/high-dpi-desktop-application-development-on-windows)，宿主在创建窗口前设置 DPI 上下文。字体按设备像素排版，图标主要用 Path 绘制。应用和通知区域图标使用多尺寸 ICO。窗口可缩放，Ctrl + 1 至 4 切页，F1 打开帮助，F5 刷新。
- `desktop_backend.py` 增加冷却时间只读摘要，`bridge.py` 复用地址校验，`task_metrics.py` 增加与总览一致的筛选。队列核心、微信协议、邮件传输、分段和退避逻辑沿用 v0.5。历史 Tk 入口 `desktop.py` 仅保留作兼容和回归测试。
