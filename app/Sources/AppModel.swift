import AppKit
import Foundation
import Observation
import ServiceManagement
import SwiftUI

enum PanelSection: String, CaseIterable, Identifiable {
    case today, ask, tasks, settings
    var id: String { rawValue }

    var title: String {
        switch self {
        case .today: return "Today"
        case .ask: return "Ask"
        case .tasks: return "Tasks"
        case .settings: return "Settings"
        }
    }

    var symbol: String {
        switch self {
        case .today: return "sun.horizon"
        case .ask: return "bubble.left.and.text.bubble.right"
        case .tasks: return "checklist"
        case .settings: return "gearshape"
        }
    }
}

enum Route: Hashable {
    case item(Int)
    case document(title: String, markdown: String, file: String?)
    case newTask
}

struct AskTurn: Identifiable, Hashable {
    let id = UUID()
    let question: String
    var result: AskResult?
    var error: String?
    var cancelled = false
    var started = Date()
    var finished: Date?
}

struct Toast: Identifiable, Equatable {
    let id = UUID()
    let symbol: String
    let text: String
    var section: PanelSection? = nil
}

struct DraftBox {
    var thread = ""
    var recipient = ""
    var kind = "message"
    var busy = false
    var result: DraftResult?
    var error: String?
}

/// Everything the panel and the status item show, plus the actions they can take.
@Observable
@MainActor
final class AppModel {
    let api: API
    @ObservationIgnored let backend: Backend?
    @ObservationIgnored var notifier: Notifier?
    @ObservationIgnored var onStatusChange: (() -> Void)?
    @ObservationIgnored var onClosePanel: (() -> Void)?
    /// Take Over started (or a takeover step was approved): get the panel out of the way.
    @ObservationIgnored var onTakeoverStart: (() -> Void)?

    var backendState: Backend.State = .starting("Starting Jarvis…")

    // Navigation
    var section: PanelSection = .today
    var routes: [Route] = []
    var panelOpen = false { didSet { if panelOpen { wake() } } }
    var focusAskToken = 0
    var focusTakeoverToken = 0

    // Data
    var status: Status?
    var fullStatus: Status?
    var briefing: BriefingResponse?
    var cards: [Card]?
    var tasks: [TaskInfo]?
    var taskDetails: [Int: TaskInfo] = [:]
    var workflows: [Workflow]?
    var profile: [ProfileFact]?
    var settings: SettingsResponse?
    var runCurrent: RunCurrent?
    var voice: VoiceResponse?
    var doubletap: DoubleTapStatus?
    var items: [Int: Item] = [:]
    var newCardCount = 0
    var serverOffset: Double = 0

    // Feedback
    var errors: [String: String] = [:]
    var toast: Toast?
    var cardBusy: Set<Int> = []
    var cardStarted: [Int: Int] = [:]
    var taskBusy: Set<Int> = []
    var expandedTasks: Set<Int> = []
    var voiceRebuilding = false
    var takeoverGoal = "" { didSet { if takeoverGoal != linkGoal { linkGoal = nil } } }
    /// The goal text exactly as a jarvis:// link filled it in (nil once you edit it or it's started).
    var linkGoal: String?
    var unfocusTakeoverToken = 0
    var linkGoalArmed = true
    var takeoverStarting = false
    var watching: Set<Int> = []
    var draft = DraftBox()
    var savedCard: SavedCard?
    var cardLoaded = false
    var cardSaving = false
    /// The app that was in front before Jarvis (the panel) — "Fill this form" targets it when it's a browser.
    var previousAppName: String?
    var previousAppBundle: String?
    @ObservationIgnored private var activationObserver: Any?
    var loginItemEnabled = SMAppService.mainApp.status == .enabled
    var loginItemNeedsApproval = SMAppService.mainApp.status == .requiresApproval

    // Ask
    var askTurns: [AskTurn] = []
    var askInput = ""
    @ObservationIgnored private var askTask: Task<Void, Never>?
    var asking = false

    // Polling
    @ObservationIgnored private var pollTask: Task<Void, Never>?
    @ObservationIgnored private var wakeRequested = false
    @ObservationIgnored private var failures = 0
    @ObservationIgnored private var last: [String: Date] = [:]
    @ObservationIgnored private var lastCardsOpen: Int?
    @ObservationIgnored private var seenMarkedAt: Date?
    @ObservationIgnored var isStatic = false

    init(api: API, backend: Backend?) {
        self.api = api
        self.backend = backend
        trackFrontApp()
    }

    /// Remember the last app (other than Jarvis) that came to the front.
    private func trackFrontApp() {
        if let front = NSWorkspace.shared.frontmostApplication, front.bundleIdentifier != Bundle.main.bundleIdentifier {
            previousAppName = front.localizedName
            previousAppBundle = front.bundleIdentifier
        }
        activationObserver = NSWorkspace.shared.notificationCenter.addObserver(
            forName: NSWorkspace.didActivateApplicationNotification, object: nil, queue: .main) { [weak self] note in
            let app = note.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication
            let name = app?.localizedName, bundle = app?.bundleIdentifier
            MainActor.assumeIsolated {
                guard let self, let bundle, bundle != Bundle.main.bundleIdentifier, bundle != "local.jarvis" else { return }
                self.previousAppName = name
                self.previousAppBundle = bundle
            }
        }
    }

