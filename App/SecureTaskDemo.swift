import CryptoKit
import Foundation
import Network
import Security
import SwiftUI

private struct DemoEndpoint {
    let address: IPv4Address
    let port: NWEndpoint.Port
    let fingerprint: String

    init?(host: String, port: String, fingerprint: String, allowLoopback: Bool) {
        guard let address = IPv4Address(host.trimmingCharacters(in: .whitespacesAndNewlines)),
              let portNumber = UInt16(port), portNumber > 0,
              let portValue = NWEndpoint.Port(rawValue: portNumber) else { return nil }
        let bytes = Array(address.rawValue)
        let isPrivate = bytes[0] == 10 || (bytes[0] == 172 && (16...31).contains(bytes[1]))
            || (bytes[0] == 192 && bytes[1] == 168)
        guard isPrivate || (allowLoopback && bytes == [127, 0, 0, 1]) else { return nil }
        let pin = fingerprint.lowercased().filter { !$0.isWhitespace && $0 != ":" }
        guard pin.count == 64, pin.allSatisfy({ "0123456789abcdef".contains($0) }) else { return nil }
        self.address = address
        self.port = portValue
        self.fingerprint = pin
    }
}

private struct DemoPayload: Encodable {
    let action: String
    var code: String? = nil
    var token: String? = nil
    var id: String? = nil
    var after: Int? = nil
}

private struct DemoEvent: Decodable, Identifiable {
    let seq: Int
    let stage: String
    var id: Int { seq }
    var label: String {
        switch stage {
        case "queued": return "任务已接收"
        case "working": return "模拟任务运行中"
        case "finished": return "模拟任务已完成"
        default: return "未知事件"
        }
    }
}

private struct DemoReply: Decodable {
    var error: String?
    var token: String?
    var id: String?
    var events: [DemoEvent]?
}

private enum DemoNetworkError: Error { case connection, response, timedOut }

@MainActor
private final class DemoConnection {
    let connection: NWConnection
    private var continuation: CheckedContinuation<DemoReply, Error>?
    private var timer: Task<Void, Never>?
    private var received = Data()
    private var sent = false

    init(_ endpoint: DemoEndpoint) {
        let tls = NWProtocolTLS.Options()
        let pin = endpoint.fingerprint
        sec_protocol_options_set_min_tls_protocol_version(tls.securityProtocolOptions, .TLSv12)
        sec_protocol_options_set_verify_block(tls.securityProtocolOptions, { _, trust, complete in
            let trustRef = sec_trust_copy_ref(trust).takeRetainedValue()
            guard let leaf = SecTrustGetCertificateAtIndex(trustRef, 0) else { complete(false); return }
            let certificate = SecCertificateCopyData(leaf) as Data
            let hash = SHA256.hash(data: certificate).map { String(format: "%02x", $0) }.joined()
            complete(hash == pin)
        }, DispatchQueue(label: "PocketRelay.DemoTLSVerify"))
        connection = NWConnection(host: .ipv4(endpoint.address), port: endpoint.port,
                                  using: NWParameters(tls: tls, tcp: NWProtocolTCP.Options()))
    }

    func call(_ payload: DemoPayload) async throws -> DemoReply {
        var encoded = try JSONEncoder().encode(payload)
        encoded.append(10)
        let request = encoded
        return try await withCheckedThrowingContinuation { continuation in
            self.continuation = continuation
            timer = Task { [weak self] in
                try? await Task.sleep(nanoseconds: 6_000_000_000)
                guard !Task.isCancelled else { return }
                self?.finish(.failure(DemoNetworkError.timedOut))
            }
            connection.stateUpdateHandler = { [weak self] state in
                Task { @MainActor in self?.onState(state, request: request) }
            }
            connection.start(queue: .main)
        }
    }

    private func onState(_ state: NWConnection.State, request: Data) {
        switch state {
        case .ready where !sent:
            sent = true
            connection.send(content: request, completion: .contentProcessed { [weak self] error in
                Task { @MainActor in
                    if error == nil { self?.receive() }
                    else { self?.finish(.failure(DemoNetworkError.connection)) }
                }
            })
        case .failed, .cancelled:
            if !sent { finish(.failure(DemoNetworkError.connection)) }
            // When already sent, let the pending receive handle data then EOF.
        default: break
        }
    }

    private func receive() {
        guard continuation != nil else { return }
        connection.receive(minimumIncompleteLength: 1, maximumLength: 4096) {
            [weak self] chunk, _, complete, error in
            Task { @MainActor in
                guard let self, self.continuation != nil else { return }
                if let chunk { self.received.append(chunk) }
                if let lineEnd = self.received.firstIndex(of: 10),
                   lineEnd < 4096, lineEnd + 1 == self.received.endIndex,
                   let response = try? JSONDecoder().decode(DemoReply.self, from: self.received.prefix(upTo: lineEnd)) {
                    self.finish(.success(response))
                } else if complete || error != nil || self.received.count >= 4096
                            || self.received.contains(10) {
                    self.finish(.failure(DemoNetworkError.response))
                } else {
                    self.receive()
                }
            }
        }
    }

