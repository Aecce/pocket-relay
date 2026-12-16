import CryptoKit
import Foundation
import Network
import Security
import SwiftUI
import UIKit

private enum DemoPairingInputError: Error {
    case address, port, fingerprint

    var message: String {
        switch self {
        case .address: return "请输入 Windows 的局域网 IPv4 地址（例如 192.168.1.20）"
        case .port: return "请输入 1 到 65535 之间的端口（默认 48082）"
        case .fingerprint: return "请复制 Windows 桥接显示的 64 位 SHA-256 证书指纹"
        }
    }
}

private struct DemoEndpoint {
    let address: IPv4Address
    let port: NWEndpoint.Port
    let fingerprint: String

    init(host: String, port: String, fingerprint: String, allowLoopback: Bool) throws {
        guard let address = IPv4Address(host.trimmingCharacters(in: .whitespacesAndNewlines))
        else { throw DemoPairingInputError.address }
        let bytes = Array(address.rawValue)
        let isPrivate = bytes[0] == 10 || (bytes[0] == 172 && (16...31).contains(bytes[1]))
            || (bytes[0] == 192 && bytes[1] == 168)
        guard isPrivate || (allowLoopback && bytes == [127, 0, 0, 1])
        else { throw DemoPairingInputError.address }
        guard let portNumber = UInt16(port), portNumber > 0,
              let portValue = NWEndpoint.Port(rawValue: portNumber)
        else { throw DemoPairingInputError.port }
        let pin = fingerprint.lowercased().filter { !$0.isWhitespace && $0 != ":" }
        guard pin.count == 64, pin.allSatisfy({ "0123456789abcdef".contains($0) })
        else { throw DemoPairingInputError.fingerprint }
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
    var target: String? = nil
    var kind: String? = nil
    var session_id: String? = nil
    var parent_id: String? = nil
}

private struct DemoChecksum: Decodable {
    let algorithm: String
    let digest: String
    let sample_bytes: Int

    var valid: Bool {
        algorithm == "SHA-256" && sample_bytes == 94_208 &&
            digest.count == 64 && digest.allSatisfy { "0123456789abcdef".contains($0) }
    }
}

private struct DemoEvent: Decodable, Identifiable {
    let seq: Int
    let stage: String
    let result: DemoChecksum?
    var id: Int { seq }
    var label: String {
        switch stage {
        case "queued": return "任务已接收"
        case "working": return "模拟任务运行中"
        case "finished": return "模拟任务已完成"
        case "cancelled": return "模拟任务已取消"
        case "checksumming": return "桥接端正在计算 SHA-256"
        case "checksum_complete": return "样本校验已完成"
        case "checksum_failed": return "样本校验失败，未自动重跑"
        case "interrupted": return "桥接已重启，任务中断，未自动重跑"
        default: return "未知事件"
        }
    }
}

private struct DemoReceipt: Decodable, Identifiable {
    let id: String
    let kind: String

    var name: String { kind == "checksum" ? "样本校验" : "模拟任务" }

    func isValid(for target: String) -> Bool {
        UUID(uuidString: id)?.uuidString.lowercased() == id &&
            (kind == "demo" || (kind == "checksum" && target == "windows"))
    }
}

private struct DemoSessionExample: Decodable {
    let id: String
    let kind: String

    var title: String? {
        switch kind {
        case "checksum_sample": return "内置样本校验"
        case "simulated_progress": return "模拟任务进度"
        default: return nil
        }
    }
}

private struct DemoExampleDispatchReceipt: Decodable {
    let id: String
    let session_id: String
    let state: String
    let simulated_turn_id: String?

    func label(for requestID: String) -> String? {
        guard id == requestID, session_id == "fixture-session-002" else { return nil }
        switch state {
        case "acknowledged":
            guard let turn = simulated_turn_id,
                  UUID(uuidString: turn)?.uuidString.lowercased() == turn else { return nil }
            return "模拟任务已接收"
        case "awaiting_confirmation":
            return simulated_turn_id == nil ? "桥接已收到提交，尚未确认执行" : nil
        default:
            return nil
        }
    }
}

private struct DemoExampleOutput: Decodable {
    let id: String
    let session_id: String
    let state: String
    let text: String?

    func matchesCompletion(for requestID: String) -> Bool {
        id == requestID && session_id == "fixture-session-002" && state == "completed"
    }

    var boundedPreview: String? {
        guard let text, !text.isEmpty, text.utf8.count <= 2_048 else { return nil }
        return text
    }
}

private struct DemoReply: Decodable {
    var error: String?
    var token: String?
    var id: String?
    var events: [DemoEvent]?
    var session_ids: [String]?
    var session_example: DemoSessionExample?
    var session_example_receipt: DemoExampleDispatchReceipt?
    var session_example_output: DemoExampleOutput?
    var bridge_protocol: Int?
    var receipts: [DemoReceipt]?
    var target: String?
    var kind: String?
}

private enum DemoNetworkError: Error {
    case connection, refused, response, timedOut, replyTimedOut, fingerprintMismatch, localAccessUnavailable
}

// TLS verification runs off the main actor. Carry only the observed mismatch,
// not any certificate details, across to the connection's completion paths.
private final class DemoPinObservation: @unchecked Sendable {
    private let lock = NSLock()
    private var rejected = false

    func recordMismatch() {
        lock.lock()
        rejected = true
        lock.unlock()
    }

    var didReject: Bool {
        lock.lock()
        defer { lock.unlock() }
        return rejected
    }
}

@MainActor
private final class DemoConnection {
    let connection: NWConnection
    private var continuation: CheckedContinuation<DemoReply, Error>?
    private var timer: Task<Void, Never>?
    private var received = Data()
    private var sent = false
    private var waitingForLocalAccess = false
    private var onLocalAccessWait: (() -> Void)?
    private var onSend: (() -> Void)?
    private var cancelledBeforeSend = false
    private let pinObservation: DemoPinObservation

    init(_ endpoint: DemoEndpoint) {
        let tls = NWProtocolTLS.Options()
        let pin = endpoint.fingerprint
        let observation = DemoPinObservation()
        pinObservation = observation
        sec_protocol_options_set_min_tls_protocol_version(tls.securityProtocolOptions, .TLSv12)
        sec_protocol_options_set_verify_block(tls.securityProtocolOptions, { _, trust, complete in
            let trustRef = sec_trust_copy_ref(trust).takeRetainedValue()
            guard let leaf = SecTrustGetCertificateAtIndex(trustRef, 0) else { complete(false); return }
            let certificate = SecCertificateCopyData(leaf) as Data
            let hash = SHA256.hash(data: certificate).map { String(format: "%02x", $0) }.joined()
            let matches = hash == pin
            if !matches { observation.recordMismatch() }
            complete(matches)
        }, DispatchQueue(label: "PocketRelay.DemoTLSVerify"))
        connection = NWConnection(host: .ipv4(endpoint.address), port: endpoint.port,
                                  using: NWParameters(tls: tls, tcp: NWProtocolTCP.Options()))
    }

    func call(_ payload: DemoPayload, onLocalAccessWait: (() -> Void)? = nil,
              onSend: (() -> Void)? = nil, localAccessTest: String? = nil) async throws -> DemoReply {
        guard !cancelledBeforeSend else { throw CancellationError() }
        var encoded = try JSONEncoder().encode(payload)
        encoded.append(10)
        let request = encoded
        return try await withCheckedThrowingContinuation { continuation in
            self.continuation = continuation
            self.onLocalAccessWait = onLocalAccessWait
            self.onSend = onSend
            setDeadline(.timedOut)
            connection.stateUpdateHandler = { [weak self] state in
                Task { @MainActor in self?.onState(state, request: request) }
            }
            #if DEBUG && targetEnvironment(simulator)
            if let localAccessTest, ["late-ready", "timeout", "stay"].contains(localAccessTest) {
                waitForLocalAccess(timeout: localAccessTest == "timeout" ? 1_000_000_000 : 20_000_000_000)
                if localAccessTest == "late-ready" {
                    Task { [weak self] in
                        try? await Task.sleep(nanoseconds: 7_500_000_000)
                        guard let self, self.continuation != nil else { return }
                        self.connection.start(queue: .main)
                    }
                }
                return
            }
            #endif
            connection.start(queue: .main)
        }
    }