    /// Browsers Fill with Jarvis works in (bundle ids, lowercased; jarvis/fill/watcher.py BROWSERS).
    static let browserBundles: Set<String> = [
        "com.apple.safari", "com.apple.safaritechnologypreview", "com.google.chrome", "com.google.chrome.beta",
        "com.google.chrome.dev", "com.google.chrome.canary", "company.thebrowser.browser", "com.brave.browser",
        "com.brave.browser.beta", "com.brave.browser.nightly", "com.microsoft.edgemac", "com.microsoft.edgemac.beta",
        "com.microsoft.edgemac.dev", "com.microsoft.edgemac.canary", "org.mozilla.firefox",
        "org.mozilla.firefoxdeveloperedition", "org.mozilla.nightly", "com.kagi.kagimacos", "com.kagi.kagimacos.rc",
        "com.vivaldi.vivaldi", "org.chromium.chromium",
    ]

    /// The browser you were in before opening Jarvis, if it was one.
    var previousBrowser: String? {
        guard let b = previousAppBundle?.lowercased(), Self.browserBundles.contains(b) else { return nil }
        return previousAppName
    }

    var fillEnabled: Bool { settings?.settings.fill?.enabled ?? status?.fill?.enabled ?? true }

    var now: Double { Date().timeIntervalSince1970 + serverOffset }
    var isReady: Bool { backendState.isReady }

    var approvalsCount: Int { status?.counts?.approvals ?? 0 }
    var runActive: Bool { (status?.run_active ?? false) || (runCurrent?.running ?? false) || runCurrent?.external != nil }
    var agentActive: Bool { (status?.counts?.tasks_active ?? 0) > 0 }
    var backgroundCount: Int { status?.background?.active ?? 0 }
    var takeover: TakeoverState? { status?.takeover }
    var takeoverActive: Bool { takeover?.active ?? false }

    // MARK: - Navigation

    func show(_ s: PanelSection) {
        routes = []
        if section != s {
            section = s
        }
        wake()
    }

    func push(_ r: Route) {
        withAnimation(.easeOut(duration: 0.18)) { routes.append(r) }
        if case .item(let id) = r, items[id] == nil { Task { await loadItem(id) } }
        if case .newTask = r, workflows == nil { Task { await loadWorkflows() } }
    }

    func pop() {
        guard !routes.isEmpty else { return }
        withAnimation(.easeOut(duration: 0.18)) { _ = routes.removeLast() }
    }

    func focusAsk() {
        show(.ask)
        focusAskToken += 1
    }

    func flash(_ text: String, symbol: String = "checkmark.circle.fill", section: PanelSection? = nil) {
        let t = Toast(symbol: symbol, text: text, section: section)
        withAnimation(.easeOut(duration: 0.2)) { toast = t }
        DispatchQueue.main.asyncAfter(deadline: .now() + 5) { [weak self] in
            guard let self, self.toast?.id == t.id else { return }
            withAnimation(.easeIn(duration: 0.2)) { self.toast = nil }
        }
    }

    // MARK: - Polling

    func startPolling() {
        guard pollTask == nil, !isStatic else { return }
        pollTask = Task { [weak self] in
            while !Task.isCancelled {
                guard let self else { return }
                if self.isReady { await self.tick() }
                let interval: Double
                if !self.isReady { interval = 2 }
                else if self.failures > 0 { interval = min(30, pow(2, Double(self.failures))) }
                else { interval = (self.panelOpen || self.takeoverActive) ? 1.5 : 10 }
                await self.sleep(interval)
            }
        }
    }

    private func sleep(_ seconds: Double) async {
        let end = Date().addingTimeInterval(seconds)
        while Date() < end {
            if wakeRequested { wakeRequested = false; return }
            try? await Task.sleep(nanoseconds: 250_000_000)
        }
    }

    func wake() { wakeRequested = true }

    private func due(_ key: String, _ every: Double) -> Bool {
        if let t = last[key], Date().timeIntervalSince(t) < every { return false }
        last[key] = Date()
        return true
    }

    func invalidate(_ keys: String...) { for k in keys { last[k] = nil }; wake() }

    private func tick() async {
        if due("status", takeoverActive ? 1.4 : panelOpen ? 3 : 9.5) { await refreshStatus() }
        guard isReady, failures == 0 else { return }
        if backgroundCount > 0 || notifier?.tracking == true, due("bgtasks", 5),
           let r: TasksResponse = try? await api.get("/api/tasks?limit=30") {
            notifier?.observeFinished(r.tasks)
        }
        if due("approvals", 60) || (status?.counts?.approvals ?? 0) != (lastApprovalCount ?? -1) {
            lastApprovalCount = status?.counts?.approvals ?? 0
            await checkApprovals()
        }
        guard panelOpen else { return }
        if runActive, due("run", 1.5) { await refreshRun() }
        switch section {
        case .today:
            if due("today", 20) { await refreshToday() }
            if (status?.counts?.items ?? 1) == 0, due("setup", 8) { await refreshStatus(full: true) }  // setup checklist
            markCardsSeen()
        case .tasks:
            if due("tasks", 3) { await refreshTasks() }
            if due("taskDetail", 1.5) {
                let live = (tasks ?? []).filter { $0.isActive || ($0.status == "awaiting_approval" && $0.pending?.type == "action") }
                for t in live.prefix(4) { await loadTask(t.id) }
                for id in expandedTasks where taskDetails[id] == nil { await loadTask(id) }
            }
        case .settings:
            if due("settings", 15) { await refreshSettings() }
        case .ask:
            break
        }
    }
    @ObservationIgnored private var lastApprovalCount: Int?