    private func finish(_ result: Result<DemoReply, Error>) {
        guard let continuation else { return }
        self.continuation = nil
        timer?.cancel()
        timer = nil
        connection.stateUpdateHandler = nil
        connection.cancel()
        continuation.resume(with: result)
    }
}

@MainActor
struct SecureTaskDemoView: View {
    @State private var host = ""
    @State private var port = "48082"
    @State private var fingerprint = ""
    @State private var pairingCode = ""
    @State private var endpoint: DemoEndpoint?
    @State private var token: String?
    @State private var taskID = UUID().uuidString.lowercased()
    @State private var submitted = false
    @State private var events: [DemoEvent] = []
    @State private var paused = false
    @State private var busy = false
    @State private var status = "尚未配对"

    private var demoLoopback: Bool {
        #if DEBUG && targetEnvironment(simulator)
        return ProcessInfo.processInfo.arguments.contains("--secure-demo-test-loopback")
        #else
        return false
        #endif
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                Text("仅演示任务进度。不会运行命令、连接 SSH 或启动 Codex。")
                    .foregroundColor(.secondary)
                Text(status).accessibilityIdentifier("demo.status")
                if token == nil {
                    TextField("Windows 局域网 IPv4", text: $host).keyboardType(.decimalPad)
                    TextField("TLS 端口（48082）", text: $port).keyboardType(.numberPad)
                    TextField("服务器证书指纹", text: $fingerprint).textInputAutocapitalization(.never).autocorrectionDisabled()
                    SecureField("一次性配对码", text: $pairingCode).textInputAutocapitalization(.never).autocorrectionDisabled()
                    Button("配对", action: pair).accessibilityIdentifier("demo.pair")
                } else {
                    Button(submitted ? "重发同一任务" : "开始模拟任务", action: start)
                        .accessibilityIdentifier("demo.start")
                    if submitted {
                        Button(paused ? "恢复并补看进度" : "暂停接收进度") { paused.toggle() }
                            .accessibilityIdentifier("demo.pause")
                    }
                    ForEach(events) { event in Text(event.label).accessibilityIdentifier("demo.event.\(event.seq)") }
                    if events.last?.stage == "finished" {
                        Button("准备下一条") {
                            taskID = UUID().uuidString.lowercased()
                            submitted = false
                            events = []
                            paused = false
                            status = "已配对"
                        }
                    }
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding()
            .disabled(busy)
        }
        .navigationTitle("加密任务演示")
        .task(id: submitted && !paused) {
            guard submitted, !paused, let endpoint, let token else { return }
            let id = taskID
            while !Task.isCancelled && events.last?.stage != "finished" {
                let cursor = events.last?.seq ?? 0
                do {
                    let reply = try await DemoConnection(endpoint).call(.init(action: "events", token: token, id: id, after: cursor))
                    guard !Task.isCancelled, taskID == id, !paused else { return }
                    let fresh = reply.events ?? []
                    guard reply.error == nil, reply.id == id,
                          fresh.enumerated().allSatisfy({ $0.element.seq == cursor + $0.offset + 1 }) else {
                        status = "无法读取这个任务"
                        return
                    }
                    events.append(contentsOf: fresh)
                    status = events.last?.label ?? "等待进度"
                } catch {
                    guard !Task.isCancelled, taskID == id, !paused else { return }
                    status = "连接中断，正在重试…"
                }
                try? await Task.sleep(nanoseconds: 1_000_000_000)
            }
        }
        .onAppear {
            #if DEBUG && targetEnvironment(simulator)
            if demoLoopback {
                let fixture = ProcessInfo.processInfo.environment
                host = "127.0.0.1"
                fingerprint = fixture["POCKET_DEMO_FINGERPRINT"] ?? ""
                pairingCode = fixture["POCKET_DEMO_CODE"] ?? ""
            }
            #endif
        }
    }

    private func pair() {
        guard let target = DemoEndpoint(host: host, port: port, fingerprint: fingerprint,
                                        allowLoopback: demoLoopback) else {
            status = "请输入有效的局域网地址、端口和证书指纹"
            return
        }
        let code = pairingCode.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard code.count == 32, code.allSatisfy({ "0123456789abcdef".contains($0) }) else {
            status = "请输入 32 位配对码"
            return
        }
        busy = true
        Task {
            defer { busy = false }
            do {
                let reply = try await DemoConnection(target).call(.init(action: "pair", code: code))
                guard let secret = reply.token, secret.count == 64, reply.error == nil else {
                    status = "配对码错误、过期或已使用"
                    return
                }
                endpoint = target
                token = secret
                pairingCode = ""
                status = "已配对"
            } catch {
                status = "无法建立加密连接，请核对 Win 地址和指纹"
            }
        }
    }

    private func start() {
        guard let endpoint, let token else { return }
        busy = true
        let id = taskID
        Task {
            defer { busy = false }
            do {
                let reply = try await DemoConnection(endpoint).call(.init(action: "start", token: token, id: id))
                guard reply.error == nil, reply.id == id else {
                    status = "未能提交任务"
                    return
                }
                submitted = true
                paused = false
            } catch {
                status = "提交未确认，可以用同一任务编号重试"
            }
        }
    }
}
