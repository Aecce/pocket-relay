import Foundation
import Network
import SwiftUI

@main
struct PocketRelayApp: App {
    var body: some Scene {
        WindowGroup { ConnectionCheckView() }
    }
}

private enum TestMode: String, CaseIterable, Identifiable {
    case lan = "Wi-Fi 直连"
    case mock = "离线模拟"
    var id: Self { self }
}

private enum TargetKind: String, CaseIterable, Identifiable, Codable {
    case windows = "Windows"
    case linux = "SSH Linux"
    var id: Self { self }
    var wireVersion: String { self == .windows ? "1" : "2" }
}

private struct SavedTarget: Codable, Identifiable {
    var id = UUID()
    var name: String
    let host: String
    let port: String
    let kind: TargetKind
}

private enum CheckPhase: Equatable {
    case ready, checking, result(String)

    var detail: String {
        switch self {
        case .ready: return "尚未测试"
        case .checking: return "测试中…"
        case let .result(message): return message
        }
    }
}

private struct ProbeEndpoint {
    let address: IPv4Address
    let port: NWEndpoint.Port

    init?(host: String, port: String, allowLoopback: Bool) {
        guard let address = IPv4Address(host.trimmingCharacters(in: .whitespacesAndNewlines)),
              let rawPort = UInt16(port.trimmingCharacters(in: .whitespacesAndNewlines)),
              rawPort != 0, let endpointPort = NWEndpoint.Port(rawValue: rawPort) else { return nil }
        let octets = Array(address.rawValue)
        let isPrivate = octets[0] == 10 ||
            (octets[0] == 172 && (16...31).contains(octets[1])) ||
            (octets[0] == 192 && octets[1] == 168)
        guard isPrivate || (allowLoopback && octets == [127, 0, 0, 1]) else { return nil }
        self.address = address
        self.port = endpointPort
    }
}

// This plaintext probe must never carry credentials, commands, or files.
@MainActor
private final class LANProbe {
    private let connection: NWConnection
    private let target: TargetKind
    private let nonce = UUID().uuidString.replacingOccurrences(of: "-", with: "").lowercased()
    private var timeout: Task<Void, Never>?
    private var completion: ((String) -> Void)?
    private var sent = false

    init(endpoint: ProbeEndpoint, target: TargetKind) {
        self.target = target
        connection = NWConnection(host: .ipv4(endpoint.address), port: endpoint.port, using: .tcp)
    }

    func start(completion: @escaping (String) -> Void) {
        self.completion = completion
        timeout = Task { [weak self] in
            try? await Task.sleep(nanoseconds: 5_000_000_000)
            guard !Task.isCancelled else { return }
            self?.finish("未收到回执：连接超时")
        }
        connection.stateUpdateHandler = { [weak self] state in
            Task { @MainActor in self?.handle(state) }
        }
        connection.start(queue: .main)
    }

    private func handle(_ state: NWConnection.State) {
        switch state {
        case .ready where !sent:
            sent = true
            connection.send(content: Data("PL\(target.wireVersion) \(nonce)\n".utf8), completion: .contentProcessed { [weak self] error in
                Task { @MainActor in
                    if error != nil { self?.finish("未收到回执：发送失败") }
                    else { self?.receive() }
                }
            })
        case .failed, .cancelled:
            finish("未收到回执：连接失败")
        default:
            break // A waiting connection may become ready after permission is granted.
        }
    }

    private func receive() {
        guard completion != nil else { return }
        let expected = Data("OK\(target.wireVersion) \(nonce)\n".utf8)
        let unavailable = Data("NO2 \(nonce)\n".utf8)
        let target = self.target
        connection.receive(minimumIncompleteLength: expected.count, maximumLength: expected.count) {
            [weak self] data, _, _, error in
            Task { @MainActor in
                if error == nil && data == expected {
                    self?.finish(target == .windows ? "已收到 Windows 端测试回执" : "Windows 启动时的 SSH Linux 自检通过")
                } else if error == nil && target == .linux && data == unavailable {
                    self?.finish("Windows 尚无通过的 SSH Linux 自检")
                } else {
                    self?.finish("未收到回执：回执不完整或不匹配")
                }
            }
        }
    }