    private func handle(_ error: Error, area: String) {
        guard let e = error as? APIError else { errors[area] = error.localizedDescription; return }
        if e.isCancelled { return }
        if e.isConnection {
            failures += 1
            if failures >= 2 { backend?.connectionLost() }
            return
        }
        errors[area] = e.message
    }

    private func ok() {
        if failures > 0 { failures = 0 }
    }

    // MARK: - Loading

    func refreshStatus(full: Bool = false) async {
        do {
            let s: Status = try await api.get("/api/status?full=\(full ? "true" : "false")")
            ok()
            if let n = s.now { serverOffset = n - Date().timeIntervalSince1970 }
            status = s
            if full { fullStatus = s }
            if let fresh = s.counts?.cards_new {
                newCardCount = fresh                      // newer backends report it in the status poll
            } else if s.counts?.cards_open != lastCardsOpen || due("newcards", 60) {
                lastCardsOpen = s.counts?.cards_open
                if let r: CardsResponse = try? await api.get("/api/cards?status=new") { newCardCount = r.cards.count }
            }
            notifier?.observeRun(s.last_run, active: s.run_active ?? false)
            onStatusChange?()
        } catch {
            handle(error, area: "status")
            onStatusChange?()
        }
    }

    func refreshToday() async {
        async let b: BriefingResponse = api.get("/api/briefing")
        async let c: CardsResponse = api.get("/api/cards")
        do {
            let (bb, cc) = try await (b, c)
            ok()
            briefing = bb
            cards = cc.cards
            errors["today"] = nil
        } catch {
            handle(error, area: "today")
        }
    }

    func refreshTasks() async {
        do {
            let r: TasksResponse = try await api.get("/api/tasks?limit=60")
            ok()
            tasks = r.tasks
            errors["tasks"] = nil
            notifier?.observeApprovals(r.tasks)
        } catch {
            handle(error, area: "tasks")
        }
    }

    private func checkApprovals() async {
        if let r: TasksResponse = try? await api.get("/api/tasks?status=awaiting_approval") {
            notifier?.observeApprovals(r.tasks)
            if section == .tasks || tasks == nil { await refreshTasks() }
        }
    }

    func loadTask(_ id: Int) async {
        do {
            let t: TaskInfo = try await api.get("/api/tasks/\(id)")
            taskDetails[id] = t
            if let i = tasks?.firstIndex(where: { $0.id == id }) {
                var merged = t
                merged.step_count = t.steps?.count ?? tasks?[i].step_count
                merged.steps = nil
                if tasks?[i] != merged { tasks?[i] = merged }
            }
        } catch {
            handle(error, area: "tasks")
        }
    }

    func refreshSettings() async {
        await refreshStatus(full: true)
        async let st: SettingsResponse = api.get("/api/settings")
        async let pr: ProfileResponse = api.get("/api/profile")
        async let dt: DoubleTapStatus = api.get("/api/doubletap/status")
        async let rc: RunCurrent = api.get("/api/runs/current")
        async let cd: CardResponse = api.get("/api/fill/card")
        do {
            settings = try await st
            profile = try await pr.facts
            errors["settings"] = nil
        } catch {
            handle(error, area: "settings")
        }
        doubletap = try? await dt
        runCurrent = try? await rc
        if let c = try? await cd { savedCard = c.card; cardLoaded = true }
        if voice == nil { await loadVoice() }
        refreshLoginItem()
    }

    func refreshRun() async {
        do {
            let r: RunCurrent = try await api.get("/api/runs/current")
            let wasRunning = runCurrent?.running ?? false
            runCurrent = r
            if wasRunning && !r.running {
                invalidate("today", "status")
                if let err = r.error { errors["run"] = err }
            }
        } catch {
            handle(error, area: "run")
        }
    }

    func loadVoice() async {
        do {
            voice = try await api.get("/api/voice", timeout: 30)
            errors["voice"] = nil
        } catch {
            if let e = error as? APIError, !e.isConnection { errors["voice"] = e.message }
        }
    }

    func loadWorkflows() async {
        do {
            let r: WorkflowsResponse = try await api.get("/api/workflows")
            workflows = r.workflows
        } catch {
            handle(error, area: "newtask")
        }
    }

    func loadItem(_ id: Int) async {
        do {
            items[id] = try await api.get("/api/items/\(id)")
            errors["item"] = nil
        } catch {
            handle(error, area: "item")
        }
    }

    /// Everything, once (snapshots, first open).
    func loadAll() async {
        await refreshStatus(full: true)
        await refreshToday()
        await refreshTasks()
        await refreshSettings()
        await loadWorkflows()
        await refreshRun()
        for t in (tasks ?? []).prefix(8) { await loadTask(t.id) }
    }

    // MARK: - Cards

    private func markCardsSeen() {
        guard !isStatic, panelOpen, section == .today, routes.isEmpty, let cards else { return }
        let fresh = cards.filter { $0.status == "new" }
        guard !fresh.isEmpty else { return }
        if seenMarkedAt == nil { seenMarkedAt = Date(); return }       // seen for at least one tick
        guard Date().timeIntervalSince(seenMarkedAt!) > 2 else { return }
        seenMarkedAt = nil
        Task {
            for c in fresh {
                _ = try? await api.post("/api/cards/\(c.id)/status", ["status": "seen"], as: Ignored.self)
            }
            newCardCount = 0
            if let i = self.cards { self.cards = i.map { var c = $0; if c.status == "new" { c.status = "seen" }; return c } }
            onStatusChange?()
        }
    }