    private func setDeadline(_ reason: DemoNetworkError, nanoseconds: UInt64 = 6_000_000_000) {
        timer?.cancel()
        timer = Task { [weak self] in
            try? await Task.sleep(nanoseconds: nanoseconds)
            guard !Task.isCancelled else { return }
            self?.finishConnectionFailure(defaultError: reason)
        }
    }

    private func waitForLocalAccess(timeout: UInt64 = 20_000_000_000) {
        guard !sent, !waitingForLocalAccess, let onLocalAccessWait else { return }
        waitingForLocalAccess = true
        setDeadline(.localAccessUnavailable, nanoseconds: timeout)
        onLocalAccessWait()
    }

    func cancelBeforeSend() {
        guard !sent else { return }
        cancelledBeforeSend = true
        finish(.failure(CancellationError()))
    }

    private func onState(_ state: NWConnection.State, request: Data) {
        guard continuation != nil else { return }
        switch state {
        case .ready where !sent:
            sent = true
            setDeadline(.replyTimedOut)
            onSend?()
            connection.send(content: request, completion: .contentProcessed { [weak self] error in
                Task { @MainActor in
                    if error == nil { self?.receive() }
                    else { self?.finish(.failure(DemoNetworkError.connection)) }
                }
            })
        case .waiting(.posix(.ECONNREFUSED)), .failed(.posix(.ECONNREFUSED)):
            if !sent { finishConnectionFailure(defaultError: .refused) }
        case .waiting:
            if case .localNetworkDenied? = connection.currentPath?.unsatisfiedReason {
                waitForLocalAccess()
            }
        case .failed:
            if !sent { finishConnectionFailure(defaultError: .connection) }
        case .cancelled:
            if !sent { finishConnectionFailure(defaultError: .connection) }
            // When already sent, let the pending receive handle data then EOF.
        default: break
        }
    }

    private func finishConnectionFailure(defaultError: DemoNetworkError) {
        let error: DemoNetworkError = !sent && pinObservation.didReject ? .fingerprintMismatch : defaultError
        finish(.failure(error))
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
        onLocalAccessWait = nil
        onSend = nil
        connection.cancel()
        continuation.resume(with: result)
    }
}

private struct SavedDemoSession: Codable, Equatable {
    let host: String
    let port: String
    let fingerprint: String
    let token: String
    let taskID: String?
    let target: String
    let kind: String?
    let exampleRequestID: String?
    let exampleFollowupID: String?

    struct KeychainError: Error {
        let status: OSStatus
    }

    private static func key(_ account: String) -> [String: Any] {
        [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: "PocketRelay.SecureTaskDemo.v1",
            kSecAttrAccount as String: account
        ]
    }

    static func load(account: String) throws -> Self? {
        var query = key(account)
        query[kSecReturnData as String] = true
        query[kSecMatchLimit as String] = kSecMatchLimitOne
        var result: CFTypeRef?
        let status = SecItemCopyMatching(query as CFDictionary, &result)
        if status == errSecItemNotFound { return nil }
        guard status == errSecSuccess, let bytes = result as? Data else {
            throw KeychainError(status: status)
        }
        return try JSONDecoder().decode(Self.self, from: bytes)
    }

    func save(account: String, existingOnly: Bool = false) throws {
        let query = Self.key(account)
        let data = try JSONEncoder().encode(self)
        let status = SecItemUpdate(query as CFDictionary, [kSecValueData as String: data] as CFDictionary)
        if status == errSecSuccess { return }
        guard status == errSecItemNotFound, !existingOnly else { throw KeychainError(status: status) }
        var item = query
        item[kSecValueData as String] = data
        item[kSecAttrAccessible as String] = kSecAttrAccessibleWhenUnlockedThisDeviceOnly
        let addStatus = SecItemAdd(item as CFDictionary, nil)
        guard addStatus == errSecSuccess else { throw KeychainError(status: addStatus) }
    }

    static func remove(account: String) throws {
        let status = SecItemDelete(key(account) as CFDictionary)
        guard status == errSecSuccess || status == errSecItemNotFound else {
            throw KeychainError(status: status)
        }
    }
}

@MainActor
struct SecureTaskDemoView: View {
    @Environment(\.scenePhase) private var scenePhase
    @State private var didEnterBackground = false

    #if DEBUG && targetEnvironment(simulator)
    private static let foregroundFixtureProcessID = UUID().uuidString.lowercased()
    #endif

    @State private var host = ""
    @State private var port = "48082"
    @State private var fingerprint = ""
    @State private var pairingCode = ""
    @State private var endpoint: DemoEndpoint?
    @State private var token: String?
    @State private var taskID = UUID().uuidString.lowercased()
    @State private var submitted = false
    @State private var pollRevision = 0
    @State private var executionTarget = "windows"
    @State private var targetLocked = false
    @State private var taskKind = "demo"
    @State private var events: [DemoEvent] = []
    @State private var paused = false
    @State private var receiptReadStopped = false
    @State private var receiptWasMissing = false
    @State private var busy = false
    @State private var restored = false
    @State private var storageAvailable = false
    @State private var confirmForget = false
    @State private var confirmCancel = false
    @State private var cancellationNotice: String?
    @State private var status = "尚未配对"
    @State private var copiedChecksum = false
    @State private var sessionExamples: [String]?
    @State private var sessionExampleDetail: DemoSessionExample?
    @State private var sessionExampleMessage: String?
    @State private var exampleRequestID: String?
    @State private var exampleFetchGeneration: UUID?
    @State private var exampleFollowupID: String?
    @State private var followupStatus: String?
    @State private var followupOutput: String?
    @State private var exampleDispatchMessage: String?
    @State private var exampleOutput: String?
    @State private var exampleCompletionLabel: String?
    @State private var confirmExampleDispatch = false
    @State private var sessionError = false
    @State private var codexSessionIDs: [String]?
    @State private var codexListMessage: String?
    @State private var bridgeCheckStatus: String?
    @State private var pairingConnection: DemoConnection?
    @State private var waitingForPairingAccess = false
    @State private var showRecentReceipts = false
    @State private var showAddressUpdate = false
    @State private var proposedHost = ""
    @State private var proposedPort = ""
    @State private var addressUpdateStatus: String?
    @State private var addressAttempt: UUID?

    private var terminal: Bool {
        ["finished", "cancelled", "interrupted", "checksum_complete", "checksum_failed"].contains(events.last?.stage ?? "")
    }

    private var canCancel: Bool {
        submitted && targetLocked && taskKind == "demo" && !events.isEmpty && !terminal && !receiptReadStopped
    }

    private var demoLoopback: Bool {
        #if DEBUG && targetEnvironment(simulator)
        return ProcessInfo.processInfo.arguments.contains("--secure-demo-test-loopback")
        #else
        return false
        #endif
    }

    private var followupFixtureEnabled: Bool {
        demoLoopback && ProcessInfo.processInfo.arguments.contains("--secure-demo-test-two-turns")
            && endpoint.map { Array($0.address.rawValue) == [127, 0, 0, 1] } == true
    }

