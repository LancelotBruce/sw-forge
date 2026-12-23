# ForgeDock GitHub 身份登录流程（Device Flow）

> 适用范围：ForgeDock「设置与关于 → GitHub 身份登录」。
> 当前只负责确认 GitHub 账号身份；开发者模式的口令/白名单门禁后续再接入。

## 为什么采用 Device Flow

ForgeDock 是本地桌面程序，不依赖自建服务，也不保存 `client_secret`。在这两个前提下，GitHub OAuth Device Flow 已经是最短流程：

- 客户端只需要公开的 `client_id`，不需要把 `client_secret` 放进客户端；
- 不需要额外起本地 HTTP 回调服务；
- 浏览器里的「确认账号 → 输入设备码 → 授权」是 GitHub 强制的安全确认，无法跳过；
- 想改成真正的“一键登录”，只能加服务端 OAuth 回调并把 `client_secret` 放到服务端，会增加部署和维护成本。当前不做。

## 一、一次性准备 OAuth App

1. 打开 GitHub：`Settings → Developer settings → OAuth Apps → New OAuth App`。
2. 填写：
   - Application name：`ForgeDock`
   - Homepage URL：项目仓库地址，例如 `https://github.com/LancelotBruce/sw-forge`
   - Authorization callback URL：`http://127.0.0.1/`
3. 勾选 **Enable Device Flow**。
4. 建议取消勾选 **Expire user access tokens**；否则 token 到期后需要重新登录。
5. 创建后复制 **Client ID**。Client ID 是公开信息，不是密码；不要生成或填写 `client_secret`。

在 ForgeDock 中配置 Client ID，任选一种方式：

- 设置页点「配置 Client ID」粘贴并保存（写入工作目录 `forge-dock-ui.json` 的 `githubClientId`）；
- 设置环境变量 `SW_FORGE_GITHUB_CLIENT_ID`；
- 在 `config.json` 写入 `github_client_id` 或 `githubClientId`。

## 二、每次登录流程

1. 打开 ForgeDock「设置与关于 → GitHub 身份登录」，点击「GitHub 登录」。
2. ForgeDock 向 `https://github.com/login/device/code` 申请设备码，显示 8 位设备码（形如 `XXXX-XXXX`），并自动打开 `https://github.com/login/device`。
3. 浏览器中：
   - 已登录 GitHub 时，点「Continue as <你的账号>」；
   - 输入 ForgeDock 显示的设备码；
   - 点击授权按钮，确认授权给 `ForgeDock`。
4. ForgeDock 每 5 秒轮询一次 `https://github.com/login/oauth/access_token`；等待期间会显示「等待 GitHub 授权确认」。
5. 授权成功后，ForgeDock 调用 `https://api.github.com/user` 读取账号信息并写入本地缓存；登录卡片显示：已登录、GitHub 用户名、用户 ID、授权范围（默认 `read:user read:org`）。

## 三、本地保存与后续行为

- `forge-dock-github.json`（工作目录下）保存：用户公开资料、授权范围、登录时间、`tokenDpapi`；
- token 使用 Windows DPAPI 加密，不保存 GitHub 密码，也不保存 `client_secret`；
- 启动时直接读取本地缓存，不主动联网；
- 点击「校验登录」会向 GitHub 校验当前身份：
  - 网络失败：保留本地缓存身份，界面继续显示已登录；
  - 401/403：清除不可用的 token，保留已缓存身份，并提示重新登录；
- 「退出登录」会删除本机 `forge-dock-github.json` 缓存。

## 四、异常状态

- `authorization_pending`：继续等待用户在浏览器确认；
- `slow_down`：自动放慢轮询间隔，每次增加 5 秒；
- `expired_token` / 设备码过期：提示重新获取设备码；
- `access_denied`：用户在 GitHub 拒绝了授权；
- 网络波动：自动重试，连续 4 次失败后结束本次登录并提示错误。

## 五、边界

- 这是身份登录，不是强 DRM；本地 Python 程序仍可能被改代码绕过；
- 不替代开发者模式的开发者口令/白名单门禁；
- 不处理 GitHub 组织权限、仓库写权限或 GitHub API 业务调用，只读取用户身份与组织只读信息。