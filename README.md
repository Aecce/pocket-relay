# Pocket Relay

面向 iOS 15 的非官方原生 Codex 遥控器原型。不隶属于 OpenAI。

目前版本只验证一件事：iOS App 能否在同一个可信 Wi-Fi 下收到 Windows 程序对一条随机测试消息的回执。另有离线模拟。**不登录 ChatGPT、不启动 Codex、不传输代码或凭据，也不走公网中继。** 这个明文 TCP 探针没有认证或加密，不可用来传真实任务。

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

## 构建与测试

- GitHub Actions 的 `iOS prototype` 工作流生成 `PocketRelay-unsigned.ipa` 和模拟器测试结果。IPA 未签名，不保证设备可直接安装；目前未在 iOS 15.2 的 iPod 真机上验证。
- Windows 桥接测试：`py -3 -m unittest discover -s bridge -v`。Linux/macOS 可将 `py -3` 改为 `python3`。
- 云 Mac 上的 UI 测试覆盖离线模拟、缺失地址和一次到测试桥接程序的真实本机网络往返；该测试不是 iPod 到 Win 的局域网实测。
- 有 Mac 时可使用 Xcode 26.6 和 XcodeGen：先运行 `xcodegen generate`，再打开 `PocketRelay.xcodeproj`。

欢迎 fork 或提交 PR。请勿提交账号、令牌、私有主机地址或工作日志。
