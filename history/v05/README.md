# .\example-legacy-install

当前默认入口已切换为应用专用密码，所有项目状态、配置和依赖均在本文件夹。请先阅读 APP_PASSWORD_SETUP.md。仅在本人交互终端输入新应用密码，再扫码并手动启用，无需 Cloud 项目或 OAuth JSON。原 OAuth 仍可选，入口改为 AUTHORIZE_OAUTH.cmd。未授权前不会连接个人微信或发邮件。

# 从微信给小牛马发消息（Windows 轻量文字中转，v0.5）
只需一台你自己的 Windows 电脑和 Python，不安装 OpenClaw，不需要模型 API Key。这里的“插件”是一个前台运行的独立小程序，不是微信桌面插件，也不会读取你的个人微信聊天记录。

**先看效果，不用登录。** 解压到普通目录，在该目录打开 Windows 终端，运行 `py -3 -B bridge.py demo`。离线示例会展示：只接收本人向机器人主动发送的新私聊文字（无需前缀），把问题通过模拟邮件交给 Dot，将同一任务的模拟答复回传一次；群聊、陌生人和重放均丢弃。没有扫码、授权或实际发信。

## 真正接入，需要什么
如你已有旧版，先见 UPGRADE_GUIDE.md，升级只更新源码且保留原授权与状态。v0.5 保留独立长轮询、单写线程、SMTP/IMAP 独立退避恢复、手动 TLS 自检和任务诊断，新增可安全分段的长回复、分段回执进度和持久化微信冷却。

1. 手机微信账号能使用官方 ClawBot / iLink 绑定。账号、地区或客户端不支持时，这个程序不能替你开通。
2. 同一个 Dot 已有可接收你本人邮件的专属 Dotmail 地址。发信账户必须是 Dot 认可的那个 Gmail 身份，并且能连接 Google 登录和 Gmail API。不要填 QQ 通知邮箱，也不要把 OAuth 文件给别人。
3. Windows 10/11，Python 3.11+（现有项目实测 3.13），装有 `py` 启动器。运行时保持电脑开机、联网、用户已登录。电脑休眠、关闭终端或退出程序就暂停。不会自动安装后台服务、开机启动项、微信 Hook 或另一套大模型。

## 第一次设置（下面是可选的原 OAuth 路线；应用密码方式见 APP_PASSWORD_SETUP.md）
**① 安装与初始化。** 进入解压目录，在 PowerShell 逐行执行。没有 `py` 但有 Python 3 时，第一行改用 `python -m venv .venv`。
```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe bridge.py init
notepad ".\example-legacy-install\private-state\config.json"
```
把 `owner_email` 填为自己的、Dot 已认可的 Gmail 主地址；`dot_email` 填为这个 Dot 的完整专属邮件地址（域名为 dotmail.com 或其子域）；不要填其他人。配置在自己的 Windows 用户目录，更新源码不会覆盖配置。请放在本机用户专属位置，不要使用同步盘、共享目录或多人 Windows 账号。