    func perform(_ card: Card, actionAt index: Int) {
        guard let action = card.actions?[safe: index] else { return }
        switch action.type ?? "" {
        case "ask":
            let q = (action.question ?? card.title).trimmingCharacters(in: .whitespacesAndNewlines)
            show(.ask)
            ask(q)
        case "open":
            _ = Task { try? await api.post("/api/cards/\(card.id)/actions/\(index)", as: Ignored.self) }
            let target = action.url ?? action.href
            let md = card.body_md ?? ""
            let isLocal = target.map { $0.hasPrefix("/") || $0.hasPrefix("~") || $0.hasPrefix("file:") } ?? true
            if isLocal, md.trimmingCharacters(in: .whitespaces).hasPrefix("#") {
                push(.document(title: Format.cleanTitle(card), markdown: md, file: target))
            } else if let target {
                openTarget(target)
            } else if !md.isEmpty {
                push(.document(title: Format.cleanTitle(card), markdown: md, file: nil))
            }
        case "dismiss":
            setCard(card, status: "dismissed", viaAction: index)
        case "task":
            cardBusy.insert(card.id)
            Task {
                defer { cardBusy.remove(card.id) }
                do {
                    let r: CardActionResult = try await api.post("/api/cards/\(card.id)/actions/\(index)", timeout: 30)
                    if let tid = r.task_id {
                        cardStarted[card.id] = tid
                        flash("Started “\(action.label ?? "task")”. Jarvis will ask before anything is submitted.",
                              symbol: "sparkles", section: .tasks)
                    }
                    invalidate("tasks", "status")
                } catch {
                    if let e = error as? APIError, !e.isCancelled {
                        errors["today"] = e.isConnection ? "Jarvis isn't reachable right now." : e.message
                    }
                }
            }
        default:
            break
        }
    }

    func setCard(_ card: Card, status: String, viaAction index: Int? = nil) {
        withAnimation(.easeOut(duration: 0.2)) { cards?.removeAll { $0.id == card.id } }
        Task {
            do {
                if let index {
                    _ = try await api.post("/api/cards/\(card.id)/actions/\(index)", as: Ignored.self)
                } else {
                    _ = try await api.post("/api/cards/\(card.id)/status", ["status": status], as: Ignored.self)
                }
                invalidate("status")
            } catch {
                handle(error, area: "today")
                await refreshToday()
            }
        }
    }

    // MARK: - Opening things

    /// Opens a URL or a local file path (artifacts are local files).
    func openTarget(_ target: String) {
        if target.hasPrefix("/api/") {
            // a file the engine serves from its artifacts folder: open the local copy instead
            if target.hasPrefix("/api/artifacts/"),
               let rel = String(target.dropFirst("/api/artifacts/".count)).removingPercentEncoding {
                SafeOpen.file(Paths.home.appendingPathComponent("artifacts").appendingPathComponent(rel), flash: { self.flash($0, symbol: $1) })
            }
            return
        }
        if target.hasPrefix("/") || target.hasPrefix("~") {
            SafeOpen.file(URL(fileURLWithPath: (target as NSString).expandingTildeInPath), flash: { self.flash($0, symbol: $1) })
            return
        }
        if let url = URL(string: target) { _ = SafeOpen.link(url) }
    }

    func handleLink(_ url: URL, citations: [Citation]) -> OpenURLAction.Result {
        if url.scheme == Markdown.citeScheme {
            let n = Int(url.host ?? "") ?? Int(url.lastPathComponent) ?? -1
            if let c = citations.first(where: { $0.n == n }), let id = c.item_id { push(.item(id)) }
            return .handled
        }
        return SafeOpen.link(url) ? .handled : .discarded
    }

    // MARK: - Ask

    func ask(_ question: String) {
        let q = question.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !q.isEmpty, !asking else { return }
        askInput = ""
        let turn = AskTurn(question: q)
        askTurns.append(turn)
        asking = true
        let id = turn.id
        askTask = Task {
            defer { asking = false; askTask = nil }
            do {
                let r: AskResult = try await api.post("/api/ask", ["question": q], timeout: 300)
                update(id) { $0.result = r; $0.finished = Date() }
            } catch let e as APIError where e.isCancelled {
                update(id) { $0.cancelled = true; $0.finished = Date() }
            } catch {
                let msg = (error as? APIError).map { $0.isConnection ? "Jarvis isn't reachable right now. Try again in a moment." : $0.message }
                    ?? error.localizedDescription
                update(id) { $0.error = msg; $0.finished = Date() }
            }
        }
    }

    func cancelAsk() { askTask?.cancel() }

    func clearConversation() {
        guard !asking else { return }
        askTurns = []
    }

    private func update(_ id: UUID, _ f: (inout AskTurn) -> Void) {
        if let i = askTurns.firstIndex(where: { $0.id == id }) { f(&askTurns[i]) }
    }

    // MARK: - Tasks

