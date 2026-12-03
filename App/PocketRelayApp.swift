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
    private let nonce = UUID().uuidString.replacingOccurrences(of: "-", with: "").lowercased()
    private var timeout: Task<Void, Never>?
    private var completion: ((String) -> Void)?
    private var sent = false

    init(endpoint: ProbeEndpoint) {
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
            connection.send(content: Data("PL1 \(nonce)\n".utf8), completion: .contentProcessed { [weak self] error in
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
        let expected = Data("OK1 \(nonce)\n".utf8)
        connection.receive(minimumIncompleteLength: expected.count, maximumLength: expected.count) {
            [weak self] data, _, _, error in
            Task { @MainActor in
                if error == nil && data == expected {
                    self?.finish("已收到 Windows 端测试回执")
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
    private enum InputField: Hashable { case host, port }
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
                        Text("在同一可信 Wi-Fi 下，输入 Windows 小程序显示的局域网地址。只发送测试消息，不会启动 Codex。")
                            .foregroundColor(.secondary)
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
        let attempt = LANProbe(endpoint: endpoint)
        probe = attempt
        attempt.start { message in
            phase = .result(message)
            probe = nil
        }
    }
}