    private var storageAccount: String { demoLoopback ? "simulator-test" : "device" }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                Text("支持内置模拟任务、样本校验和只读会话编号。不会提交真实 Codex 指令、运行用户命令或连接 SSH。")
                    .foregroundColor(.secondary)
                Text(status).accessibilityIdentifier("demo.status")
                #if DEBUG && targetEnvironment(simulator)
                if followupFixtureEnabled,
                   ProcessInfo.processInfo.arguments.contains("--secure-demo-test-foreground") {
                    Text(verbatim: Self.foregroundFixtureProcessID)
                        .font(.caption2)
                        .accessibilityIdentifier("demo.fixture.process")
                }
                #endif
                if let cancellationNotice {
                    Text(cancellationNotice).foregroundColor(.secondary)
                        .accessibilityIdentifier("demo.cancel.notice")
                }
                if !storageAvailable {
                    Button("重新读取本地记录", action: restore)
                        .accessibilityIdentifier("demo.restore")
                } else if token == nil {
                    TextField("Windows 局域网 IPv4", text: $host).keyboardType(.decimalPad)
                    TextField("TLS 端口（48082）", text: $port).keyboardType(.numberPad)
                    TextField("服务器证书指纹", text: $fingerprint).textInputAutocapitalization(.never).autocorrectionDisabled()
                    SecureField("一次性配对码", text: $pairingCode).textInputAutocapitalization(.never).autocorrectionDisabled()
                    Button("配对", action: pair).accessibilityIdentifier("demo.pair")
                } else {
                    bridgeCheckSection
                    sessionExamplesSection
                    exampleDispatchSection
                    codexSessionListSection
                    Picker("模拟目标", selection: $executionTarget) {
                        Text("Windows").tag("windows")
                        Text("Linux（模拟 SSH）").tag("linux")
                    }
                    .pickerStyle(.menu)
                    .disabled(targetLocked)
                    .accessibilityIdentifier("demo.target")
                    if !targetLocked {
                        Button("查看最近任务回执") { showRecentReceipts = true }
                            .accessibilityIdentifier("demo.history.open")
                    }
                    if targetLocked {
                        Text("任务编号：\(taskID)").font(.caption).accessibilityIdentifier("demo.task.id")
                    }
                    if !terminal && (!receiptReadStopped || receiptWasMissing) {
                        Button(targetLocked ? "重发同一任务" : "开始模拟任务") {
                            start(kind: targetLocked ? taskKind : "demo")
                        }
                        .accessibilityIdentifier("demo.start")
                        if !targetLocked && executionTarget == "windows" {
                            Button("计算内置样本 SHA-256") { start(kind: "checksum") }
                                .accessibilityIdentifier("demo.checksum")
                        }
                    }
                    if receiptReadStopped {
                        Button("重新检查原任务回执", action: retryReceipt)
                            .accessibilityIdentifier("demo.receipt.retry")
                    } else if submitted && !terminal {
                        Button(paused ? "恢复并补看进度" : "暂停接收进度") { paused.toggle() }
                            .accessibilityIdentifier("demo.pause")
                    }
                    if canCancel {
                        Button("取消模拟任务", role: .destructive) { confirmCancel = true }
                            .accessibilityIdentifier("demo.cancel")
                    }
                    ForEach(events) { event in Text(event.label).accessibilityIdentifier("demo.event.\(event.seq)") }
                    if terminal {
                        if let result = events.last?.result {
                            Text("SHA-256：\(result.digest)")
                                .font(.system(.caption, design: .monospaced))
                                .textSelection(.enabled)
                                .accessibilityIdentifier("demo.checksum.result")
                            Button(copiedChecksum ? "已复制 SHA-256" : "复制 SHA-256") {
                                UIPasteboard.general.string = result.digest
                                copiedChecksum = true
                            }
                            .accessibilityIdentifier("demo.checksum.copy")
                        }
                        Button("准备下一条", action: advance)
                            .accessibilityIdentifier("demo.advance")
                    }
                    addressUpdateSection
                    Button("忘记本机配对", role: .destructive) { confirmForget = true }
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding()
            .disabled(busy)
            if waitingForPairingAccess {
                Button("取消等待局域网权限") { pairingConnection?.cancelBeforeSend() }
                    .accessibilityIdentifier("demo.pair.cancel_wait")
                    .padding(.horizontal)
            }
        }
        .safeAreaInset(edge: .bottom, spacing: 0) {
            if storageAvailable, token != nil, let id = exampleRequestID {
                Button {
                    fetchExampleDispatch(id: id, start: false)
                } label: {
                    Text("读取原模拟任务回执")
                        .multilineTextAlignment(.center)
                        .padding(.horizontal)
                        .padding(.vertical, 8)
                        .frame(maxWidth: .infinity, minHeight: 44)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .foregroundColor(.accentColor)
                .disabled(busy)
                .accessibilityIdentifier("demo.example.receipt.read")
                .padding(.horizontal, 16)
                .padding(.vertical, 4)
                .background(.regularMaterial)
            }
        }
        .onChange(of: scenePhase) { phase in
            if phase == .background {
                didEnterBackground = true
            } else if phase == .active, didEnterBackground {
                // Cold launch is handled by restore(). Returning from Home can
                // read an existing child once, but must never submit it again.
                didEnterBackground = false
                guard followupFixtureEnabled, !busy, followupOutput == nil,
                      let child = exampleFollowupID else { return }
                fetchFollowup(id: child, send: false)
            }
        }
        .onDisappear {
            pairingConnection?.cancelBeforeSend()
            if addressAttempt != nil {
                addressAttempt = nil
                addressUpdateStatus = nil
                busy = false
            }
        }
        .navigationTitle("加密任务演示")
        .sheet(isPresented: $showRecentReceipts) {
            if let endpoint, let token {
                RecentDemoReceiptsView(endpoint: endpoint, token: token, target: executionTarget)
            }
        }
        .confirmationDialog("清除本机配对与任务记录？", isPresented: $confirmForget, titleVisibility: .visible) {
            Button("清除本机记录", role: .destructive, action: forget)
        } message: {
            Text("不会取消桥接端任务或删除它的回执。重新配对前需要在 Windows 用 --re-pair 重启桥接。")
        }
        .alert("取消这个模拟任务？", isPresented: $confirmCancel) {
            Button("返回", role: .cancel) {}
            Button("确认取消", role: .destructive, action: cancelDemo)
        } message: {
            Text("只会停止当前编号的内置模拟任务，不影响其他任务或样本校验。")
        }
        .task(id: submitted && !paused && !receiptReadStopped ? pollRevision : -1) {
            guard submitted, targetLocked, !paused, !receiptReadStopped, let endpoint, let token else { return }
            let id = taskID
            let destination = executionTarget
            while !Task.isCancelled && !terminal {
                let cursor = events.last?.seq ?? 0
                do {
                    let reply = try await DemoConnection(endpoint).call(
                        .init(action: "events", token: token, id: id, after: cursor, target: destination)
                    )
                    guard !Task.isCancelled, taskID == id, executionTarget == destination, !paused else { return }
                    if reply.error == "unknown_task" {
                        stopReadingReceipt("桥接没有找到此目标的任务回执，未自动重发",
                                           allowExplicitResubmit: events.isEmpty)
                        return
                    }
                    if reply.error == "not_paired" {
                        stopReadingReceipt("此配对已失效，未自动重发")
                        return
                    }
                    guard reply.error != "invalid_request", reply.error != nil || reply.target == destination else {
                        stopReadingReceipt("桥接未确认任务目标，未读取进度。请核对桥接版本")
                        return
                    }
                    let fresh = reply.events ?? []
                    guard reply.error == nil, reply.id == id,
                          fresh.enumerated().allSatisfy({ offset, event in
                              event.seq == cursor + offset + 1 &&
                                  (event.stage != "cancelled" || taskKind == "demo") &&
                                  (event.stage == "checksum_complete"
                                      ? taskKind == "checksum" && event.result?.valid == true
                                      : event.result == nil)
                          }) else {
                        stopReadingReceipt("无法读取这个任务")
                        return
                    }
                    events.append(contentsOf: fresh)
                    status = events.last?.label ?? "等待进度"
                    if terminal { cancellationNotice = nil }
                } catch DemoNetworkError.fingerprintMismatch {
                    guard !Task.isCancelled, taskID == id, executionTarget == destination, !paused else { return }
                    stopReadingReceipt("桥接证书指纹不匹配，已停止读取。请先在 Windows 核对证书")
                    return
                } catch {
                    guard !Task.isCancelled, taskID == id, executionTarget == destination, !paused else { return }
                    status = "连接中断，正在重试…"
                }
                try? await Task.sleep(nanoseconds: 1_000_000_000)
            }
        }
        .onAppear {
            guard !restored else { return }
            restored = true
            #if DEBUG && targetEnvironment(simulator)
            if demoLoopback {
                let fixture = ProcessInfo.processInfo.environment
                host = fixture["POCKET_DEMO_HOST"] ?? "127.0.0.1"
                port = fixture["POCKET_DEMO_PORT"] ?? "48082"
                fingerprint = fixture["POCKET_DEMO_FINGERPRINT"] ?? ""
                pairingCode = fixture["POCKET_DEMO_CODE"] ?? ""
                if ProcessInfo.processInfo.arguments.contains("--secure-demo-test-reset") {
                    do { try SavedDemoSession.remove(account: storageAccount) }
                    catch {
                        status = "无法清除模拟器测试记录"
                        return
                    }
                }
            }
            #endif
            restore()
        }
    }