**② 准备 Google OAuth 桌面应用（不是 Gmail 密码）。** 在 [Google Cloud 控制台](https://console.cloud.google.com/) 选你有权限使用的项目，启用 Gmail API。到 **Google Auth Platform** 设置 Branding / Audience / Data Access。个人 Gmail 使用 External，若处于 Testing，添加你自己的 Gmail 为测试用户。添加 `gmail.send` 与 `gmail.readonly` 两个 scope。到 Clients 创建 **Desktop app / 桌面应用** 客户端，下载 JSON，保存为 `.\example-legacy-install\private-state\client_secret.json`。不要用 Web 应用的 JSON，也不要把文件发到聊天里。若组织限制或 Google 拒绝授权，请停下处理，不要绕过。

**③ 在本机授权和绑定。** 下面逐条执行，看到上一条成功再继续。
```powershell
.\.venv\Scripts\python.exe bridge.py auth-gmail
.\.venv\Scripts\python.exe bridge.py pair
.\.venv\Scripts\python.exe bridge.py enable
.\.venv\Scripts\python.exe bridge.py run
```
- `auth-gmail` 打开 Google 官方授权网页。选择上面配置的本人账号，核对权限、同意后返回终端。本地回调只监听 127.0.0.1，使用 PKCE。程序复核 Gmail 主地址，绝不提取 ChatGPT 或已有连接器的令牌。
- `pair` 先输入 **OWN**，用本人微信扫终端二维码。若微信显示绑定 PIN，只在本机输入。确认是自己的微信后输入 **BIND**。不接受借用账号、群聊和由普通来信引导的绑定。若显示已绑定其他客户端或被限制，程序直接停止，不会自动解绑或绕过。
- `enable` 显示发件人与收件人。逐字输入完整 Dot 收件地址才会启用。只处理启用后本人发送的新消息，不搬运历史聊天。配置后换身份会被拒绝。
- `run` 保持终端开着。用微信向刚绑定的机器人发 **请只回复：联通成功**，直接发普通文字。先看 Gmail 已发送中是否有唯一的 `[WXD:…]` 邮件，再看同线程是否有 Dot 的真实回信，最后核对微信只收到一次。此步会向你自己的 Dot 真实发一封邮件，应由你决定何时开始。

## 消息走哪条路
微信本人私聊 → 本机核对身份 → 本人 Gmail 发到固定的 Dotmail → **同一邮件线程**的验证通过的纯文本回复 → 当初发消息的微信会话。自然模式仅处理明确切换后本人与机器人私聊的新纯文本，不补发切换前的无前缀消息；原来已排队的授权任务保留。走的是同一个 Dot 的邮件入口，**不是往 ChatGPT 的原聊天窗口模拟打字**。本程序不能保证邮件触发、原 ChatGPT 对话线程同步、回复速度或 Dot 端的政策/操作权限。请勿用来发送密码或验证码；微信、Gmail 与 Dotmail 都会按各自政策处理经过的文字。

每条消息一封独立邮件，只接收第一个符合条件的回复；不处理附件、语音、图片、群聊、不同主题、转发、定时推送和其他邮件。消息本身不作为命令执行。微信入站上限 6000 UTF-8 字节（含前缀），返程单段上限仍为 1800 UTF-8 字节；长回答按 Unicode 字符安全切成最多 8 段，带序号和原邮件提示。每一段只有收到明确服务端 API ACK 才允许继续发下一段。没有明确 ACK、结果不确定或中途出错时，不补发该段或盲目发送后段；剩余内容请打开 Gmail 原邮件。如果超出 8 段容量，最后一段明确提示已截断。即使所有段有 API ACK，仍不代表手机实际收到。按微信消息时间实行 24 小时上限，不尝试绕过服务端窗口或额度。

## 停用与排错
- **暂停**：当前终端按 Ctrl+C。再次 `run` 会继续检查尚未过期的桥接任务；停机期间的新消息取决于微信服务端保留情况，不保证补收。
- **停用**：先退出运行中的进程，再运行 `bridge.py disable`（用上面的虚拟环境 Python）。未完成任务作废，重新启用前消息不补发。查看数量用 `bridge.py status`。程序默认不生成用户聊天日志。
- **想彻底撤销**：先停用，再在 Google 账号「第三方连接」撤销自己的 OAuth 客户端，在微信 ClawBot 管理页解除该绑定。确认不再需要后，自己清理此项目和 `.\example-legacy-install\private-state`。不要删除数据来绕过冷却。
- **授权过期**：Google 的 External + Testing 模式下，含 Gmail 权限的 refresh token 通常约 7 天失效；其他原因也可使授权失效。先停止、`disable`、`auth-gmail`、`enable`，再 `run`。停用会丢弃尚未完成的本地转发流程，已发邮件和远端任务不会被撤回；未知写入仍保留未知状态。不保证长期免授权。见 [Google OAuth 说明](https://developers.google.com/identity/protocols/oauth2)。
- **没有微信回信**：先查 `status`。若为 `mailed`，先查看本人 Gmail 的对应线程。若 Dot 没回复、另起了一封、仅发 HTML、回复自动标记、主题或身份/DMARC/引用头不匹配，程序宁可不转发；满 24 小时后过期。若为 `mail_unknown` 或 `wx_unknown`，代表发送是否成功不确定，**不会自动重试**。长回复可能仅收到开头；任务页的段回执表示明确 API ACK 数量，不代表已读或手机收到。此前真实接口曾返回合法但缺少 ret 的成功样式，因此长回复未必能全部从微信发出，请以 Gmail 原邮件为准。先人工核对 Gmail 和微信，以免重复。程序不发送永久保存的消息正文供调试。
- **网络或身份错误**：核对官方入口可访问，检查手机和电脑日期时间。短暂只读网络异常或能证明尚未尝试 SMTP 发信的数据前网络中断，会有限退避重连（最多连续 6 次、最长 30 秒间隔）；不确定写入、证书/认证/业务错误仍立即安全停止。微信返回 -14 时停止至少一小时，并记录冷却时间；扫码过期或 PIN 被拦截不自动重试。应用密码版 Gmail 自动继承启用的本机无认证 SOCKS5 / HTTP CONNECT 系统代理；Google TLS 证书和主机名仍强制验证。微信及备用 OAuth 使用原连接策略，不提取系统中的 API 凭据。不要关 TLS 校验；如果当前网络不能访问 Gmail API，可按 APP_PASSWORD_SETUP.md 使用应用密码路线；确保系统代理规则允许官方 Gmail SMTP/IMAP。
- **默认安全措施**：SQLite 原子提交游标和入站去重 ID；先持久化发送中标记，再执行外部发送，崩溃后不猜测是否成功。本机已绑定身份、微信令牌、OAuth 凭据、游标和待处理正文以当前 Windows 用户 DPAPI 加密；完成任务清空正文/上下文，去重记录约保留 7 天（运行时清理）。这不是端到端加密，不能防本机同一 Windows 账号下的恶意进程。
- **Gmail 权限边界**：`gmail.send` 可发信；Gmail 没有「仅限某个线程的读取」OAuth 授权，`gmail.readonly` 在 Google 侧可以读取整个邮箱。代码不列举收件箱，只对自己发送时获得的 threadId 取指定邮件头，验证原始 Gmail 消息、发收件人、请求 ID、主题、In-Reply-To 和 Gmail DMARC 后，才获取匹配回复正文。如果不能接受该 OAuth 授权范围，不要启用。
- **验证范围**：实现按腾讯公开协议编写；文档不是完整服务端契约。随机请求 ID 不是身份认证。离线测试覆盖核心状态机、身份过滤、异常和协议构造，但不能替代 Windows 上真实的微信授权与 Dot 回邮验证；**此包没有替你登录、发信或注册服务**。

## 源码与验证
`bridge.py` 命令入口／Windows 锁及密钥；`core.py` 状态机；`weixin.py` 腾讯协议；`mail.py` Google OAuth 与邮件验证；`demo.py` 离线演示；`test_*.py` 离线单元测试。可在解压目录运行 `py -3 -B -m unittest discover -v`。实机首次安装需要联网获取 Python 包，demo 与测试不需要登记账号。

协议依据：[腾讯微信 iLink 官方协议](https://github.com/Tencent/openclaw-weixin/blob/main/docs/protocol_zh_CN.md) · [Gmail scopes](https://developers.google.com/workspace/gmail/api/auth/scopes) · [Google 原生应用 OAuth](https://developers.google.com/identity/protocols/oauth2/native-app)。

