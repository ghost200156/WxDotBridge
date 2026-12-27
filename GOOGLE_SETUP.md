# 给自己的微信中转接 Gmail：约 5 个页面
这是备选 OAuth 路线。已选择应用密码时，不需要按本页建项目，请使用 APP_PASSWORD_SETUP.md 和 AUTHORIZE.cmd。只在自己的 Google 账号和项目里操作。一共要做一件事：创建 **桌面应用** 的 OAuth 客户端，让本机程序通过 Google 登录页，向你本人申请授权。普通 Gmail 无需为此购买产品或开通付费套餐；不选试用、不关联账单、不为项目开放额外 API。若出现需要付费或接受新条款的页面，请先停下核对，不要为了完成中转盲目同意。

## 在浏览器做
1. 登录 [Google Cloud Console](https://console.cloud.google.com/)。顶部项目选择器选**自己的专用项目**，或点「新建项目」取名 `WxDotBridge`，再切到该项目。不要用雇主或学校的共享项目。
2. 在这个项目打开 [Gmail API](https://console.cloud.google.com/apis/library/gmail.googleapis.com)，点击「启用」。不是为整个邮箱开启转发规则，不需要另建服务账号或 API Key。
3. 打开 [Google Auth Platform](https://console.cloud.google.com/auth/overview)。如果看到「开始使用」，在 Branding 填一个你能认出来的应用名（如「我的微信中转」）、自己的支持和联系邮箱；在 [Audience/目标对象](https://console.cloud.google.com/auth/audience) 中，个人 Gmail 选 **External/外部**，保持 **Testing/测试**，把你自己的 Gmail 加为测试用户。不发布给公众，不加陌生测试者。若组织策略不允许创建/授权，不要绕过。
4. 在 [Data Access/数据访问权限](https://console.cloud.google.com/auth/scopes) 中添加 **gmail.send**（发信）和 **gmail.readonly**（只读邮箱）。不要加 `gmail.modify`、全邮箱控制或 Drive 权限。Google 不能把 OAuth 的只读权限限制到某一封邮件：授权范围本身是整个邮箱，而本程序仅查看自己创建的中转线程。这是你决定要不要同意的关键。
5. 在 [Clients/客户端](https://console.cloud.google.com/auth/clients) 点击「创建客户端」，**应用类型一定选 Desktop app/桌面应用**。命名后下载客户端 JSON。把下载的文件直接另存或复制为：
```
.\private-state\client_secret.json
```
Windows 若隐藏扩展名，注意不要保存成 `client_secret.json.json`。文件留在自己电脑里，不要贴进聊天或邮件，也不用提供 Gmail 密码、验证码、refresh token。

## 回到 D 盘：你亲自授权，程序不会自行同意
- 在「连接设置」中选择 **OAuth**，或双击本目录的 **AUTHORIZE_OAUTH.cmd**。请在 Google 授权页核对本人的项目、Gmail 和申请的权限。登录密码和登录验证只在 Google 官方页面输入。
- 继续按终端提示绑定微信：输入 **OWN**，本人微信扫描本机终端二维码；如果微信要求绑定 PIN，只在本机按提示操作，再输入 **BIND**。最后核对固定 Dot 收件地址，手动键入才会启用。
- 想开始转发时再双击 **START.cmd**，从微信给机器人发 **请只回复：联通成功**（直接发普通文字，无需前缀）。这是第一条真实测试消息，会给本人 Dot 发真实邮件。没启动前不会转发。
- **授权不是永久的。** External + Testing 下包含 Gmail 权限的 refresh token 通常 7 天过期。想继续使用时按 README 的「授权过期」步骤重新授权；不必为绕过 7 天限制而随意公开发布或开放更多权限。弹出异常授权、组织审批或要付费的提示时停下，不要把令牌发给任何人。[Google 官方说明](https://developers.google.com/identity/protocols/oauth2#expiration)