    private func stopReadingReceipt(_ reason: String, allowExplicitResubmit: Bool = false) {
        status = reason
        receiptWasMissing = allowExplicitResubmit
        receiptReadStopped = true
    }

    private func retryReceipt() {
        guard submitted, targetLocked, receiptReadStopped, !busy else { return }
        status = "正在重新检查原任务回执…"
        pollRevision += 1
        paused = false
        receiptReadStopped = false
        receiptWasMissing = false
    }

    private func restore() {
        do {
            guard let saved = try SavedDemoSession.load(account: storageAccount) else {
                storageAvailable = true
                status = "尚未配对"
                return
            }
            guard let savedEndpoint = try? DemoEndpoint(host: saved.host, port: saved.port,
                                                       fingerprint: saved.fingerprint, allowLoopback: demoLoopback),
                  saved.token.count == 64, saved.token.allSatisfy({ "0123456789abcdef".contains($0) }),
                  ["windows", "linux"].contains(saved.target),
                  ["demo", "checksum"].contains(saved.kind ?? "demo"),
                  saved.kind != "checksum" || saved.target == "windows",
                  saved.taskID.map({ UUID(uuidString: $0)?.uuidString.lowercased() == $0 }) ?? true,
                  saved.exampleRequestID.map({ UUID(uuidString: $0)?.uuidString.lowercased() == $0 }) ?? true,
                  saved.exampleFollowupID.map({ child in
                      saved.exampleRequestID != nil && saved.exampleRequestID != child &&
                          UUID(uuidString: child)?.uuidString.lowercased() == child
                  }) ?? true else {
                status = "本地配对记录无效，未建立连接"
                return
            }
            host = saved.host
            port = saved.port
            fingerprint = saved.fingerprint
            endpoint = savedEndpoint
            token = saved.token
            pairingCode = ""
            executionTarget = saved.target
            taskKind = saved.kind ?? "demo"
            if let id = saved.taskID {
                taskID = id
                targetLocked = true
                submitted = true  // Read back the saved intent only; never auto-submit.
                status = "正在恢复原任务…"
            } else {
                status = "已配对"
            }
            storageAvailable = true
            exampleRequestID = saved.exampleRequestID
            exampleFollowupID = saved.exampleFollowupID
            if let id = exampleRequestID {
                fetchExampleDispatch(id: id, start: false, restoreFollowup: true)
            }
        } catch {
            status = "无法读取本机记录，未连接桥接"
        }
    }

    private func save(token: String, id: String?, destination: String, kind: String? = nil,
                      exampleID: String? = nil, followupID: String? = nil) throws {
        try SavedDemoSession(host: host, port: port, fingerprint: fingerprint,
                             token: token, taskID: id, target: destination, kind: kind,
                             exampleRequestID: exampleID ?? exampleRequestID,
                             exampleFollowupID: followupID ?? exampleFollowupID)
            .save(account: storageAccount)
    }

    private func clearTask() {
        copiedChecksum = false
        cancellationNotice = nil
        receiptReadStopped = false
        receiptWasMissing = false
        taskID = UUID().uuidString.lowercased()
        submitted = false
        targetLocked = false
        taskKind = "demo"
        events = []
        paused = false
    }

    private func advance() {
        guard let token else { return }
        do { try save(token: token, id: nil, destination: executionTarget) }
        catch {
            status = "本机任务记录未更新"
            return
        }
        clearTask()
        status = "已配对"
    }

    private func forget() {
        showAddressUpdate = false
        addressUpdateStatus = nil
        bridgeCheckStatus = nil
        codexSessionIDs = nil
        codexListMessage = nil
        clearSessionExamples()
        sessionError = false
        do { try SavedDemoSession.remove(account: storageAccount) }
        catch {
            status = "未能清除本机配对"
            return
        }
        clearTask()
        exampleRequestID = nil
        exampleFollowupID = nil
        followupStatus = nil
        followupOutput = nil
        if exampleFetchGeneration != nil {
            exampleFetchGeneration = nil
            busy = false
        }
        exampleDispatchMessage = nil
        exampleOutput = nil
        exampleCompletionLabel = nil
        endpoint = nil
        token = nil
        pairingCode = ""
        status = "尚未配对"
    }

    @ViewBuilder
    private var bridgeCheckSection: some View {
        Button("检查桥接连接", action: checkBridge)
            .accessibilityIdentifier("demo.bridge.check")
        if let bridgeCheckStatus {
            Text(bridgeCheckStatus).font(.caption).foregroundColor(.secondary)
                .accessibilityIdentifier("demo.bridge.result")
        }
    }

    private var addressUpdateAllowed: Bool {
        !submitted || paused || terminal || receiptReadStopped
    }

    @ViewBuilder
    private var addressUpdateSection: some View {
        Button(showAddressUpdate ? "关闭地址修改" : "更改桥接地址（保留配对）") {
            showAddressUpdate.toggle()
            if showAddressUpdate {
                proposedHost = host
                proposedPort = port
                addressUpdateStatus = nil
            }
        }
        .disabled(!addressUpdateAllowed)
        .accessibilityIdentifier("demo.address.open")
        if showAddressUpdate {
            Text("只连接证书指纹相同的桥接，不重新配对或提交任务。")
                .font(.caption)
            TextField("新 Windows 局域网 IPv4", text: $proposedHost)
                .keyboardType(.decimalPad)
                .accessibilityIdentifier("demo.address.host")
            TextField("新 TLS 端口", text: $proposedPort)
                .keyboardType(.numberPad)
                .accessibilityIdentifier("demo.address.port")
            Button("验证并保存新地址", action: updateBridgeAddress)
                .disabled(!addressUpdateAllowed)
                .accessibilityIdentifier("demo.address.apply")
        }
        if let addressUpdateStatus {
            Text(addressUpdateStatus).font(.caption)
                .accessibilityIdentifier("demo.address.status")
        }
    }

