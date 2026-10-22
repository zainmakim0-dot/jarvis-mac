import AppKit
import SwiftUI

@main
enum Main {
    static func main() {
        let args = CommandLine.arguments
        let app = NSApplication.shared
        app.setActivationPolicy(.accessory)

        if let i = args.firstIndex(of: "--snapshot") {
            let dir = args.count > i + 1 && !args[i + 1].hasPrefix("--") ? args[i + 1] : "snapshots"
            let delegate = ToolDelegate {
                await Snapshot.run(dir: dir, sample: args.contains("--sample"), liveAsk: !args.contains("--fast"))
            }
            app.delegate = delegate
            app.run()
            return
        }
        if args.contains("--selftest") {
            let delegate = ToolDelegate { await SelfTest.run(full: args.contains("--full")) ? 0 : 1 }
            app.delegate = delegate
            app.run()
            return
        }

        // One Jarvis at a time: a second launch just opens the running one's panel.
        let me = ProcessInfo.processInfo.processIdentifier
        if let id = Bundle.main.bundleIdentifier,
           let other = NSRunningApplication.runningApplications(withBundleIdentifier: id).first(where: { $0.processIdentifier != me }) {
            other.activate()
            exit(0)
        }

        let delegate = AppDelegate()
        app.delegate = delegate
        app.run()
    }
}

/// Runs a command-line tool mode (--snapshot, --selftest) inside a live NSApplication, then exits.
final class ToolDelegate: NSObject, NSApplicationDelegate {
    let work: @MainActor () async -> Int32
    init(_ work: @escaping @MainActor () async -> Int32) { self.work = work }

    func applicationDidFinishLaunching(_ notification: Notification) {
        Task { @MainActor in
            let code = await work()
            exit(code)
        }
    }
}

@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate {
    private var api: API!
    private var backend: Backend!
    private var model: AppModel!
    private var statusItem: StatusItemController!
    private var panel: PanelController!
    private let notifier = Notifier()
    private var signalSources: [DispatchSourceSignal] = []

    func applicationDidFinishLaunching(_ notification: Notification) {
        installEditMenu()
        api = API(port: Paths.port)
        backend = Backend(api: api)
        model = AppModel(api: api, backend: backend)
        notifier.setUp()
        model.notifier = notifier

        statusItem = StatusItemController(model: model)
        panel = PanelController(model: model, statusItem: statusItem.item)
        statusItem.onToggle = { [weak self] in self?.panel.toggle() }
        statusItem.onOpen = { [weak self] in self?.panel.show() }
        statusItem.onTakeOver = { [weak self] in
            self?.panel.show(section: .tasks)
            self?.model.focusTakeover()
        }
        model.onTakeoverStart = { [weak self] in
            // The panel must not be in the way, and the app Jarvis works in must be in front again.
            self?.panel.close()
            NSApp.hide(nil)
            self?.statusItem.update()
        }
        notifier.onOpen = { [weak self] section in self?.panel.show(section: section) }
        notifier.visibleSection = { [weak self] in
            guard let self, self.panel.isShown else { return nil }
            return self.model.section
        }
        model.onStatusChange = { [weak self] in self?.statusItem.update() }

        backend.onChange = { [weak self] state in
            guard let self else { return }
            self.model.backendState = state
            self.statusItem.update()
            if state.isReady {
                self.model.invalidate("status", "today", "tasks", "settings")
                Task {
                    await self.model.unlockGmail()
                    await self.model.refreshStatus()
                    self.model.settings = try? await self.api.get("/api/settings")
                }
            }
        }
        backend.start()
        model.startPolling()
        installSignalHandlers()
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        panel.show()
        return false
    }

    /// jarvis://today | ask[?q=…] | tasks | settings | new-task | takeover[?goal=…] | menu — open the panel there
    /// (scripts, Shortcuts). takeover only fills in the goal: you press Take Over yourself, so a link can never
    /// start driving your Mac on its own.
    func application(_ application: NSApplication, open urls: [URL]) {
        for url in urls where url.scheme == "jarvis" {
            let target = (url.host ?? url.path).trimmingCharacters(in: CharacterSet(charactersIn: "/"))
            if target == "menu" {
                DispatchQueue.main.async { self.statusItem.showMenu() }
                continue
            }
            if target == "new-task" {
                panel.show(section: .tasks)
                model.push(.newTask)
            } else if target == "takeover" {
                let goal = URLComponents(url: url, resolvingAgainstBaseURL: false)?
                    .queryItems?.first(where: { $0.name == "goal" })?.value
                panel.show(section: .tasks)
                if let goal, !goal.isEmpty { model.suggestTakeoverFromLink(goal) } else { model.focusTakeover() }
            } else {
                panel.show(section: PanelSection(rawValue: target) ?? .today)
            }
            if target == "ask", let q = URLComponents(url: url, resolvingAgainstBaseURL: false)?
                .queryItems?.first(where: { $0.name == "q" })?.value, !q.isEmpty {
                model.ask(q)
            }
        }
    }

    func applicationDidBecomeActive(_ notification: Notification) {
        model?.refreshLoginItem()
    }

    func applicationWillTerminate(_ notification: Notification) {
        backend?.stop()
    }

    /// `kill <pid>` or Ctrl-C quits cleanly, taking the backend child down with us.
    private func installSignalHandlers() {
        for sig in [SIGTERM, SIGINT, SIGHUP] {
            signal(sig, SIG_IGN)
            let src = DispatchSource.makeSignalSource(signal: sig, queue: .main)
            src.setEventHandler { NSApp.terminate(nil) }
            src.resume()
            signalSources.append(src)
        }
    }
}

/// A menu bar app has no menu bar of its own, and without an Edit menu macOS doesn't route ⌘X/⌘C/⌘V/⌘A/⌘Z
/// to text fields. This menu is never shown; it only gives those shortcuts somewhere to go.
@MainActor
func installEditMenu() {
    let main = NSMenu()
    let appItem = NSMenuItem()
    let appMenu = NSMenu()
    appMenu.addItem(withTitle: "Quit Jarvis", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
    appItem.submenu = appMenu
    main.addItem(appItem)
    let editItem = NSMenuItem()
    let edit = NSMenu(title: "Edit")
    edit.addItem(withTitle: "Undo", action: Selector(("undo:")), keyEquivalent: "z")
    let redo = edit.addItem(withTitle: "Redo", action: Selector(("redo:")), keyEquivalent: "z")
    redo.keyEquivalentModifierMask = [.command, .shift]
    edit.addItem(.separator())
    edit.addItem(withTitle: "Cut", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
    edit.addItem(withTitle: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
    edit.addItem(withTitle: "Paste", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
    edit.addItem(withTitle: "Select All", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
    editItem.submenu = edit
    main.addItem(editItem)
    NSApp.mainMenu = main
}
