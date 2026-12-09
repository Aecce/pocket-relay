# Pocket Relay

面向 iOS 15 的非官方原生 Codex 遥控器原型。不隶属于 OpenAI。

当前分支是**局域网直连原型**：支持 Windows 连通性探测、加密配对、固定模拟任务的断线恢复，以及只读会话样例。它不会登录 ChatGPT、控制真实 Codex、传输代码或用户文件，也不支持外网接入。iPod 真机与 Windows 同 Wi-Fi 仍待验证。

| 想验证什么 | App 入口 | Windows 默认端口 |
| --- | --- | --- |
| 两台设备能否在同一 Wi-Fi 互通 | Wi-Fi 直连 | 48081，明文探测，不输入凭据 |
| 配对、模拟任务、断线后补进度 | 加密任务演示 | 48082，先核对指纹再配对 |

Windows 可在同一条 GitHub Actions 运行的 Artifacts 中下载 `PocketRelay-Windows-bridge`，iOS 包是 `PocketRelay-unsigned`。Windows 工件里面还有一层 ZIP，解压到看到 `bridge` 目录后，在那里打开 PowerShell。它只包含桥接脚本、说明和许可证，不含 Python、OpenSSL、证书或本地任务状态；也不是安装程序。首次测试要取同一次运行产出的两份文件。

首次试机建议先跑 48081，把网络权限或防火墙问题和配对问题分开。直连探测通过后可停掉它，再单独启动 48082；加密演示不依赖 48081。

## 试一下 Wi-Fi 直连

1. 在 Windows 上准备 Python 3.10 或以上（无需安装 Python 包）。打开包含本仓库文件的目录，在 PowerShell 中运行 `ipconfig`，找到当前 Wi-Fi 网卡的 IPv4 地址。
2. 运行下面的命令，把示例地址换成上一步找到的地址。看到 `READY` 后留着窗口。不要把 48081 转发到公网，不要关闭防火墙；若防火墙阻挡，仅在可信的 Windows 专用网络上允许本地子网访问这个端口。
3. iPod 和电脑连同一个可信 Wi-Fi。在 Pocket Relay 选「Wi-Fi 直连」，输入 `READY` 上的地址和端口，允许 iOS 提示的本地网络权限，再按「连接测试」。预期看到「已收到 Windows 端测试回执」。完成后在 Win 窗口按 Ctrl+C 停止服务。

```powershell
py -3 bridge/pocket_relay.py --bind 192.168.1.10
```

局域网地址仅限常见私有 IPv4（10/8、172.16/12、192.168/16）。省略 `--bind` 时只在本机回环监听，iPod 连不到。访客网络可能禁止设备互访。若拒绝过本地网络权限，可去 iOS「设置 → 隐私 → 本地网络」重新允许。

## 保存多台主机与 SSH Linux 测试

- 在 App 里选择 Windows 或 SSH Linux，填写 Windows 小程序的 IP 和端口，再填写名称并保存。记录仅保存在这台 iOS 设备上，不存密码、密钥或 SSH 凭据。选择保存项只填写连接信息，不自动联网。
- 如需验证内网 Linux，先在 Windows 用现有 OpenSSH 配置验证某个主机别名能连接，且已核对并信任主机密钥。启动小程序时另加 `--ssh-target`，例如：

```powershell
py -3 bridge/pocket_relay.py --bind 192.168.1.10 --ssh-target lab-linux
```

- 只有 Windows 本地启动时才会尝试 SSH。它通过非交互模式运行固定的 Linux 类型和随机回执检查；不接受 App 提供的 SSH 命令、不关闭主机密钥验证。App 的 SSH Linux 选项只查询这次启动自检，**不是实时连通状态、Shell 或 Codex 控制**。要重新检查 SSH，在 Windows 重启小程序。
- 未配置 SSH 或自检失败时，Windows 直连测试仍然可用。新 App 的 Windows 测试兼容上一版桥接程序；SSH Linux 状态需要新版桥接程序。

## 加密任务演示（独立端口）

这条链路只接受内置任务，不收命令、代码、文件名或文件内容，也不访问 SSH 或 Codex。准备 Python 和 OpenSSL（`openssl` 不在 PATH 时，用 `--openssl` 传可执行文件路径），在可信的同一局域网中运行：

```powershell
py -3 bridge/task_demo.py --bind 192.168.1.10 --state-dir "$env:LOCALAPPDATA\PocketRelayDemo"
```

把示例地址替换为 Win 的实际 Wi-Fi IPv4。不要把端口 48082 暴露到公网。App 进「加密任务演示」，输入这个地址、Win 窗口里的 `FINGERPRINT` 和一次性 `PAIR`；只从你信任的 Win 屏幕核对指纹，不要在聊天里转发配对码。App 会先校验证书指纹，再通过 TLS 发送配对请求。配对码十分钟后失效，当前只支持配对一台设备。使用 `--state-dir` 时，证书、配对状态和任务回执保留在该目录。目录应放在当前用户可写、其他账号不可写的本地磁盘，不要复制或公开私钥。不带此参数仍为临时模式。