    private func updateBridgeAddress() {
        guard addressUpdateAllowed, !busy, let previous = endpoint, let pairedToken = token else { return }
        let nextHost = proposedHost.trimmingCharacters(in: .whitespacesAndNewlines)
        let nextPort = proposedPort.trimmingCharacters(in: .whitespacesAndNewlines)
        let candidate: DemoEndpoint
        do {
            candidate = try DemoEndpoint(host: nextHost, port: nextPort,
                                         fingerprint: previous.fingerprint, allowLoopback: demoLoopback)
        } catch {
            addressUpdateStatus = "请检查新地址和端口，仍保留原地址"
            return
        }
        guard candidate.address != previous.address || candidate.port != previous.port else {
            addressUpdateStatus = "地址和端口未变"
            return
        }
        let saved: SavedDemoSession
        do {
            guard let current = try SavedDemoSession.load(account: storageAccount),
                  current.host == host, current.port == port, current.token == pairedToken,
                  current.fingerprint == fingerprint, current.exampleRequestID == exampleRequestID,
                  current.exampleFollowupID == exampleFollowupID,
                  current.taskID == (targetLocked ? taskID : nil) else {
                addressUpdateStatus = "本机配对记录已变化，未修改地址"
                return
            }
            saved = current
        } catch {
            addressUpdateStatus = "无法读取本机记录，仍保留原地址"
            return
        }
        let attempt = UUID()
        addressAttempt = attempt
        busy = true
        addressUpdateStatus = "正在验证新地址…"
        Task { @MainActor in
            defer {
                if addressAttempt == attempt {
                    addressAttempt = nil
                    busy = false
                }
            }
            do {
                let reply = try await DemoConnection(candidate).call(.init(action: "health", token: pairedToken))
                guard addressAttempt == attempt, token == pairedToken, addressUpdateAllowed else { return }
                guard reply.error == nil, reply.bridge_protocol == 1, reply.token == nil,
                      reply.id == nil, reply.events == nil, reply.session_ids == nil,
                      reply.session_example == nil, reply.session_example_receipt == nil,
                      reply.session_example_output == nil, reply.receipts == nil,
                      reply.target == nil, reply.kind == nil else {
                    addressUpdateStatus = reply.error == "not_paired"
                        ? "新地址的配对无效，仍保留原地址"
                        : "新地址未通过桥接检查，仍保留原地址"
                    return
                }
                try await verifyAddressReceipts(on: candidate, saved: saved, attempt: attempt)
                guard addressAttempt == attempt, token == pairedToken, addressUpdateAllowed else { return }
                do {
                    guard try SavedDemoSession.load(account: storageAccount) == saved else {
                        addressUpdateStatus = "本机配对记录已变化，未修改地址"
                        return
                    }
                    try SavedDemoSession(host: nextHost, port: nextPort, fingerprint: saved.fingerprint,
                                         token: saved.token, taskID: saved.taskID, target: saved.target,
                                         kind: saved.kind, exampleRequestID: saved.exampleRequestID,
                                         exampleFollowupID: saved.exampleFollowupID)
                        .save(account: storageAccount, existingOnly: true)
                } catch {
                    addressUpdateStatus = "无法保存新地址，仍保留原地址"
                    return
                }
                host = nextHost
                port = nextPort
                endpoint = candidate
                bridgeCheckStatus = nil
                addressUpdateStatus = "已更新桥接地址，配对和任务编号未变"
                showAddressUpdate = false
            } catch AddressReceiptError.missing {
                guard addressAttempt == attempt else { return }
                addressUpdateStatus = "新地址可连接，但找不到原任务回执，仍保留原地址，未重发"
            } catch AddressReceiptError.invalid {
                guard addressAttempt == attempt else { return }
                addressUpdateStatus = "新地址无法确认原任务回执，仍保留原地址，未重发"
            } catch DemoNetworkError.fingerprintMismatch {
                guard addressAttempt == attempt else { return }
                addressUpdateStatus = "新地址的证书指纹不同，仍保留原地址"
            } catch {
                guard addressAttempt == attempt else { return }
                addressUpdateStatus = "未能验证新地址，仍保留原地址"
            }
        }
    }

    private enum AddressReceiptError: Error {
        case missing, invalid
    }

    private func verifyAddressReceipts(on candidate: DemoEndpoint,
                                       saved: SavedDemoSession, attempt: UUID) async throws {
        // Verify exact saved IDs, not the recent-list window or completed previews.
        // These requests never submit, cancel, or start a replacement task.
        if let task = saved.taskID {
            guard addressAttempt == attempt else { throw CancellationError() }
            let reply = try await DemoConnection(candidate).call(
                .init(action: "events", token: saved.token, id: task, after: 0, target: saved.target))
            if reply.error == "unknown_task" { throw AddressReceiptError.missing }
            guard reply.error == nil, reply.id == task, reply.target == saved.target,
                  reply.token == nil, reply.session_example_receipt == nil,
                  let events = reply.events, !events.isEmpty, events.count <= 3,
                  events.enumerated().allSatisfy({ $0.element.seq == $0.offset + 1 }) else {
                throw AddressReceiptError.invalid
            }
        }
        for id in [saved.exampleRequestID, saved.exampleFollowupID].compactMap({ $0 }) {
            guard addressAttempt == attempt else { throw CancellationError() }
            let reply = try await DemoConnection(candidate).call(
                .init(action: "session_example_receipt", token: saved.token,
                      id: id, session_id: "fixture-session-002"))
            if reply.error == "unknown_example_receipt" { throw AddressReceiptError.missing }
            guard reply.error == nil, reply.token == nil, reply.id == nil, reply.events == nil,
                  let receipt = reply.session_example_receipt, receipt.label(for: id) != nil else {
                throw AddressReceiptError.invalid
            }
        }
    }

    private func checkBridge() {
        guard !busy, let endpoint, let token else { return }
        busy = true
        bridgeCheckStatus = "正在检查桥接连接…"
        Task {
            defer { busy = false }
            do {
                let reply = try await DemoConnection(endpoint).call(.init(action: "health", token: token))
                if reply.error == "not_paired" {
                    bridgeCheckStatus = "连接正常，但本机配对已失效"
                } else if reply.error == "invalid_request" {
                    bridgeCheckStatus = "连接正常，但当前桥接不支持此项检查"
                } else if reply.error == nil, reply.bridge_protocol == 1, reply.token == nil,
                          reply.id == nil, reply.target == nil, reply.events == nil,
                          reply.session_ids == nil, reply.receipts == nil, reply.kind == nil {
                    bridgeCheckStatus = "桥接可达，证书和配对均已通过验证"
                } else {
                    bridgeCheckStatus = "桥接返回了无法识别的检查结果"
                }
            } catch DemoNetworkError.fingerprintMismatch {
                bridgeCheckStatus = "桥接证书指纹不匹配，已拒绝连接"
            } catch DemoNetworkError.response {
                bridgeCheckStatus = "未收到有效的桥接回复"
            } catch DemoNetworkError.refused {
                bridgeCheckStatus = "端口拒绝连接，请确认 Windows 桥接已启动且端口正确"
            } catch DemoNetworkError.timedOut {
                bridgeCheckStatus = "建立连接超时，请检查 Wi-Fi、地址和防火墙"
            } catch DemoNetworkError.replyTimedOut {
                bridgeCheckStatus = "加密连接已建立，但桥接回复超时；可重新检查"
            } catch {
                bridgeCheckStatus = "未能连接桥接，请检查 Wi-Fi、地址和端口"
            }
        }
    }

    @ViewBuilder
    private var sessionExamplesSection: some View {
        if let sessionExamples {
            Text("Codex 会话示例（模拟数据，最多 10 条）")
                .accessibilityIdentifier("demo.sessions.heading")
            if sessionExamples.isEmpty {
                Text("这个测试工作区没有会话")
                    .accessibilityIdentifier("demo.sessions.empty")
            }
            ForEach(sessionExamples, id: \.self) { entry in
                Button { readSessionExampleDetail(entry) } label: {
                    Text(entry).font(.system(.caption, design: .monospaced))
                }
                .accessibilityIdentifier("demo.sessions.row.\(entry)")
            }
            if let example = sessionExampleDetail, let title = example.title {
                VStack(alignment: .leading, spacing: 6) {
                    Text("会话详情（模拟数据 · 只读）")
                        .accessibilityIdentifier("demo.sessions.detail.heading")
                    Text(title).accessibilityIdentifier("demo.sessions.detail.title")
                    Text("编号：\(example.id)")
                        .accessibilityIdentifier("demo.sessions.detail.id")
                    if example.id == "fixture-session-002" && example.kind == "simulated_progress" &&
                       exampleRequestID == nil {
                        Button("提交内置模拟任务") { confirmExampleDispatch = true }
                            .accessibilityIdentifier("demo.example.dispatch")
                            .confirmationDialog("提交内置模拟任务？", isPresented: $confirmExampleDispatch,
                                                titleVisibility: .visible) {
                                Button("确认提交内置模拟任务", action: startExampleDispatch)
                            } message: {
                                Text("仅向已配对的桥接提交固定示例，不会运行真实 Codex。")
                            }
                    }
                    Button("关闭详情") { sessionExampleDetail = nil }
                        .accessibilityIdentifier("demo.sessions.detail.close")
                }
            }
            if let sessionExampleMessage {
                Text(sessionExampleMessage).foregroundColor(.secondary)
                    .accessibilityIdentifier("demo.sessions.detail.message")
            }
            Button("收起测试会话", action: clearSessionExamples)
                .accessibilityIdentifier("demo.sessions.close")
        } else {
            Button("查看 Windows 测试会话", action: readSessionExamples)
                .accessibilityIdentifier("demo.sessions.open")
            if sessionError {
                Text("未能读取测试会话。请检查桥接版本和连接后重试。")
                    .accessibilityIdentifier("demo.sessions.error")
            }
        }
    }

