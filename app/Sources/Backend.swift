import AppKit
import Foundation

/// Where Sentient keeps its data and code.
enum Paths {
    /// SENTIENT_HOME if set, else ~/Library/Application Support/Sentient (same rule as config.home()).
    static var home: URL {
        if let h = ProcessInfo.processInfo.environment["SENTIENT_HOME"], !h.isEmpty {
            return URL(fileURLWithPath: (h as NSString).expandingTildeInPath)
        }
        return FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/Application Support/Sentient")
    }

    /// The Python project. Baked into Info.plist by build.sh; SENTIENT_REPO overrides it.
    static var repo: URL {
        if let r = ProcessInfo.processInfo.environment["SENTIENT_REPO"], !r.isEmpty {
            return URL(fileURLWithPath: (r as NSString).expandingTildeInPath)
        }
        if let r = Bundle.main.object(forInfoDictionaryKey: "SentientRepo") as? String, !r.isEmpty,
           !r.hasPrefix("__") {
            return URL(fileURLWithPath: r)
        }
        return FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("sentient")
    }

    static var executable: URL { repo.appendingPathComponent(".venv/bin/sentient") }
    static var logs: URL { home.appendingPathComponent("logs") }
    static var backendLog: URL { logs.appendingPathComponent("backend.log") }

    /// server.port from settings.json, default 8777.
    static var port: Int {
        let url = home.appendingPathComponent("settings.json")
        if let data = try? Data(contentsOf: url),
           let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
           let server = obj["server"] as? [String: Any] {
            if let p = server["port"] as? Int, (1024...65535).contains(p) { return p }
            if let p = server["port"] as? Double, (1024...65535).contains(Int(p)) { return Int(p) }
        }
        return 8777
    }
}

/// Starts and watches `sentient backend --supervised`.
///
/// If something already answers on 127.0.0.1:<port> it is used as is. Otherwise the backend runs as
/// our child process, so macOS attributes its Full Disk Access / Accessibility use to Sentient.app;
/// its output goes to <home>/logs/backend.log. It is restarted with backoff if it exits unexpectedly
/// and terminated when the app quits (with --supervised it also exits by itself if we die).
@MainActor
final class Backend {
    enum State: Equatable {
        case starting(String)
        case ready(external: Bool)
        case failed(title: String, message: String, hint: String?)

        var isReady: Bool { if case .ready = self { return true } else { return false } }
    }

    private(set) var state: State = .starting("Starting Sentient…") {
        didSet { if state != oldValue { onChange?(state) } }
    }
    var onChange: ((State) -> Void)?

    let api: API
    private var process: Process?
    private var logHandle: FileHandle?
    private var launchedAt = Date.distantPast
    private var sawReady = false
    private var failuresBeforeReady = 0
    private var restartDelay: TimeInterval = 1
    private var restartWork: DispatchWorkItem?
    private var readyTimeout: DispatchWorkItem?
    private var quitting = false
    private var probing = false
    private(set) var lastExitReason: String?

    init(api: API) {
        self.api = api
    }

    var ownsProcess: Bool { process?.isRunning == true }
    var pid: Int32? { process?.isRunning == true ? process?.processIdentifier : nil }

    // MARK: Lifecycle

    func start() {
        guard !quitting, !probing, process?.isRunning != true else { return }
        restartWork?.cancel()
        api.port = Paths.port
        if case .failed = state { state = .starting("Starting Sentient…") }
        probing = true
        Task {
            let up = await Backend.probe(api)
            probing = false
            if up {
                log("Using the Sentient backend already running on 127.0.0.1:\(api.port)")
                state = .ready(external: true)
                failuresBeforeReady = 0
            } else {
                spawn()
            }
        }
    }

    /// Retry from the error state (resets the backoff).
    func retry() {
        failuresBeforeReady = 0
        restartDelay = 1
        state = .starting("Starting Sentient…")
        start()
    }

    /// The API stopped answering. If we don't own a running backend, start one.
    func connectionLost() {
        guard !quitting, state.isReady else { return }
        if process?.isRunning == true { return }   // our child is alive (busy); its exit handler covers crashes
        state = .starting("Reconnecting to Sentient…")
        start()
    }

    /// SIGTERM the child and wait for it (up to `timeout`), then SIGKILL. Synchronous: called on quit.
    func stop(timeout: TimeInterval = 4) {
        quitting = true
        restartWork?.cancel()
        readyTimeout?.cancel()
        guard let p = process, p.isRunning else { return }
        log("Stopping the backend (pid \(p.processIdentifier))")
        p.terminate()
        let deadline = Date().addingTimeInterval(timeout)
        while p.isRunning && Date() < deadline { usleep(50_000) }
        if p.isRunning {
            kill(p.processIdentifier, SIGKILL)
            log("Backend didn't stop in time; killed it")
        }
    }

