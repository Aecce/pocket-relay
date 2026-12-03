# Pocket Relay

面向 iOS 15 的非官方原生 Codex 遥控器原型。不隶属于 OpenAI。

目前版本只验证一件事：iOS App 能否在同一个可信 Wi-Fi 下收到 Windows 程序对一条随机测试消息的回执。另有离线模拟。**不登录 ChatGPT、不启动 Codex、不传输代码或凭据、不执行命令，也不走公网中继。** 这个明文 TCP 探针没有认证或加密，不可用来传真实任务。

## 试一下 Wi-Fi 直连

1. 在 Windows 上准备 Python 3.10 或以上（无需安装 Python 包）。打开包含本仓库文件的目录，在 PowerShell 中运行 `ipconfig`，找到当前 Wi-Fi 网卡的 IPv4 地址。
2. 运行下面的命令，把示例地址换成上一步找到的地址。看到 `READY` 后留着窗口。不要把 48081 转发到公网，不要关闭防火墙；若防火墙阻挡，仅在可信的 Windows 专用网络上允许本地子网访问这个端口。
3. iPod 和电脑连同一个可信 Wi-Fi。在 Pocket Relay 选「Wi-Fi 直连」，输入 `READY` 上的地址和端口，允许 iOS 提示的本地网络权限，再按「连接测试」。预期看到「已收到 Windows 端测试回执」。完成后在 Win 窗口按 Ctrl+C 停止服务。

```powershell
py -3 bridge/pocket_relay.py --bind 192.168.1.10
```

局域网地址仅限常见私有 IPv4（10/8、172.16/12、192.168/16）。省略 `--bind` 时只在本机回环监听，iPod 连不到。访客网络可能禁止设备互访。若拒绝过本地网络权限，可去 iOS「设置 → 隐私 → 本地网络」重新允许。

## 构建与测试

- GitHub Actions 的 `iOS prototype` 工作流生成 `PocketRelay-unsigned.ipa` 和模拟器测试结果。IPA 未签名，不保证设备可直接安装；目前未在 iOS 15.2 的 iPod 真机上验证。
- Windows 桥接测试：`py -3 -m unittest discover -s bridge -v`。Linux/macOS 可将 `py -3` 改为 `python3`。
- 云 Mac 上的 UI 测试覆盖离线模拟、缺失地址和一次到测试桥接程序的真实本机网络往返；该测试不是 iPod 到 Win 的局域网实测。
- 有 Mac 时可使用 Xcode 26.6 和 XcodeGen：先运行 `xcodegen generate`，再打开 `PocketRelay.xcodeproj`。

欢迎 fork 或提交 PR。请勿提交账号、令牌、私有主机地址或工作日志。