    @ViewBuilder
    private var codexSessionListSection: some View {
        Button("读取 Codex 会话编号（只读）", action: readCodexSessionIDs)
            .accessibilityIdentifier("demo.codex.list")
        if let codexSessionIDs {
            Text("桥接配置的工作区（最多 10 个编号）")
                .accessibilityIdentifier("demo.codex.heading")
            ForEach(codexSessionIDs, id: \.self) { id in
                Text(id).font(.system(.caption, design: .monospaced))
                    .accessibilityIdentifier("demo.codex.id.\(id)")
            }
        }
        if let codexListMessage {
            Text(codexListMessage).foregroundColor(.secondary)
                .accessibilityIdentifier("demo.codex.message")
        }
        if codexSessionIDs != nil || codexListMessage != nil {
            Button("收起 Codex 列表") {
                codexSessionIDs = nil
                codexListMessage = nil
            }
            .accessibilityIdentifier("demo.codex.close")
        }
    }

    private func readCodexSessionIDs() {
        guard !busy, let endpoint, let token else { return }
        busy = true
        codexSessionIDs = nil
        codexListMessage = nil
        Task {
            defer { busy = false }
            do {
                let reply = try await DemoConnection(endpoint).call(.init(action: "codex_sessions", token: token))
                switch reply.error {
                case "codex_sessions_disabled":
                    codexListMessage = "桥接未开启 Codex 只读列表"
                case "not_paired":
                    codexListMessage = "本机配对已失效"
                case "invalid_request":
                    codexListMessage = "当前桥接版本不支持 Codex 只读列表"
                case nil:
                    guard reply.token == nil, reply.id == nil, reply.events == nil,
                          reply.target == nil, reply.receipts == nil, reply.kind == nil,
                          reply.bridge_protocol == nil, reply.session_example == nil, let ids = reply.session_ids,
                          Self.validSessionIDs(ids) else {
                        codexListMessage = "桥接返回了无效的 Codex 列表"
                        return
                    }
                    if ids.isEmpty { codexListMessage = "指定工作区没有 Codex 会话" }
                    else { codexSessionIDs = ids }
                default:
                    codexListMessage = "未能读取指定工作区的 Codex 会话"
                }
            } catch DemoNetworkError.fingerprintMismatch {
                codexListMessage = "桥接证书指纹不匹配，已拒绝连接"
            } catch {
                codexListMessage = "未能连接桥接读取 Codex 列表"
            }
        }
    }

    private static func validSessionIDs(_ ids: [String]) -> Bool {
        ids.count <= 10 && Set(ids).count == ids.count && ids.allSatisfy { id in
            let bytes = id.utf8
            return !bytes.isEmpty && bytes.count <= 128 && bytes.allSatisfy {
                (48...57).contains($0) || (65...90).contains($0) ||
                    (97...122).contains($0) || $0 == 45 || $0 == 95
            }
        }
    }

    private func clearSessionExamples() {
        sessionExamples = nil
        sessionExampleDetail = nil
        sessionExampleMessage = nil
    }

    private func readSessionExampleDetail(_ id: String) {
        guard !busy, let endpoint, let token, sessionExamples?.contains(id) == true else { return }
        sessionExampleDetail = nil
        sessionExampleMessage = nil
        busy = true
        Task {
            defer { busy = false }
            do {
                let reply = try await DemoConnection(endpoint).call(
                    .init(action: "session_example_detail", token: token, id: id)
                )
                switch reply.error {
                case "not_paired": sessionExampleMessage = "本机配对已失效"
                case "invalid_request": sessionExampleMessage = "当前桥接版本不支持会话示例详情"
                case "unknown_session_example": sessionExampleMessage = "没有该会话示例的详情"
                case nil:
                    guard let example = reply.session_example, example.id == id, example.title != nil,
                          reply.token == nil, reply.id == nil, reply.events == nil,
                          reply.session_ids == nil, reply.bridge_protocol == nil,
                          reply.receipts == nil, reply.target == nil, reply.kind == nil else {
                        sessionExampleMessage = "桥接返回了无效的会话示例详情"
                        return
                    }
                    sessionExampleDetail = example
                default: sessionExampleMessage = "未能读取会话示例详情"
                }
            } catch DemoNetworkError.fingerprintMismatch {
                sessionExampleMessage = "桥接证书指纹不匹配，已拒绝连接"
            } catch {
                sessionExampleMessage = "未能连接桥接读取会话示例详情"
            }
        }
    }

    @ViewBuilder
    private var exampleDispatchSection: some View {
        if let id = exampleRequestID {
            Text("模拟提交编号：\(id)").font(.caption)
                .accessibilityIdentifier("demo.example.request.id")
        }
        if let exampleDispatchMessage {
            Text(exampleDispatchMessage).foregroundColor(.secondary)
                .accessibilityIdentifier("demo.example.receipt.status")
        }
        if let exampleOutput {
            Text(verbatim: exampleOutput)
                .accessibilityIdentifier("demo.example.output")
        }
        if followupFixtureEnabled {
            if let child = exampleFollowupID {
                Text("模拟追问编号：\(child)").font(.caption)
                    .accessibilityIdentifier("demo.example.followup.id")
                Button("读取追问回执") { fetchFollowup(id: child, send: false) }
                    .accessibilityIdentifier("demo.example.followup.read")
            } else if exampleOutput != nil {
                Button("追问一次（模拟）", action: startFollowup)
                    .accessibilityIdentifier("demo.example.followup.send")
            }
            if let followupStatus {
                Text(followupStatus)
                    .accessibilityIdentifier("demo.example.followup.status")
            }
            if let followupOutput {
                Text(verbatim: followupOutput)
                    .accessibilityIdentifier("demo.example.followup.output")
            }
        }
    }

    private func startFollowup() {
        guard followupFixtureEnabled, !busy, exampleRequestID != nil, exampleOutput != nil,
              exampleFollowupID == nil, let token else { return }
        let id = UUID().uuidString.lowercased()
        do {
            try save(token: token, id: targetLocked ? taskID : nil, destination: executionTarget,
                     kind: targetLocked ? taskKind : nil, followupID: id)
        } catch {
            followupStatus = "未能保存追问编号，本次没有提交"
            return
        }
        exampleFollowupID = id
        fetchFollowup(id: id, send: true)
    }

    private func fetchFollowup(id: String, send: Bool) {
        guard followupFixtureEnabled, !busy, exampleFollowupID == id,
              let parent = exampleRequestID, let token, let endpoint else { return }
        let generation = UUID()
        exampleFetchGeneration = generation
        busy = true
        followupStatus = send ? "正在提交模拟追问…" : "正在读取追问回执…"
        Task { @MainActor in
            defer {
                if exampleFetchGeneration == generation {
                    exampleFetchGeneration = nil
                    busy = false
                }
            }
            do {
                if send {
                    let ack = try await DemoConnection(endpoint).call(.init(
                        action: "session_example_followup", token: token, id: id,
                        session_id: "fixture-session-002", parent_id: parent
                    ))
                    guard isCurrentExampleFetch(generation, id: parent, token: token),
                          exampleFollowupID == id else { return }
                    guard ack.error == nil, let receipt = ack.session_example_receipt,
                          receipt.label(for: id) != nil else {
                        followupStatus = "未能确认模拟追问，未重发"
                        return
                    }
                }
                let reply = try await DemoConnection(endpoint).call(.init(
                    action: "session_example_output", token: token, id: id, session_id: "fixture-session-002"
                ))
                guard isCurrentExampleFetch(generation, id: parent, token: token),
                      exampleFollowupID == id else { return }
                guard reply.error == nil, let output = reply.session_example_output,
                      output.matchesCompletion(for: id), let text = output.boundedPreview else {
                    followupStatus = "尚未读到追问回复，未重发"
                    return
                }
                followupOutput = text
                followupStatus = "模拟追问已完成"
            } catch {
                guard isCurrentExampleFetch(generation, id: parent, token: token),
                      exampleFollowupID == id else { return }
                followupStatus = "未能读取模拟追问，未重发"
            }
        }
    }