    private func finish(_ message: String) {
        guard let completion else { return }
        self.completion = nil
        timeout?.cancel()
        timeout = nil
        connection.stateUpdateHandler = nil
        connection.cancel()
        completion(message)
    }
}

@MainActor
struct ConnectionCheckView: View {
    @State private var mode: TestMode = .lan
    @State private var phase: CheckPhase = .ready
    @State private var host = ""
    @State private var port = "48081"
    @State private var probe: LANProbe?
    @State private var target: TargetKind = .windows
    @State private var profileName = ""
    @State private var profileFeedback = ""
    @State private var selectedID: UUID? = nil
    @AppStorage private var profileData: Data

    init() {
        var store: UserDefaults? = nil
        #if DEBUG && targetEnvironment(simulator)
        var prefillTarget = false
        if let id = ProcessInfo.processInfo.environment["POCKET_RELAY_UI_TEST_STORE"],
           UUID(uuidString: id) != nil {
            store = UserDefaults(suiteName: "io.github.aecce.pocketrelay.test." + id)
            prefillTarget = store != nil && ProcessInfo.processInfo.arguments.contains("--ui-test-prefill-saved-target")
        }
        #endif
        _profileData = AppStorage(wrappedValue: Data(), "savedTargets.v1", store: store)
        #if DEBUG && targetEnvironment(simulator)
        if prefillTarget {
            _host = State(initialValue: "192.168.50.42")
            _profileName = State(initialValue: "Test PC")
        }
        #endif
    }

    private var profiles: [SavedTarget] {
        (try? JSONDecoder().decode([SavedTarget].self, from: profileData)) ?? []
    }
    private enum InputField: Hashable { case host, port, name }
    @FocusState private var field: InputField?

    private let args = ProcessInfo.processInfo.arguments

    private var isUITestLoopback: Bool {
        #if DEBUG && targetEnvironment(simulator)
        return args.contains("--lan-test-loopback")
        #else
        return false
        #endif
    }

