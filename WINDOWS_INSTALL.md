# Windows 新用户安装

从正式 GitHub Release 下载 WxDotBridge-Windows-x64.zip 并完整解压。安装包包含预编译桌面和本地 Python wheels，不必下载 SDK 或在安装时联网，但不是自包含 EXE：需要先安装官方 Python 3.13 x64（含 py 启动器）及 .NET Desktop Runtime 10 x64。

- Python：https://www.python.org/downloads/
- .NET：https://dotnet.microsoft.com/download/dotnet/10.0 （选择 Windows Desktop Runtime x64，不需要 SDK）

双击 INSTALL.cmd，指定一个尚不存在的新目录，或使用默认的当前用户 LocalAppData\WxDotBridge。可选 D 盘新目录。安装不覆盖旧目录、不修改启动项、不复制旧授权、不会启动监听。成功后双击安装目录中的 DESKTOP.cmd。WPF_DEMO.cmd 不需要授权，仅演示。包含本机安装与运行所需的依赖 wheel，依赖原有许可文本保留在各 wheel 中。

校验：与 Release 公布的 SHA256 对照核对完整 ZIP。安装时会按哈希检查文件及本地依赖，核对运行文件内嵌原发布签名。请只从可信发行页下载；这是新安装包，不是旧版更新 ZIP，已有用户使用应用内签名升级，不运行此安装程序。

如果 INSTALL.cmd 显示缺少依赖，先安装官方运行时再重试。如果安装被中断，新目录有未完成标记且不会启动；确认后自行删除该新目录，或另选空路径。不要删除原有使用中的安装目录。默认安装不会建立系统服务或更改代理。

启用连接前，阅读 [桌面指南](DESKTOP_GUIDE.md)，准备自己的 Gmail、Dotmail 和微信绑定。实际连接授权、可选通道和转发启用仍需要本人操作。