    // MARK: Spawning

    private func spawn() {
        let exe = Paths.executable
        guard FileManager.default.isExecutableFile(atPath: exe.path) else {
            state = .failed(title: "Sentient's engine isn't installed",
                            message: "There is no Python environment at \(Paths.repo.path)/.venv.",
                            hint: "cd \(Paths.repo.path) && uv sync")
            return
        }
        try? FileManager.default.createDirectory(at: Paths.logs, withIntermediateDirectories: true)
        openLog()
        state = .starting(sawReady ? "Restarting Sentient…" : "Starting Sentient…")

        let p = Process()
        p.executableURL = exe
        p.arguments = ["backend", "--supervised"]
        p.currentDirectoryURL = Paths.repo
        var env = ProcessInfo.processInfo.environment     // passes SENTIENT_HOME / SENTIENT_NOW through
        env["PYTHONUNBUFFERED"] = "1"
        env["SENTIENT_APP"] = "1"        // macOS attributes the engine's permissions to Sentient.app
        env.removeValue(forKey: "TERM_PROGRAM")
        let extra = ["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"]
        let path = (env["PATH"] ?? "").split(separator: ":").map(String.init)
        env["PATH"] = (path + extra.filter { !path.contains($0) }).joined(separator: ":")
        p.environment = env

        let pipe = Pipe()
        p.standardOutput = pipe
        p.standardError = pipe
        p.standardInput = FileHandle.nullDevice
        let handle = logHandle
        let scanner = ReadyScanner()
        pipe.fileHandleForReading.readabilityHandler = { [weak self] fh in
            let data = fh.availableData
            if data.isEmpty { fh.readabilityHandler = nil; return }
            handle?.write(data)
            if let port = scanner.feed(data) {
                DispatchQueue.main.async { self?.didBecomeReady(port: port) }
            }
            if let line = scanner.lastLine {
                DispatchQueue.main.async { self?.lastExitReason = line }
            }
        }
        p.terminationHandler = { [weak self] proc in
            let status = proc.terminationStatus
            let reason = proc.terminationReason
            DispatchQueue.main.async { self?.didExit(proc, status: status, signaled: reason == .uncaughtSignal) }
        }
        do {
            try p.run()
        } catch {
            state = .failed(title: "Couldn't start Sentient's engine", message: error.localizedDescription,
                            hint: "cd \(Paths.repo.path) && uv sync")
            return
        }
        process = p
        launchedAt = Date()
        lastExitReason = nil
        log("Started backend pid \(p.processIdentifier): \(exe.path) backend --supervised")

        readyTimeout?.cancel()
        let work = DispatchWorkItem { [weak self] in
            guard let self, let proc = self.process, proc === p, proc.isRunning, !self.state.isReady else { return }
            self.log("Backend didn't report READY within 120 s; stopping it")
            proc.terminate()
        }
        readyTimeout = work
        DispatchQueue.main.asyncAfter(deadline: .now() + 120, execute: work)
    }

    private func didBecomeReady(port: Int) {
        readyTimeout?.cancel()
        if port != api.port { api.port = port }
        sawReady = true
        failuresBeforeReady = 0
        state = .ready(external: false)
        // A backend that stays up for a minute resets the restart backoff.
        DispatchQueue.main.asyncAfter(deadline: .now() + 60) { [weak self] in
            if self?.process?.isRunning == true { self?.restartDelay = 1 }
        }
    }

    private func didExit(_ proc: Process, status: Int32, signaled: Bool) {
        guard proc === process else { return }
        readyTimeout?.cancel()
        let wasReady = state.isReady
        process = nil
        let tail = Backend.logTail(lines: 12)
        log("Backend exited with \(signaled ? "signal" : "status") \(status)")
        try? logHandle?.close()
        logHandle = nil
        if quitting { return }

        // Another backend took the port in the meantime: use it.
        if tail.contains("already listening") {
            Task {
                if await Backend.probe(api) {
                    state = .ready(external: true)
                } else {
                    scheduleRestart(after: wasReady)
                }
            }
            return
        }
        if !wasReady { failuresBeforeReady += 1 }
        if failuresBeforeReady >= 4 {
            let lastLine = tail.split(separator: "\n").map(String.init)
                .last(where: { !$0.trimmingCharacters(in: .whitespaces).isEmpty && !$0.hasPrefix("===") }) ?? ""
            let hint: String? = (tail.contains("ModuleNotFoundError") || tail.contains("No module named"))
                ? "cd \(Paths.repo.path) && uv sync" : nil
            state = .failed(title: "Sentient's engine couldn't start",
                            message: lastLine.isEmpty ? "It exited with status \(status)." : lastLine,
                            hint: hint)
            return
        }
        scheduleRestart(after: wasReady)
    }

