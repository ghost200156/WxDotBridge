<div align="center">

# WxDotBridge · 微信桥

**在自己的微信里给 Dot 留一句话，回复仍然回到这段私聊。**

Windows 桌面应用　·　Python + WPF　·　无需安装 OpenClaw

[快速开始](#快速开始)　·　[消息如何流转](#消息如何流转)　·　[桌面指南](DESKTOP_GUIDE.md)　·　[版本发布](https://github.com/ghost200156/WxDotBridge/releases)

</div>

---

微信桥适合已经有微信 ClawBot、Gmail 和个人 Dotmail 地址的人。它在自己的电脑上运行：微信收到的文字通过自己的 Gmail 发给 Dot；与原请求匹配的回复再送回本人微信。**这是个人项目，不是微信或 ChatGPT 的官方原生通道。** 默认仍是纯文本；可选实验通道需单独确认。

### 用起来是什么样

| 你想做什么 | 在桌面上看哪里 |
| --- | --- |
| 像聊天一样发消息 | 在「连接设置」确认**自然私聊**后，直接发文字，不必输入 `/dot`。只处理已绑定本人的一对一私聊。 |
| 分清到底卡在哪 | 「消息任务」区分排队、邮件已提交、回复已匹配、微信回传和结果未知；点开某一条查看各阶段耗时。诊断页汇总最近已确认任务的中位耗时，样本不少于 20 条才显示 P95。 |
| 临时断网或换代理 | 「运行诊断」显示 Gmail 连接方式与重试情况。只读请求可以重试；已经提交、但结果不明的消息**不会自动重发**。 |
| 平时不占桌面 | 最小化到 Windows 托盘，点图标可返回。原生 WPF 支持高 DPI 和键盘导航。 |

### 0.11：消息卡在哪里？

在「消息任务」按编号末尾或状态筛选近期记录。还在排队时，可以让**当前监听器**再检查一次；如果邮件已提交或回执未知，就先核对原会话，不要重发。「运行诊断」分开发信、等待回复、回传三段，显示各自的样本数和 P50/P95，也能复制不含聊天正文和账号的报告。临时网络故障持续重试，但授权失效或微信要求暂停时不会擅自恢复。

## 快速开始

**只想先试界面？** 以下步骤不要求输入微信或邮箱凭据。准备 Windows x64、Python 3.13 x64 和 .NET 10 SDK（含桌面运行时），用 PowerShell 运行：

```powershell
git clone https://github.com/ghost200156/WxDotBridge.git
cd WxDotBridge
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
dotnet publish .\Desktop\WxDotBridge.csproj -c Release -o .\app
.\WPF_DEMO.cmd
```

**准备连接时**，退出示例，双击 `DESKTOP.cmd`，在「连接设置」依次配置本人 Gmail、Dotmail 地址和微信绑定，再明确启用转发。详见[应用专用密码](APP_PASSWORD_SETUP.md)或 [Google OAuth 设置](GOOGLE_SETUP.md)。不要把密码、二维码或会话凭据粘贴到聊天、Issue 或代码中。

**可选：登录 Windows 后启动。** 在 `shell:startup` 中为安装目录的 `DESKTOP.cmd` 创建快捷方式；希望启动时恢复监听，可在目标后追加 `--start-listener`。此参数不会跳过首次授权。无需管理员权限，移除快捷方式即可关闭自启。请只保留一个启用监听的安装目录。

## 消息如何流转

```mermaid
flowchart LR
    W[本人微信私聊] -->|ClawBot 文字| Q[Windows 本地队列]
    Q -->|Gmail 提交| D[个人 Dotmail]
    D -->|匹配原请求的邮件回复| Q
    Q -->|按段发送并记录回执| W
```

“邮件已提交”不等于 Dot 已开始执行；“微信服务已确认”也不等于手机已读。遇到结果未知，先在 Gmail 或微信里核对。长回复会按字节边界分段；没有明确回执时停止发送后续段，不用猜测补发。

## 更新、回退与数据

在「运行诊断 → 版本更新」里检查。新版本来自本仓库的**正式 Release**，不是每次推送到 `main` 的代码。默认不自动安装；可以只同意一次，或主动开启自动更新。

- 下载后验证固定仓库身份、GitHub 提供的 SHA-256 摘要和发布者 Ed25519 签名。不需要提供 GitHub token。
- 新版先放在独立代码目录；下次打开桌面、没有其他监听实例且无待处理任务时，才尝试切换。离线、校验失败或测试加载失败，都继续用旧版。
- 只切换桌面程序，不覆盖 `private-state`、消息数据库、游标或授权。回退及维护见[版本维护指南](UPDATE.md)。
- **旧版不会凭空获得更新器。** 从 v0.8 首次采用新版本前，需要手动安排一次停机切换；下载 Release 资产覆盖运行目录不是安装方法。

## 边界

- 默认只转发**纯文本**。群聊、引用、转发、附件未经明确授权均不处理。
- 可选的主动通知与双向附件已实现受控协议路径并通过合成端到端测试，真实微信账号和 Dotmail 服务尚需本人测试。详情见 [可选通道指南](OPTIONAL_CHANNELS.md)。
- 附件输入限定一件 PNG/JPEG/PDF、2 MiB；输出限定匹配回信中的一件 PNG/JPEG/PDF、128 KiB，作为微信文件发送。语音仅已有的服务端转写，不下载或生成音频。
- 不是云服务。电脑休眠、微信回传窗口过期、Gmail 或微信不可达都会影响送达。
- 登录材料使用当前 Windows 用户的 DPAPI 保护；这不表示整个数据库已整库加密。运行状态、日志、构建产物与测试截图不进入 Git。

## 可选通道（v0.10）

| 能力 | 当前实现 | 默认 |
| --- | --- | --- |
| 任务、岗位、面试主动通知 | 专用主题 + Gmail 鉴权 + 近期本人会话；超时留在邮箱 | 关 |
| 微信图片、PDF → Dot | 官方 CDN 下载、AES 解密、内存校验、固定邮件收件人 | 关 |
| Dot 文字 + 附件 → 微信 | 先确认正文回传，再尝试单件文件；未明确 ACK 不重发 | 关 |
| 语音 | 微信提供文字转写时才转发，明确标注未校对 | 随附件开关 |

已有的普通邮件、提醒任务与普通微信聊天均不被自动修改。

## 开发与验证

```powershell
.\.venv\Scripts\python.exe -B -X utf8 -m unittest discover -q
.\DESKTOP.cmd --smoke-test
.\.venv\Scripts\python.exe -B -E -X utf8 .\verify_wpf.py
```

这些检查使用临时数据库、合成消息和模拟网络，不等于真实手机到达率测试。WPF 烟雾测试会在本地生成示例界面截图，勿提交个人截图。

| 目录 / 文件 | 负责什么 |
| --- | --- |
| `Desktop/`、`native_desktop.py` | 原生桌面、托盘、DPI 与操作反馈 |
| `core.py`、`relay_runtime.py` | 任务状态、去重、退避与调度 |
| `weixin.py`、`appmail.py`、`mail.py` | 微信与邮件传输、请求与回复匹配 |
| `desktop_boot.py`、`update_engine.py` | 稳定启动入口、签名验证与版本切换 |

界面布局参考了 [Files](https://files.community/) 和 [WPF UI](https://github.com/lepoco/wpfui)，不依赖这两个库。仓库可公开阅读；未指定项目许可证，不代表已授予任意再分发许可。