    func approve(_ task: TaskInfo, approved: Bool, note: String?) {
        taskBusy.insert(task.id)
        Task {
            defer { taskBusy.remove(task.id) }
            var body: [String: Any] = ["approved": approved]
            if let note, !note.trimmingCharacters(in: .whitespaces).isEmpty { body["note"] = note }
            do {
                let t: TaskInfo = try await api.post("/api/tasks/\(task.id)/approve", body, timeout: 30)
                taskDetails[t.id] = t
                if let i = tasks?.firstIndex(where: { $0.id == t.id }) { var m = t; m.steps = nil; tasks?[i] = m }
                notifier?.clearApproval(task.id)
                flash(approved ? (task.pending?.type == "question" ? "Answer sent" : "Approved. Jarvis is carrying on.")
                               : "Rejected. Nothing was submitted.",
                      symbol: approved ? "checkmark.circle.fill" : "hand.raised.fill")
                invalidate("tasks", "status")
                if approved && task.usesScreen { onTakeoverStart?() }   // give the screen back to Jarvis
            } catch {
                if let e = error as? APIError, !e.isCancelled {
                    errors["task-\(task.id)"] = e.isConnection ? "Jarvis isn't reachable right now." : e.message
                }
            }
        }
    }

    func cancel(_ task: TaskInfo) {
        taskBusy.insert(task.id)
        Task {
            defer { taskBusy.remove(task.id) }
            do {
                let t: TaskInfo = try await api.post("/api/tasks/\(task.id)/cancel")
                taskDetails[t.id] = t
                invalidate("tasks", "status")
            } catch {
                if let e = error as? APIError { errors["task-\(task.id)"] = e.message }
            }
        }
    }

    func createTask(kind: String, params: [String: String]) async -> String? {
        do {
            let t: TaskInfo = try await api.post("/api/tasks", ["kind": kind, "params": params], timeout: 30)
            tasks = [t] + (tasks ?? []).filter { $0.id != t.id }
            invalidate("tasks", "status")
            flash("Started “\(t.title ?? kind)”", symbol: "sparkles")
            return nil
        } catch {
            return (error as? APIError)?.message ?? error.localizedDescription
        }
    }

    // MARK: - Take Over

    func focusTakeover(goal: String? = nil) {
        if let goal { takeoverGoal = goal }
        show(.tasks)
        focusTakeoverToken += 1
    }

    /// A link may only suggest a goal: it is shown with a warning and the field is NOT focused,
    /// so a stray Return can't start it — you read it and press Take Over yourself.
    func suggestTakeoverFromLink(_ goal: String) {
        // no control or invisible formatting characters (bidi overrides, zero-width…): what you read is what runs
        let scalars = goal.unicodeScalars.map { s -> Character in
            switch s.properties.generalCategory {
            case .control, .format, .lineSeparator, .paragraphSeparator: return " "
            default: return Character(s)
            }
        }
        let clean = String(String(scalars).split(whereSeparator: { $0.isWhitespace }).joined(separator: " ").prefix(300))
        show(.tasks)
        guard !clean.isEmpty else { return }
        // never replace something you typed yourself, nor a link goal that is already waiting for you
        let typed = takeoverGoal.trimmingCharacters(in: .whitespacesAndNewlines)
        if !typed.isEmpty {
            flash(linkGoal == nil ? "A link suggested a Take Over goal; your own text was kept"
                                  : "Another link tried to change the Take Over goal; it was ignored", symbol: "link")
            return
        }
        takeoverGoal = clean
        linkGoal = clean
        unfocusTakeoverToken += 1
        // arm the button only after you've had a moment to read it
        linkGoalArmed = false
        Task { @MainActor in
            try? await Task.sleep(for: .seconds(2))
            if self.linkGoal == clean { self.linkGoalArmed = true }
        }
    }

    /// "Give Jarvis a task": the engine decides how (its own browser, the Mac app, or — only after you
    /// say yes — your screen) and works in the background while you keep using your Mac.
    func startTask(viaButton: Bool = false) {
        let goal = takeoverGoal.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !goal.isEmpty, !takeoverStarting else { return }
        guard linkGoal == nil || (viaButton && linkGoalArmed) else { return }
        takeoverStarting = true
        errors["takeover"] = nil
        Task {
            defer { takeoverStarting = false }
            do {
                let t: TaskInfo = try await api.post("/api/tasks", ["kind": "task", "params": ["goal": goal]], timeout: 45)
                takeoverGoal = ""
                tasks = [t] + (tasks ?? []).filter { $0.id != t.id }
                notifier?.track(t.id)
                let how: String
                switch t.mode {
                case "app": how = "Working in \(t.params?["app"]?.string ?? "the app") in the background"
                case "screen": how = "This one needs your screen — answer in Tasks"
                default: how = "Working in its own browser, in the background"
                }
                flash(how, symbol: t.mode == "screen" ? "hand.raised.fill" : "sparkles", section: .tasks)
                invalidate("tasks", "status")
            } catch {
                if let e = error as? APIError, !e.isCancelled {
                    errors["takeover"] = e.isConnection ? "Jarvis isn't reachable right now." : e.message
                }
            }
        }
    }

    /// Bring a background task's own browser window onto the screen (or park it again).
    func watch(_ task: TaskInfo, show: Bool = true) {
        Task {
            do {
                let r: JSON = try await api.post("/api/tasks/\(task.id)/watch", ["show": show], timeout: 15)
                if show, let pid = r["pid"]?.int, let app = NSRunningApplication(processIdentifier: pid_t(pid)) {
                    app.activate()
                }
                if show { watching.insert(task.id) } else { watching.remove(task.id) }
            } catch {
                if let e = error as? APIError, !e.isCancelled { errors["task-\(task.id)"] = e.message }
            }
        }
    }