    private func scheduleRestart(after wasReady: Bool) {
        let delay = restartDelay
        restartDelay = min(restartDelay * 2, 30)
        state = .starting(wasReady ? "Sentient stopped unexpectedly. Restarting…" : "Starting Sentient…")
        let work = DispatchWorkItem { [weak self] in self?.start() }
        restartWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: work)
    }

    // MARK: Log

    private func openLog() {
        let url = Paths.backendLog
        if let attrs = try? FileManager.default.attributesOfItem(atPath: url.path),
           let size = attrs[.size] as? Int, size > 5_000_000 {
            let old = url.deletingPathExtension().appendingPathExtension("1.log")
            try? FileManager.default.removeItem(at: old)
            try? FileManager.default.moveItem(at: url, to: old)
        }
        if !FileManager.default.fileExists(atPath: url.path) {
            FileManager.default.createFile(atPath: url.path, contents: nil)
        }
        logHandle = try? FileHandle(forWritingTo: url)
        _ = try? logHandle?.seekToEnd()
    }

    private func log(_ message: String) {
        let line = "=== \(ISO8601DateFormatter().string(from: Date())) Sentient.app: \(message)\n"
        if let h = logHandle {
            h.write(Data(line.utf8))
        } else {
            try? FileManager.default.createDirectory(at: Paths.logs, withIntermediateDirectories: true)
            if let h = try? FileHandle(forWritingTo: Paths.backendLog) {
                _ = try? h.seekToEnd(); h.write(Data(line.utf8)); try? h.close()
            } else {
                FileManager.default.createFile(atPath: Paths.backendLog.path, contents: Data(line.utf8))
            }
        }
    }

    static func logTail(lines: Int) -> String {
        guard let h = try? FileHandle(forReadingFrom: Paths.backendLog) else { return "" }
        defer { try? h.close() }
        let size = (try? h.seekToEnd()) ?? 0
        let start = size > 16_384 ? size - 16_384 : 0
        try? h.seek(toOffset: start)
        let text = String(decoding: h.readDataToEndOfFile(), as: UTF8.self)
        return text.split(separator: "\n", omittingEmptySubsequences: false).suffix(lines).joined(separator: "\n")
    }

    func showLog() {
        if !FileManager.default.fileExists(atPath: Paths.backendLog.path) {
            try? FileManager.default.createDirectory(at: Paths.logs, withIntermediateDirectories: true)
            FileManager.default.createFile(atPath: Paths.backendLog.path, contents: Data("No log yet.\n".utf8))
        }
        let console = URL(fileURLWithPath: "/System/Applications/Utilities/Console.app")
        if FileManager.default.fileExists(atPath: console.path) {
            NSWorkspace.shared.open([Paths.backendLog], withApplicationAt: console,
                                    configuration: NSWorkspace.OpenConfiguration())
        } else {
            NSWorkspace.shared.open(Paths.backendLog)
        }
    }

    /// Does a Sentient API answer on the configured port?
    nonisolated static func probe(_ api: API) async -> Bool {
        do {
            let s: Status = try await api.get("/api/status?full=false", timeout: 2)
            return s.counts != nil || s.home != nil
        } catch {
            return false
        }
    }
}

/// Scans backend output for `READY 127.0.0.1:<port>` across chunk boundaries.
final class ReadyScanner: @unchecked Sendable {
    private var buffer = ""
    private var done = false
    private(set) var lastLine: String?

    func feed(_ data: Data) -> Int? {
        buffer += String(decoding: data, as: UTF8.self)
        var found: Int?
        while let nl = buffer.firstIndex(of: "\n") {
            let line = String(buffer[..<nl]).trimmingCharacters(in: .whitespaces)
            buffer = String(buffer[buffer.index(after: nl)...])
            if !line.isEmpty { lastLine = line }
            if !done, line.hasPrefix("READY "), let p = line.split(separator: ":").last.flatMap({ Int($0) }) {
                done = true
                found = p
            }
        }
        if buffer.count > 8192 { buffer = String(buffer.suffix(1024)) }
        return found
    }
}
