# Pocket Relay

面向 iOS 15 的非官方原生 Codex 遥控器原型。不隶属于 OpenAI。

当前仅包含本地模拟连接、界面测试和 GitHub Actions 构建配置。**不访问网络、不登录 ChatGPT、不启动 Codex，也不接入任何真实主机。** 下一步才是接入私有网络中的桥接服务。

## 构建与测试

- GitHub Actions 的 `iOS prototype` 工作流生成 `PocketRelay-unsigned.ipa` 和模拟器测试结果。`ipa` 未签名，不保证设备可直接安装。
- 有 Mac 时可使用 Xcode 26.6 与 XcodeGen：先运行 `xcodegen generate`，再打开 `PocketRelay.xcodeproj`。
- 模拟器测试分别覆盖模拟成功和模拟失败，不代表 iOS 15.2 真机或网络连接已验证。

欢迎 fork 或提交 PR。请勿提交账号、令牌、私有主机地址或工作日志。