    /// `viaButton`: a goal a link filled in only starts from an explicit click on Take Over, never from Return.
    func startTakeover(viaButton: Bool = false) {
        let goal = takeoverGoal.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !goal.isEmpty, !takeoverStarting else { return }
        guard linkGoal == nil || (viaButton && linkGoalArmed) else { return }
        takeoverStarting = true
        errors["takeover"] = nil
        Task {
            defer { takeoverStarting = false }
            do {
                let t: TaskInfo = try await api.post("/api/takeover", ["goal": goal], timeout: 20)
                takeoverGoal = ""
                tasks = [t] + (tasks ?? []).filter { $0.id != t.id }
                onTakeoverStart?()                      // close the panel: it must not be in the way
                await refreshStatus()
                invalidate("tasks", "status")
            } catch {
                if let e = error as? APIError, !e.isCancelled {
                    errors["takeover"] = e.isConnection ? "Jarvis isn't reachable right now." : e.message
                }
            }
        }
    }

    /// "Fill this form": a fill-only Take Over in the browser you were just using (same as the floating button).
    func fillThisForm() {
        guard !takeoverStarting else { return }
        takeoverStarting = true
        errors["takeover"] = nil
        var body: [String: Any] = [:]
        if let b = previousBrowser { body["app"] = b }
        Task {
            defer { takeoverStarting = false }
            do {
                let t: TaskInfo = try await api.post("/api/fill", body, timeout: 20)
                tasks = [t] + (tasks ?? []).filter { $0.id != t.id }
                onTakeoverStart?()                      // close the panel and give the browser the front again
                await refreshStatus()
                invalidate("tasks", "status")
            } catch {
                if let e = error as? APIError, !e.isCancelled {
                    errors["takeover"] = e.isConnection ? "Jarvis isn't reachable right now." : e.message
                    if !panelOpen { flash(e.message, symbol: "exclamationmark.triangle.fill") }
                }
            }
        }
    }

    // MARK: - Autofill (payment card + form settings)

    func setFill(_ key: String, _ on: Bool) {
        Task { _ = await patchSettings(["fill": [key: on]], area: "autofill"); await refreshStatus() }
    }

    func loadCard() async {
        do {
            let r: CardResponse = try await api.get("/api/fill/card")
            savedCard = r.card
            cardLoaded = true
            errors["card"] = nil
        } catch {
            if let e = error as? APIError, !e.isCancelled, !e.isConnection { errors["card"] = e.message }
        }
    }

    /// Sends the card to the engine, which writes it to the Keychain; returns an error message or nil.
    func saveCard(number: String, name: String, expiry: String, zip: String) async -> String? {
        cardSaving = true
        defer { cardSaving = false }
        do {
            var body: [String: Any] = ["number": number, "name": name, "expiry": expiry]
            if !zip.trimmingCharacters(in: .whitespaces).isEmpty { body["zip"] = zip }
            let r: CardResponse = try await api.put("/api/fill/card", body)
            savedCard = r.card
            errors["card"] = nil
            flash("Card saved to your Keychain", symbol: "creditcard.fill")
            return nil
        } catch {
            return (error as? APIError)?.message ?? error.localizedDescription
        }
    }

    func removeCard() {
        Task {
            do {
                let r: CardResponse = try await api.delete("/api/fill/card")
                savedCard = r.card
                errors["card"] = nil
                flash("Card removed from Jarvis", symbol: "creditcard")
            } catch {
                errors["card"] = (error as? APIError)?.message ?? error.localizedDescription
            }
        }
    }

    func stopTakeover() {
        Task {
            do {
                let _: Ignored = try await api.post("/api/takeover/stop")
                flash("Stopped. Your Mac is yours again.", symbol: "hand.raised.fill")
            } catch {
                if let e = error as? APIError, !e.isCancelled, e.status != 409 { errors["takeover"] = e.message }
            }
            await refreshStatus()
            invalidate("tasks")
        }
    }

    func pauseTakeover() {
        Task {
            _ = try? await api.post("/api/takeover/pause", as: Ignored.self)
            await refreshStatus()
        }
    }

    func resumeTakeover() {
        guard let id = takeover?.task_id else { return }
        resume(taskID: id)
    }

    func resume(taskID id: Int) {
        taskBusy.insert(id)
        Task {
            defer { taskBusy.remove(id) }
            do {
                let t: TaskInfo = try await api.post("/api/tasks/\(id)/resume", timeout: 30)
                taskDetails[t.id] = t
                notifier?.clearApproval(id)
                onTakeoverStart?()
                invalidate("tasks", "status")
            } catch {
                if let e = error as? APIError, !e.isCancelled { errors["task-\(id)"] = e.message }
            }
        }
    }

    func recheckPermissions() {
        Task {
            if let s: Status = try? await api.get("/api/status?full=true&refresh=true") {
                fullStatus = s
                status = s
                onStatusChange?()
            }
        }
    }

    func toggleExpanded(_ id: Int) {
        withAnimation(.easeOut(duration: 0.18)) {
            if expandedTasks.contains(id) { expandedTasks.remove(id) } else { expandedTasks.insert(id) }
        }
        if expandedTasks.contains(id) { Task { await loadTask(id) } }
    }

    // MARK: - Settings

    func patchSettings(_ patch: [String: Any], area: String = "settings") async -> Bool {
        do {
            settings = try await api.patch("/api/settings", patch)
            errors[area] = nil
            invalidate("status")
            return true
        } catch {
            if let e = error as? APIError { errors[area] = e.isConnection ? "Jarvis isn't reachable right now." : e.message }
            return false
        }
    }