    var body: some View {
        NavigationView {
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    Picker("测试模式", selection: $mode) {
                        ForEach(TestMode.allCases) { Text($0.rawValue).tag($0) }
                    }
                    .pickerStyle(.segmented)
                    .disabled(phase == .checking)
                    .onChange(of: mode) { _ in phase = .ready }

                    if mode == .lan {
                        Text(target == .windows ? "输入 Windows 小程序在同一 Wi-Fi 上的地址。" : "仍填写 Windows 的地址。这里显示 Windows 小程序启动时的 Linux 自检结果，不会重新发起 SSH。")
                            .foregroundColor(.secondary)
                        Picker("连接目标", selection: $target) {
                            ForEach(TargetKind.allCases) { Text($0.rawValue).tag($0) }
                        }
                        .pickerStyle(.segmented)
                        .disabled(phase == .checking)
                        .onChange(of: target) { _ in phase = .ready }

                        TextField("Windows IPv4，例如 192.168.1.10", text: $host)
                            .keyboardType(.decimalPad)
                            .focused($field, equals: .host)
                            .accessibilityIdentifier("connection.host")
                        TextField("端口（默认 48081）", text: $port)
                            .keyboardType(.numberPad)
                            .focused($field, equals: .port)
                            .accessibilityIdentifier("connection.port")
                    } else {
                        Text("离线演示，不访问网络。").foregroundColor(.secondary)
                    }

                    Text(phase.detail)
                        .accessibilityIdentifier("connection.status")
                    Button("连接测试", action: run)
                        .buttonStyle(.borderedProminent)
                        .disabled(phase == .checking)
                        .accessibilityIdentifier("connection.run")

                    if mode == .lan { profileControls }
                    NavigationLink {
                        SecureTaskDemoView()
                    } label: {
                        Text("加密任务演示")
                    }
                    .accessibilityIdentifier("taskDemo.open")
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding()
            }
            .navigationTitle("Pocket Relay")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItemGroup(placement: .keyboard) {
                    Spacer()
                    Button("完成") { field = nil }
                }
            }
        }
        .navigationViewStyle(.stack)
        .onAppear {
            if args.contains("--mock") || args.contains("--mock-failure") { mode = .mock }
            if isUITestLoopback { host = "127.0.0.1" }
        }
    }

    private var profileControls: some View {
        VStack(alignment: .leading, spacing: 10) {
            Divider()
            Menu {
                if profiles.isEmpty { Text("没有已保存的目标") }
                ForEach(profiles) { profile in
                    Button(profile.name) { select(profile) }
                }
            } label: {
                Label("已保存的目标（\(profiles.count)）", systemImage: "bookmark")
            }
            .accessibilityIdentifier("targets.menu")

            TextField("目标名称", text: $profileName)
                .focused($field, equals: .name)
                .submitLabel(.done)
                .onSubmit { field = nil }
                .accessibilityIdentifier("targets.name")

            Button("保存当前目标", action: saveTarget)
                .accessibilityIdentifier("targets.save")
            if let selected = profiles.first(where: { $0.id == selectedID }) {
                Button("删除：\(selected.name)", role: .destructive) {
                    if persist(profiles.filter { $0.id != selected.id }) {
                        selectedID = nil
                        profileName = ""
                        profileFeedback = "已删除"
                    }
                }
                .accessibilityIdentifier("targets.delete")
            }
            if !profileFeedback.isEmpty {
                Text(profileFeedback).accessibilityIdentifier("targets.feedback")
            }
        }
        .disabled(phase == .checking)
    }

    private func persist(_ entries: [SavedTarget]) -> Bool {
        guard let encoded = try? JSONEncoder().encode(entries) else {
            profileFeedback = "保存失败"
            return false
        }
        profileData = encoded
        return true
    }

    private func saveTarget() {
        field = nil
        let name = profileName.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !name.isEmpty, name.count <= 32 else {
            profileFeedback = "请输入 1 到 32 个字符的名称"
            return
        }
        let addressText = host.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let endpoint = ProbeEndpoint(host: addressText, port: port, allowLoopback: false) else {
            profileFeedback = "只能保存局域网 IPv4 和有效端口"
            return
        }
        let portText = String(endpoint.port.rawValue)
        var rows = profiles
        let index = rows.firstIndex { $0.host == addressText && $0.port == portText && $0.kind == target }
        let existingID = index.map { rows[$0].id }
        if rows.contains(where: { $0.id != existingID && $0.name.caseInsensitiveCompare(name) == .orderedSame }) {
            profileFeedback = "这个名称已被使用"
            return
        }
        let entry: SavedTarget
        if let index {
            rows[index].name = name
            entry = rows[index]
        } else {
            guard rows.count < 12 else { profileFeedback = "最多保存 12 个目标"; return }
            entry = SavedTarget(name: name, host: addressText, port: portText, kind: target)
            rows.append(entry)
        }
        if persist(rows) {
            selectedID = entry.id
            profileFeedback = "已保存"
        }
    }

    private func select(_ profile: SavedTarget) {
        field = nil
        host = profile.host
        port = profile.port
        target = profile.kind
        profileName = profile.name
        selectedID = profile.id
        phase = .ready
        profileFeedback = "已选择：\(profile.name)"
    }

    private func run() {
        field = nil
        if mode == .mock {
            phase = .result(args.contains("--mock-failure") ? "模拟连接失败" : "模拟连接通过")
            return
        }
        guard let endpoint = ProbeEndpoint(host: host, port: port, allowLoopback: isUITestLoopback) else {
            phase = .result("请输入有效的局域网 IPv4 和端口")
            return
        }
        phase = .checking
        let attempt = LANProbe(endpoint: endpoint, target: target)
        probe = attempt
        attempt.start { message in
            phase = .result(message)
            probe = nil
        }
    }
}
