import SwiftUI
import SwiftTerm
import UIKit

/// A shell on a server, full screen: tmux's "shell" session there -- the
/// same one the desktop's Servers tab opens -- through the agent's
/// /terminal WebSocket. Leaving, or losing the connection, leaves the
/// session running; opening it again picks up where it was.
@MainActor
struct TerminalScreen: View {
    @EnvironmentObject private var model: AppModel
    @Environment(\.dismiss) private var dismiss
    @Environment(\.scenePhase) private var scenePhase
    let host: String
    @StateObject private var link = TerminalLink()

    var body: some View {
        NavigationStack {
            VStack(spacing: 0) {
                if let problem = link.problem {
                    HStack(spacing: 8) {
                        Circle().fill(Theme.hostDarkRing).frame(width: 6, height: 6)
                        Text(problem)
                            .font(Theme.ui(13))
                            .foregroundStyle(Theme.textSecondary)
                            .lineLimit(2)
                        Spacer(minLength: 8)
                        Button("Reconnect") { connect() }
                            .font(Theme.ui(14, weight: .semibold))
                            .foregroundStyle(Theme.textStrong)
                    }
                    .padding(.horizontal, 14)
                    .padding(.vertical, 8)
                    .background(Theme.surface)
                }
                TerminalHost(link: link)
                    .background(Color.black)
            }
            .background(Color.black)
            .navigationTitle(host)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar(.visible, for: .navigationBar)
            .toolbarBackground(Theme.header, for: .navigationBar)
            .toolbarBackground(.visible, for: .navigationBar)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Done") {
                        link.close()
                        dismiss()
                    }
                }
                ToolbarItem(placement: .principal) {
                    HStack(spacing: 6) {
                        Circle()
                            .fill(link.connected ? Theme.hostUp : Theme.textMeta)
                            .frame(width: 6, height: 6)
                        Text(host).font(Theme.mono(14, weight: .semibold))
                            .foregroundStyle(Theme.textStrong)
                    }
                }
            }
        }
        .onAppear { connect() }
        .onDisappear { link.close() }
        .onChange(of: scenePhase) { _, phase in
            // iOS takes the socket in the background; the session is still
            // there, so coming back is a reconnect, not a new shell.
            if phase == .active && !link.connected { connect() }
        }
    }

    private func connect() {
        guard let api = model.api else {
            link.problem = "Not paired"
            return
        }
        link.connect(api: api, host: host)
    }
}

/// The socket and the terminal view between them.
@MainActor
final class TerminalLink: NSObject, ObservableObject, TerminalViewDelegate {
    @Published var connected = false
    @Published var problem: String?

    let view: TerminalView = {
        let view = TerminalView(frame: CGRect(x: 0, y: 0, width: 400, height: 600))
        view.font = UIFont.monospacedSystemFont(ofSize: 13, weight: .regular)
        view.nativeBackgroundColor = .black
        view.nativeForegroundColor = UIColor(white: 0.9, alpha: 1)
        return view
    }()

    private var task: URLSessionWebSocketTask?
    private var pinger: Task<Void, Never>?
    private var generation = 0

    override init() {
        super.init()
        view.terminalDelegate = self
    }

    func connect(api: ConnAPI, host: String) {
        close()
        generation += 1
        let mine = generation
        problem = nil
        let terminal = view.getTerminal()
        let socket: URLSessionWebSocketTask
        do {
            socket = try api.terminalTask(host: host, cols: max(terminal.cols, 20),
                                          rows: max(terminal.rows, 5))
        } catch {
            problem = "Could not open: \(error.localizedDescription)"
            return
        }
        task = socket
        socket.resume()
        connected = true
        receive(socket, generation: mine)
        sendSize()
        pinger = Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 20_000_000_000)
                guard let self, !Task.isCancelled, self.generation == mine else { return }
                socket.sendPing { _ in }
            }
        }
        _ = view.becomeFirstResponder()
    }

    func close() {
        pinger?.cancel()
        pinger = nil
        task?.cancel(with: .normalClosure, reason: nil)
        task = nil
        connected = false
    }

    private func receive(_ socket: URLSessionWebSocketTask, generation mine: Int) {
        socket.receive { [weak self] result in
            Task { @MainActor in
                guard let self, self.generation == mine else { return }
                switch result {
                case .success(let message):
                    switch message {
                    case .data(let data):
                        self.view.feed(byteArray: ArraySlice([UInt8](data)))
                    case .string(let text):
                        self.view.feed(text: text)
                    @unknown default:
                        break
                    }
                    self.receive(socket, generation: mine)
                case .failure(let error):
                    self.connected = false
                    self.task = nil
                    self.pinger?.cancel()
                    if (error as NSError).code != NSURLErrorCancelled {
                        self.problem = "Disconnected (\(error.localizedDescription)). The shell is still running."
                    }
                }
            }
        }
    }

    private func sendSize() {
        let terminal = view.getTerminal()
        let message = "{\"type\":\"resize\",\"cols\":\(terminal.cols),\"rows\":\(terminal.rows)}"
        task?.send(.string(message)) { _ in }
    }

    // MARK: TerminalViewDelegate

    nonisolated func send(source: TerminalView, data: ArraySlice<UInt8>) {
        let bytes = Data(data)
        Task { @MainActor in
            self.task?.send(.data(bytes)) { _ in }
        }
    }

    nonisolated func sizeChanged(source: TerminalView, newCols: Int, newRows: Int) {
        Task { @MainActor in self.sendSize() }
    }

    nonisolated func setTerminalTitle(source: TerminalView, title: String) {}
    nonisolated func hostCurrentDirectoryUpdate(source: TerminalView, directory: String?) {}
    nonisolated func scrolled(source: TerminalView, position: Double) {}
    nonisolated func requestOpenLink(source: TerminalView, link: String, params: [String: String]) {
        if let url = URL(string: link) {
            Task { @MainActor in UIApplication.shared.open(url) }
        }
    }
    nonisolated func bell(source: TerminalView) {}
    nonisolated func clipboardCopy(source: TerminalView, content: Data) {
        if let text = String(data: content, encoding: .utf8) {
            Task { @MainActor in UIPasteboard.general.string = text }
        }
    }
    nonisolated func iTermContent(source: TerminalView, content: ArraySlice<UInt8>) {}
    nonisolated func rangeChanged(source: TerminalView, startY: Int, endY: Int) {}
}

/// SwiftTerm's view in SwiftUI. It brings its own key row above the
/// keyboard: Esc, Ctrl, Tab, the arrows.
struct TerminalHost: UIViewRepresentable {
    let link: TerminalLink

    func makeUIView(context: Context) -> TerminalView { link.view }
    func updateUIView(_ uiView: TerminalView, context: Context) {}
}