    var gmail: GmailStatus?
    var omniroute: OmniRouteStatus?

    func refreshOmniRoute() async {
        omniroute = try? await api.get("/api/omniroute")
    }

    func saveOmniRouteKey(_ key: String) async -> String? {
        do {
            omniroute = try await api.post("/api/omniroute", ["api_key": key], as: OmniRouteStatus.self)
            flash("OmniRoute key saved", symbol: "key.fill")
            return nil
        } catch {
            return (error as? APIError)?.message ?? error.localizedDescription
        }
    }

    func setOmniRoute(_ on: Bool) async {
        do {
            omniroute = try await api.post("/api/omniroute", ["enabled": on], as: OmniRouteStatus.self)
            settings = try? await api.get("/api/settings")
            await refreshStatus(full: true)
            flash(on ? "Double Tap, Ask and Take Over now use OmniRoute" : "Back to on-device models",
                  symbol: on ? "bolt.fill" : "lock.fill")
        } catch {
            errors["models"] = (error as? APIError)?.message ?? error.localizedDescription
        }
    }

    func refreshGmail() async {
        gmail = try? await api.get("/api/gmail")
    }

    /// Connect Gmail (address + Google app password; Jarvis checks it with Google, keeps it in the Keychain),
    /// then read it right away. Returns an error message to show, or nil.
    /// The password only ever goes to the engine this app started itself (it reported READY on our own pipe,
    /// so it owns the port) — never to some other process that happens to answer on 127.0.0.1.
    var engineIsOurs: Bool { if case .ready(external: false) = backendState { return true } else { return false } }

    func connectGmail(address: String, appPassword: String) async -> String? {
        guard engineIsOurs else {
            return "Jarvis isn't running its own engine right now (something else is answering on its port), so it "
                + "won't send your password. Quit other copies of Jarvis and reopen it."
        }
        do {
            let r: GmailStatus = try await api.put("/api/gmail", ["address": address, "app_password": appPassword],
                                                   timeout: 40)
            // Google accepted it: keep it in the Keychain, readable only by Jarvis.app
            let pw = appPassword.filter { !$0.isWhitespace }.lowercased()
            if let a = r.address { Keychain.save(service: Keychain.gmailService, account: a, secret: pw) }
            gmail = r
            await refreshStatus(full: true)
            runOvernight(message: "Reading your Gmail now. The first time takes a while.")
            return nil
        } catch {
            return (error as? APIError)?.message ?? error.localizedDescription
        }
    }

    /// The engine keeps the Gmail app password in memory only: hand it over whenever the engine (re)starts.
    func unlockGmail() async {
        guard engineIsOurs, let s: GmailStatus = try? await api.get("/api/gmail"), let a = s.address,
              s.connected == true,
              let pw = Keychain.read(service: Keychain.gmailService, account: a) else { return }
        struct OK: Decodable { var ok: Bool? }
        _ = try? await api.post("/api/gmail/session", ["address": a, "app_password": pw], as: OK.self)
        gmail = s
    }

    func disconnectGmail() {
        Task {
            Keychain.delete(service: Keychain.gmailService)
            gmail = try? await api.delete("/api/gmail")
            await refreshStatus(full: true)
        }
    }

    /// Connect Google Calendar through its secret iCal address(es), then read it right away.
    func setGoogleCalendar(_ urls: [String]) {
        Task {
            let ok = await patchSettings(["google_calendar": ["ics_urls": urls],
                                          "sources": ["google_calendar": !urls.isEmpty]], area: "gcal")
            if ok {
                await refreshStatus(full: true)
                if !urls.isEmpty { runOvernight(message: "Reading your Google Calendar now.") }
            }
        }
    }

    func setSource(_ name: String, enabled: Bool) {
        Task {
            if await patchSettings(["sources": [name: enabled]]) { await refreshStatus(full: true) }
        }
    }

    func setOvernight(_ key: String, _ value: Any) {
        Task { _ = await patchSettings(["overnight": [key: value]], area: "overnight") }
    }

    func runOvernight(message: String = "Overnight run started. Jarvis is reading and preparing now.") {
        Task {
            do {
                runCurrent = try await api.post("/api/overnight/run", timeout: 20)
                errors["run"] = nil
                flash(message, symbol: "moon.stars.fill")
                await refreshStatus()
                onStatusChange?()
            } catch {
                if let e = error as? APIError { errors["run"] = e.isConnection ? "Jarvis isn't reachable right now." : e.message }
            }
        }
    }

    func stopOvernight() {
        Task {
            do { runCurrent = try await api.post("/api/overnight/stop") } catch {
                if let e = error as? APIError { errors["run"] = e.message }
            }
        }
    }

    func setPaused(_ paused: Bool) {
        Task {
            do {
                let _: PauseState = try await api.post("/api/overnight/pause", ["paused": paused])
                await refreshStatus()
            } catch {
                if let e = error as? APIError { errors["overnight"] = e.message }
            }
        }
    }

    func setDoubleTap(_ on: Bool) {
        Task {
            _ = await patchSettings(["doubletap": ["enabled": on]], area: "doubletap")
            try? await Task.sleep(nanoseconds: 1_500_000_000)
            doubletap = try? await api.get("/api/doubletap/status")
            onStatusChange?()
        }
    }