    private func startExampleDispatch() {
        guard !busy, exampleRequestID == nil, endpoint != nil, let token,
              sessionExampleDetail?.id == "fixture-session-002",
              sessionExampleDetail?.kind == "simulated_progress" else { return }
        let id = UUID().uuidString.lowercased()
        do {
            try save(token: token, id: targetLocked ? taskID : nil, destination: executionTarget,
                     kind: targetLocked ? taskKind : nil, exampleID: id)
        } catch {
            exampleDispatchMessage = "未能保存模拟提交编号，本次没有提交"
            return
        }
        exampleRequestID = id
        fetchExampleDispatch(id: id, start: true)
    }

    private func isCurrentExampleFetch(_ generation: UUID, id: String, token: String) -> Bool {
        exampleFetchGeneration == generation && exampleRequestID == id && self.token == token
    }

    private func fetchExampleDispatch(id: String, start: Bool, restoreFollowup: Bool = false) {
        guard !busy, exampleRequestID == id, let endpoint, let token else { return }
        let generation = UUID()
        exampleFetchGeneration = generation
        busy = true
        exampleDispatchMessage = start ? "正在提交内置模拟任务…" : "正在读取原模拟任务回执…"
        Task {
            defer {
                if exampleFetchGeneration == generation {
                    exampleFetchGeneration = nil
                    busy = false
                    if restoreFollowup, let child = exampleFollowupID {
                        fetchFollowup(id: child, send: false)
                    }
                }
            }
            do {
                let reply = try await DemoConnection(endpoint).call(.init(
                    action: start ? "session_example_start" : "session_example_receipt",
                    token: token, id: id, session_id: "fixture-session-002"
                ))
                guard isCurrentExampleFetch(generation, id: id, token: token) else { return }
                switch reply.error {
                case "not_paired": exampleDispatchMessage = "本机配对已失效，未重发"
                case "invalid_request": exampleDispatchMessage = "桥接版本不支持内置模拟提交"
                case "unknown_example_receipt": exampleDispatchMessage = "未找到原模拟任务回执，未重发"
                case "example_dispatch_limit": exampleDispatchMessage = "桥接的模拟回执已满，未启动任务"
                case nil:
                    guard let receipt = reply.session_example_receipt, let label = receipt.label(for: id) else {
                        exampleDispatchMessage = "模拟任务回执无效，未重发"
                        return
                    }
                    exampleDispatchMessage = exampleCompletionLabel ?? label
                    if receipt.state == "acknowledged" {
                        await readExampleOutput(id: id, endpoint: endpoint, token: token, generation: generation)
                    }
                default: exampleDispatchMessage = "未能确认原模拟任务，未重发"
                }
            } catch DemoNetworkError.fingerprintMismatch {
                guard isCurrentExampleFetch(generation, id: id, token: token) else { return }
                exampleDispatchMessage = "桥接证书指纹不匹配，已拒绝连接"
            } catch {
                guard isCurrentExampleFetch(generation, id: id, token: token) else { return }
                exampleDispatchMessage = exampleCompletionLabel ?? "模拟任务待确认，未重发"
            }
        }
    }

    private func readExampleOutput(id: String, endpoint: DemoEndpoint, token: String, generation: UUID) async {
        // Optional for compatibility with older bridges. A failed output read
        // does not invalidate a verified receipt or start a replacement task.
        guard let reply = try? await DemoConnection(endpoint).call(.init(
            action: "session_example_output", token: token, id: id, session_id: "fixture-session-002"
        )), isCurrentExampleFetch(generation, id: id, token: token), reply.error == nil,
            let output = reply.session_example_output, output.matchesCompletion(for: id) else { return }
        if let text = output.boundedPreview { exampleOutput = text }
        let label = exampleOutput == nil ? "内置模拟任务已完成，暂无可显示回复" : "内置模拟任务已完成"
        exampleCompletionLabel = label
        exampleDispatchMessage = label
    }

    private func readSessionExamples() {
        guard !busy, let endpoint, let token else { return }
        sessionError = false
        busy = true
        Task {
            defer { busy = false }
            do {
                let reply = try await DemoConnection(endpoint).call(.init(action: "session_examples", token: token))
                guard reply.error == nil, reply.token == nil, reply.session_example == nil,
                      let entries = reply.session_ids,
                      Self.validSessionIDs(entries) else {
                    sessionError = true
                    return
                }
                sessionExamples = entries
            } catch {
                sessionError = true
            }
        }
    }

    private func pair() {
        guard !busy else { return }
        let target: DemoEndpoint
        do {
            target = try DemoEndpoint(host: host, port: port, fingerprint: fingerprint,
                                      allowLoopback: demoLoopback)
        } catch let inputError as DemoPairingInputError {
            status = inputError.message
            return
        } catch {
            status = "配对设置无效，未建立连接"
            return
        }
        let code = pairingCode.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard code.count == 32, code.allSatisfy({ "0123456789abcdef".contains($0) }) else {
            status = "请输入 32 位配对码"
            return
        }
        let operation = DemoConnection(target)
        pairingConnection = operation
        var localAccessTest: String?
        #if DEBUG && targetEnvironment(simulator)
        if demoLoopback {
            localAccessTest = ProcessInfo.processInfo.environment["POCKET_DEMO_LOCAL_ACCESS_TEST"]
        }
        #endif
        busy = true
        Task {
            defer {
                busy = false
                waitingForPairingAccess = false
                pairingConnection = nil
            }
            do {
                let reply = try await operation.call(.init(action: "pair", code: code),
                                                     onLocalAccessWait: {
                    waitingForPairingAccess = true
                    status = "等待局域网权限。若看到系统提示，请点允许"
                }, onSend: {
                    if waitingForPairingAccess { status = "加密连接已建立，等待配对回复…" }
                    waitingForPairingAccess = false
                }, localAccessTest: localAccessTest)
                if reply.error == "pair_rejected", reply.token == nil {
                    status = "配对码错误、过期或已使用"
                    return
                }
                guard reply.error == nil, let secret = reply.token, secret.count == 64,
                      secret.allSatisfy({ "0123456789abcdef".contains($0) }) else {
                    status = "桥接返回了意外的配对响应，请确认地址、端口和桥接版本"
                    return
                }
                do { try save(token: secret, id: nil, destination: executionTarget) }
                catch {
                    pairingCode = ""
                    status = "配对已在桥接端接受，但本机保存失败；请重新生成配对码"
                    return
                }
                endpoint = target
                token = secret
                pairingCode = ""
                status = "已配对"
            } catch DemoNetworkError.fingerprintMismatch {
                status = "证书指纹不匹配，连接已拒绝。请在 Windows 上核对桥接显示的指纹"
            } catch is CancellationError {
                status = "已取消等待，未发送配对请求"
            } catch DemoNetworkError.localAccessUnavailable {
                status = "局域网权限不可用，请在设置中允许 Pocket Relay 访问局域网后重试"
            } catch DemoNetworkError.refused {
                status = "端口拒绝连接，请确认 Windows 桥接已启动且端口正确"
            } catch DemoNetworkError.timedOut {
                status = "建立连接超时，请检查 Wi-Fi、地址和防火墙"
            } catch DemoNetworkError.replyTimedOut {
                status = "配对回复超时，未确认结果；请在 Windows 核对配对状态"
            } catch DemoNetworkError.response {
                status = "未收到有效的配对回复；请在 Windows 核对配对状态"
            } catch {
                status = "无法建立加密连接，请核对 Win 地址和指纹"
            }
        }
    }

