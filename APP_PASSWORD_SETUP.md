# 微信中转：应用专用密码版（当前推荐入口）
不需要 Google Cloud 项目、OAuth JSON 或购买任何产品。Google 官方更推荐 OAuth；如果你希望用应用密码这条较简单的路线，先了解：应用密码能让邮件客户端以你的 Gmail 身份连接 SMTP 和 IMAP，对账户拥有较广的邮件访问权限。这里的程序本身只向固定的 Dot 邮箱发送、只读验证本任务回复，不读取其他邮件正文、不改已读状态、不删邮件。

## 1. 生成自己的应用密码
打开 Google 官方 [应用专用密码](https://myaccount.google.com/apppasswords)。
- 使用自己已配置的 Gmail 账户；必须已开启两步验证。建立仅供本应用使用的一组新密码，名字填 WxDotBridge。
- 如果此前有一组密码已通过聊天、截图、邮件或其他途径暴露，必须先撤销那组，再生成新的。
- 应用专用密码是 16 个字符；Google 显示的分组空格可保留，程序会去掉。不是常规 Google 登录密码，也不是手机验证码。
- 密码只留在自己 Windows 电脑上，不要发送给小牛马或其他人。
- 如果该 Google 账号没有应用密码功能（例如管理员政策、仅安全密钥、Advanced Protection 等限制），不要关闭任何帐号防护以绕过；可改用原 OAuth 入口，或停止接入。参考 [Google 官方说明](https://support.google.com/accounts/answer/185833)。

## 2. 本地输入、本人扫码
在本目录的「连接设置」中选择「授权 Gmail」，或用命令行入口 **AUTHORIZE.cmd**。
1. 终端显示固定的 Gmail 发件人和 Dot 收件人，请核对。
2. 在 `App Password (hidden; press Enter)` 提示处，把刚生成的密码在自己的终端输入或粘贴，输入不会回显。回车后程序通过 Google 官方 TLS SMTP/IMAP 服务核对凭据；这一步不发邮件、不查聊天内容。只有通过验证才以当前 Windows 用户 DPAPI 加密保存在 D 盘 private-state 状态库。不要将密码作为命令参数、文件、网盘备份或聊天消息。
3. 按提示输入 OWN，拿本人微信扫终端二维码。如果微信显示 PIN，只在自己电脑内输入；再输入 BIND。
4. 最后逐字输入终端显示的 Dot 收件地址，确认将本人机器人私聊的新纯文本转给固定 Dot，不需要前缀；历史消息不补发。此时仍未启动持续监听。

## 3. 开始与停止
准备好后双击 **START.cmd**。在已绑定的微信机器人私聊发送 **请只回复：联通成功**（直接发普通文字，无需前缀）。首次真实闭环需要 Gmail、腾讯微信官方协议和 Dot 邮件入口都工作；离线测试通过不等于实际回信已验证。
按 Ctrl+C 停止；彻底停用先退出程序，再从项目终端执行：
```powershell
.\.venv\Scripts\python.exe bridge.py disable
```
如果以后应用密码被撤销或失效：到 Google 账号页面撤销旧密码、生成新的，在本机 disable 后重新运行：
```powershell
.\.venv\Scripts\python.exe bridge.py auth-app-password
.\.venv\Scripts\python.exe bridge.py enable
```
通常不必重新扫码已经有效的已绑定微信。然后按需要启动 START.cmd。Google 密码修改等情况也可能造成应用密码失效；不关闭两步验证，不自动尝试旧密码或其他帐号。

## 安全边界与排查
- 固定官方 Gmail `smtp.gmail.com:465` 和 `imap.gmail.com:993`，TLS 验证证书与主机名；默认继承 Windows 或环境已启用的本机代理：优先无认证 SOCKS5，亦支持无认证 HTTP CONNECT。未配置代理或命中系统绕过规则时使用 TLS 直连。不接受非本机代理、代理用户名密码或降低 TLS 安全性。代理软件应保持运行。
- 只读打开 INBOX，仅搜索本程序成功发送的独立请求 ID、固定 Dot 发件人、同一封请求的 Message-ID 引用。邮件搜索是预筛；正文下载前还严格核验实际发件人、收件人、主题、引用、Gmail 的接收链及 dmarc=pass 对齐域名，正文下载后再次核验。IMAP 不改邮件状态。
- 若邮件来自其他人、不是原来的邮件回复、无法验证身份、被标记自动回复、内容超限或没有纯文本回复，会拒绝中转；可在自己的 Gmail 查看结果。
- 外发成功状态不确定时不自动补发，避免重复；仍保留 SQLite 去重、本人微信绑定、24 小时窗口和冷却。
- 此版本比 OAuth 的细粒度权限更宽。若你不接受应用专用密码的权限，双击 **AUTHORIZE_OAUTH.cmd** 走原有 OAuth 流程，详见 GOOGLE_SETUP.md；不要同时授权两套或公开凭据。
- 完全不用后到 Google 官方应用密码页面撤销密码，并按 README.md 停用本程序。DPAPI 不防同一 Windows 登录账户下有权限的恶意进程。