    func setDoubleTapKey(_ key: String) {
        Task { _ = await patchSettings(["doubletap": ["key": key]], area: "doubletap") }
    }

    func setModel(_ role: String, _ id: String) async -> Bool {
        let ok = await patchSettings(["models": [role: id]], area: "models")
        if ok { await refreshStatus(full: true) }
        return ok
    }

    func setAllowCloud(_ on: Bool) {
        Task { _ = await patchSettings(["allow_cloud": on], area: "models"); await refreshStatus(full: true) }
    }

    func rebuildVoice() {
        voiceRebuilding = true
        Task {
            defer { voiceRebuilding = false }
            do {
                voice = try await api.post("/api/voice/rebuild", timeout: 600)
                errors["voice"] = nil
                flash("Voice profile rebuilt from your writing")
            } catch {
                if let e = error as? APIError, !e.isCancelled { errors["voice"] = e.message }
            }
        }
    }

    func runDraft() {
        let thread = draft.thread.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !thread.isEmpty, !draft.busy else { return }
        draft.busy = true
        draft.error = nil
        draft.result = nil
        Task {
            defer { draft.busy = false }
            var body: [String: Any] = ["thread": thread, "kind": draft.kind]
            if !draft.recipient.isEmpty { body["recipient"] = draft.recipient }
            do {
                draft.result = try await api.post("/api/draft", body, timeout: 300)
            } catch {
                draft.error = (error as? APIError)?.message ?? error.localizedDescription
            }
        }
    }

    func saveFact(_ key: String, _ value: String) async -> Bool {
        do {
            let r: ProfileResponse = try await api.put("/api/profile", [key: value])
            profile = r.facts
            errors["profile"] = nil
            return true
        } catch {
            errors["profile"] = (error as? APIError)?.message ?? error.localizedDescription
            return false
        }
    }

    func deleteFact(_ key: String) {
        Task {
            do {
                let enc = key.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed.subtracting(CharacterSet(charactersIn: "/"))) ?? key
                let r: ProfileResponse = try await api.delete("/api/profile/\(enc)")
                withAnimation { profile = r.facts }
            } catch {
                errors["profile"] = (error as? APIError)?.message ?? error.localizedDescription
            }
        }
    }

    /// First run on the user's own Mac: read every enabled source now (the setup checklist's button).
    func readMyMac() {
        runOvernight(message: "Jarvis is reading your Mac now. You can keep working.")
    }

    // MARK: - Login item

    func refreshLoginItem() {
        let s = SMAppService.mainApp.status
        loginItemEnabled = s == .enabled
        loginItemNeedsApproval = s == .requiresApproval
    }

    func setLoginItem(_ on: Bool) {
        do {
            if on { try SMAppService.mainApp.register() } else { try SMAppService.mainApp.unregister() }
        } catch {
            errors["general"] = "Couldn't change Open at Login: \(error.localizedDescription)"
        }
        refreshLoginItem()
        if loginItemNeedsApproval { SMAppService.openSystemSettingsLoginItems() }
    }
}

extension Array {
    subscript(safe i: Int) -> Element? { indices.contains(i) ? self[i] : nil }
}


/// Links and files reach the panel from email, messages and model output, so they are untrusted:
/// only web / mail links open, and local files open only when they are plain documents. Anything
/// else (apps, scripts, unknown types, other URL schemes) is never launched.
enum SafeOpen {
    /// sms:/imessage: only open a conversation in Messages (nothing is sent), like mailto: opens a draft.
    static let schemes: Set<String> = ["http", "https", "mailto", "message", "sms", "imessage"]
    static let documents: Set<String> = ["pdf", "txt", "md", "markdown", "csv", "tsv", "rtf", "json", "png", "jpg",
                                         "jpeg", "gif", "heic", "webp", "tiff", "doc", "docx", "xls", "xlsx",
                                         "ppt", "pptx", "pages", "numbers", "key", "ics", "eml", "emlx"]
    /// HTML can run script in the browser, so only Jarvis's own generated files (itineraries, reports).
    static let ownDocuments: Set<String> = ["html", "htm"]

    static func allows(_ url: URL) -> Bool {
        guard let scheme = url.scheme?.lowercased() else { return false }
        return schemes.contains(scheme)
    }

    @discardableResult
    static func link(_ url: URL) -> Bool {
        guard allows(url) else { return false }
        return NSWorkspace.shared.open(url)
    }

    static func file(_ url: URL, flash: (String, String) -> Void) {
        let real = url.resolvingSymlinksInPath().standardizedFileURL
        var isDir: ObjCBool = false
        guard FileManager.default.fileExists(atPath: real.path, isDirectory: &isDir) else {
            flash("That file isn't there any more: \(url.lastPathComponent)", "exclamationmark.triangle.fill")
            return
        }
        let ext = real.pathExtension.lowercased()
        let artifacts = Paths.home.appendingPathComponent("artifacts").resolvingSymlinksInPath().standardizedFileURL.path + "/"
        let ours = real.path.hasPrefix(artifacts)
        let executable = !isDir.boolValue && FileManager.default.isExecutableFile(atPath: real.path) && ext.isEmpty
        if !isDir.boolValue && !executable && (documents.contains(ext) || (ours && ownDocuments.contains(ext))) {
            NSWorkspace.shared.open(real)
        } else {
            NSWorkspace.shared.activateFileViewerSelecting([real])   // show it, never launch it
        }
    }
}