    private func cancelDemo() {
        guard !busy, canCancel, let endpoint, let token else { return }
        let id = taskID
        let destination = executionTarget
        busy = true
        paused = true
        cancellationNotice = "正在请求取消…"
        Task {
            defer { busy = false }
            let reply = try? await DemoConnection(endpoint).call(
                .init(action: "cancel", token: token, id: id, target: destination)
            )
            guard taskID == id, executionTarget == destination else { return }
            if reply?.error == "invalid_request" {
                cancellationNotice = "桥接未接受取消请求，请核对桥接版本"
            } else if reply?.error == nil, reply?.id == id, reply?.target == destination {
                cancellationNotice = "桥接已回复，正在读取最终状态…"
            } else {
                cancellationNotice = "取消未确认，正在读取原任务状态…"
            }
            // Even if the reply was lost, read the original receipt. Never retry
            // the mutation automatically, or show success based on the reply alone.
            pollRevision += 1
            paused = false
        }
    }

    private func start(kind: String) {
        guard let endpoint, let token else { return }
        let id = taskID
        let destination = executionTarget
        do { try save(token: token, id: id, destination: destination, kind: kind) }
        catch {
            status = "未能保存任务编号，本次没有提交"
            return
        }
        busy = true
        targetLocked = true
        taskKind = kind
        Task {
            defer { busy = false }
            do {
                let reply = try await DemoConnection(endpoint).call(
                    .init(action: "start", token: token, id: id, target: destination,
                          kind: kind == "demo" ? nil : kind)
                )
                if reply.error == "task_limit", reply.id == nil, reply.target == nil {
                    // This is an explicit rejection, not a lost acknowledgement.
                    // Do not restore a new task the bridge never accepted.
                    if !submitted {
                        do { try save(token: token, id: nil, destination: destination) }
                        catch {
                            status = "桥接回执已满，未启动任务；本机仍保留待确认记录"
                            return
                        }
                        clearTask()
                    }
                    status = "桥接回执已满，未启动新任务；已有回执仍可读取"
                    return
                }
                guard reply.error == nil, reply.id == id, reply.target == destination,
                      kind == "demo" || reply.kind == kind else {
                    status = ["target_conflict", "kind_conflict"].contains(reply.error ?? "")
                        ? "任务编号已经绑定，未重跑" : "未能提交任务"
                    return
                }
                pollRevision += 1
                receiptReadStopped = false
                receiptWasMissing = false
                submitted = true
                paused = false
            } catch {
                status = "提交未确认，可以用同一任务编号重试"
            }
        }
    }
}

@MainActor
private struct RecentDemoReceiptsView: View {
    let endpoint: DemoEndpoint
    let token: String
    @State private var target: String
    @Environment(\.dismiss) private var dismiss
    @State private var rows: [DemoReceipt]?
    @State private var selected: DemoReceipt?
    @State private var events: [DemoEvent] = []
    @State private var message: String?
    @State private var revision = 0

    init(endpoint: DemoEndpoint, token: String, target: String) {
        self.endpoint = endpoint
        self.token = token
        _target = State(initialValue: target)
    }

    private var targetName: String { target == "windows" ? "Windows" : "Linux（模拟 SSH）" }

    var body: some View {
        NavigationView {
            List {
                Text(targetName).accessibilityIdentifier("demo.history.target")
                HStack(spacing: 12) {
                    Button("Windows") { changeTarget("windows") }
                        .disabled(target == "windows")
                        .accessibilityIdentifier("demo.history.target.windows")
                    Button("Linux（模拟 SSH）") { changeTarget("linux") }
                        .disabled(target == "linux")
                        .accessibilityIdentifier("demo.history.target.linux")
                }
                .buttonStyle(.bordered)
                if let selected {
                    Text("任务编号：\(selected.id)").accessibilityIdentifier("demo.history.id")
                    Button("返回最近回执") {
                        selectedRow(nil)
                    }
                    .accessibilityIdentifier("demo.history.back")
                    ForEach(events) { event in
                        Text(event.label).accessibilityIdentifier("demo.history.event.\(event.seq)")
                    }
                    if let result = events.last?.result {
                        Text("SHA-256：\(result.digest)")
                            .font(.system(.caption, design: .monospaced)).textSelection(.enabled)
                    }
                } else if let rows {
                    if rows.isEmpty { Text("当前配对在此目标没有最近回执") }
                    ForEach(rows) { row in
                        Button {
                            selectedRow(row)
                        } label: {
                            VStack(alignment: .leading, spacing: 4) {
                                Text(row.name)
                                Text(row.id).font(.system(.caption, design: .monospaced))
                            }
                        }
                        .accessibilityIdentifier("demo.history.row.\(row.id)")
                    }
                }
                if let message {
                    Text(message).foregroundColor(.secondary)
                        .accessibilityIdentifier("demo.history.message")
                }
                Button("刷新") { revision += 1 }
                    .accessibilityIdentifier("demo.history.refresh")
            }
            .navigationTitle("最近任务回执")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("关闭") { dismiss() }.accessibilityIdentifier("demo.history.close")
                }
            }
            .task(id: revision) { [requestRevision = revision] in
                await fetch(requestRevision: requestRevision)
            }
        }
        .navigationViewStyle(.stack)
    }

    private func changeTarget(_ next: String) {
        guard next != target else { return }
        target = next
        rows = nil
        selectedRow(nil)
    }

    private func selectedRow(_ row: DemoReceipt?) {
        selected = row
        events = []
        message = nil
        revision += 1
    }

    private func fetch(requestRevision: Int) async {
        // A superseded SwiftUI task can start after a newer selection.
        // Do not clear the current view or issue a read in that case.
        guard !Task.isCancelled, revision == requestRevision else { return }
        let row = selected
        let requestTarget = target
        message = "正在读取…"
        if row == nil { rows = nil } else { events = [] }
        let payload = row.map {
            DemoPayload(action: "events", token: token, id: $0.id, after: 0, target: requestTarget)
        } ?? DemoPayload(action: "recent_receipts", token: token, target: requestTarget)
        do {
            let reply = try await DemoConnection(endpoint).call(payload)
            guard !Task.isCancelled, revision == requestRevision, target == requestTarget else { return }
            if reply.error == "not_paired" {
                message = "本机配对已失效"
            } else if reply.error == "invalid_request", row == nil {
                message = "当前桥接不支持最近回执"
            } else if reply.error == "unknown_task", row != nil {
                message = "该任务回执已不可用"
            } else if reply.error == nil, reply.target == requestTarget, reply.token == nil, reply.session_example == nil {
                if let row, reply.id == row.id, reply.receipts == nil,
                   let received = reply.events, validEvents(received, kind: row.kind) {
                    events = received
                    message = nil
                } else if row == nil, reply.id == nil, reply.events == nil, let received = reply.receipts,
                          received.count <= 10, Set(received.map(\.id)).count == received.count,
                          received.allSatisfy({ $0.isValid(for: requestTarget) }) {
                    rows = received
                    message = nil
                } else {
                    message = "桥接返回的任务回执格式无效"
                }
            } else {
                message = "桥接未确认任务或目标"
            }
        } catch DemoNetworkError.fingerprintMismatch {
            guard !Task.isCancelled, revision == requestRevision, target == requestTarget else { return }
            message = "桥接证书指纹不匹配，已拒绝连接"
        } catch {
            guard !Task.isCancelled, revision == requestRevision, target == requestTarget else { return }
            message = "未能读取回执，可刷新重试"
        }
    }

    private func validEvents(_ rows: [DemoEvent], kind: String) -> Bool {
        guard !rows.isEmpty, rows.count <= 3 else { return false }
        let stages = rows.map(\.stage)
        let allowed: [[String]]
        if kind == "checksum" {
            allowed = [["queued", "checksumming", "checksum_complete"],
                       ["queued", "checksumming", "checksum_failed"], ["queued", "interrupted"],
                       ["queued", "checksumming", "interrupted"], ["queued", "checksumming"], ["queued"]]
        } else {
            allowed = [["queued"], ["queued", "working"], ["queued", "working", "finished"],
                       ["queued", "cancelled"], ["queued", "working", "cancelled"],
                       ["queued", "interrupted"], ["queued", "working", "interrupted"]]
        }
        return allowed.contains(stages) && rows.enumerated().allSatisfy { offset, event in
            event.seq == offset + 1 &&
                (event.stage == "checksum_complete" ? event.result?.valid == true : event.result == nil)
        }
    }
}
