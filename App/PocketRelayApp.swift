import SwiftUI

@main
struct PocketRelayApp: App {
    var body: some Scene {
        WindowGroup { ConnectionCheckView() }
    }
}

private enum CheckPhase: Equatable {
    case ready, checking, passed, failed

    var detail: String {
        switch self {
        case .ready: return "尚未测试"
        case .checking: return "测试中…"
        case .passed: return "模拟连接通过"
        case .failed: return "模拟连接失败"
        }
    }
}

struct ConnectionCheckView: View {
    @State private var phase: CheckPhase = .ready
    private let simulateFailure = ProcessInfo.processInfo.arguments.contains("--mock-failure")

    var body: some View {
        NavigationView {
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    Label("模拟模式", systemImage: "testtube.2")
                        .font(.headline)
                    Text("这项测试不会访问网络，也不会启动 Codex。")
                        .foregroundColor(.secondary)
                    Text(phase.detail)
                        .accessibilityIdentifier("connection.status")
                    Button("连接测试") {
                        phase = .checking
                        Task { @MainActor in
                            await Task.yield()
                            phase = simulateFailure ? .failed : .passed
                        }
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(phase == .checking)
                    .accessibilityIdentifier("connection.run")
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding()
            }
            .navigationTitle("Pocket Relay")
            .navigationBarTitleDisplayMode(.inline)
        }
        .navigationViewStyle(.stack)
    }
}