App 可选择 Windows 或 Linux（模拟 SSH），两者都只推进内置模拟进度，**不连接任何 Linux 主机**。发起后任务编号与目标绑定，重发同编号不会重跑，也不能改目标。断网可恢复进度。如果桥接进程重启，保持 App 页面打开并用原命令、原目录和原地址重新启动，已记录完成的任务仍为完成，未确认完成的任务显示「中断」，不会自动重跑。App 在发送前把配对和当前任务编号写入仅本机钥匙串；重开演示页面时，只向原桥接读取这个编号的回执，不自动重发。如果桥接目录更换、地址改变或配对失效，需重新配对；「忘记本机配对」只清除设备记录，不会取消桥接上的任务。停止桥接后加 `--re-pair` 启动一次可替换配对令牌，保留回执。旧的临时模式在桥接退出后无法恢复。旧的 48081 仅用于无凭据的局域网探测，不是这条加密链路。

0.7.0 在「Windows」目标下增加「计算内置样本 SHA-256」。桥接端实际计算内置的 94,208 字节固定内存样本并回传校验值；不会读设备上的文件。任务编号同时绑定目标和任务类型。使用状态目录时，已提交的校验结果可在客户端或桥接重启后查回；未落盘的结果会标为中断，不会自动重算。Linux 目标仍只模拟。

「最近任务回执」可在 Windows 与 Linux（模拟 SSH）之间切换查看。浏览不会改变主页面的新任务目标。配对后也可点开固定模拟会话看类型和编号，不会出现真实会话正文。

### 同 Wi-Fi 真机验收（待实测）

1. 在同一可信 Wi-Fi 完成配对。若直连探测成功但配对失败，确认 App 用的是 **48082**、两端来自同一提交，并从 Windows 桥接窗口核对指纹与本轮配对码。
2. 在「加密任务演示」选择 Windows，开始一个内置模拟任务，记下任务编号。返回首页后重新打开演示，确认仍显示原编号和原任务进度。是否只提交一次由下文的 CI 审计验证。
3. 选择「准备下一条」，运行「计算内置样本 SHA-256」。应显示「样本校验已完成」，校验值应为 `14a110b04c7ba713ad23312093c2a5341ade5a256ac23cd5fa2549d8de6a9de2`。
4. 如果任务结束太快，第二步只能算“查回已完成任务”，不能算“运行中断线恢复”。CI 另用可控测试桥接在任务运行中断开连接，验证真正的补进度路径。

失败时只记录报错原文、环节和版本。不要附带配对码、设备令牌、私钥或真实内网地址。

## 构建与测试

- GitHub Actions 的 `iOS prototype` 工作流生成 `PocketRelay-unsigned.ipa` 和模拟器测试结果。IPA 未签名，不保证设备可直接安装；目前未在 iOS 15.2 的 iPod 真机上验证。
- Windows 桥接测试：`py -3 -m unittest discover -s bridge -v`。Linux/macOS 可将 `py -3` 改为 `python3`。
- [已验证的代码基线 `c4934be`](https://github.com/Aecce/pocket-relay/actions/runs/48243852025)：Windows 桥接 45 项通过、5 项跳过；iOS 模拟器 13/13。模拟断线后恢复同一任务，没有重复提交；取消回执丢失后也查回原任务。模拟器走回环网络，不等于真机 Wi-Fi、实际 SSH 或 Codex 验证。
- 有 Mac 时可使用 Xcode 26.6 和 XcodeGen：先运行 `xcodegen generate`，再打开 `PocketRelay.xcodeproj`。

欢迎 fork 或提交 PR。请勿提交账号、令牌、私有主机地址或工作日志。

## Read-only session list preview

After encrypted pairing, **查看 Windows 测试会话** reads two fixed example IDs
from the bridge. It does not expose the host's Codex history, start Codex,
resume a session, or submit a prompt. The examples exercise the actual paired
transport without requiring a provider. In automated tests only, a separate
loopback fixture runs a synthetic app-server subprocess through the same
paired list request. It checks that an empty page is a normal result, the iOS
list accepts provider-shaped IDs, and only IDs leave the bridge. Names,
previews, working directories, local paths and cursors are not forwarded.
A row outside the selected workspace fails closed instead of being shown.

The separate, manually invoked `bridge/codex_session_probe.py` is a local-only
app-server adapter. It currently reads at most the first 10 session IDs for
one explicitly chosen workspace. The standard LAN startup above leaves this
capability disabled. The bridge's separate, explicitly configured operator
mode can enable the same ID-only list; it does not expose titles, previews,
paths, or any command to start or resume a Codex session.
