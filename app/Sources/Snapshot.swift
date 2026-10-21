import AppKit
import SwiftUI

/// `Sentient --snapshot DIR [--sample] [--fast]`: renders every panel section in light and dark to PNGs.
///
/// Uses live data from the running API (falls back to the bundled sample JSON when it isn't up, or
/// with --sample). Views are rendered in an offscreen window and captured with cacheDisplay, because
/// ImageRenderer can't draw AppKit-backed controls (switches, pickers, text fields, spinners): it
/// paints them as yellow "unavailable" boxes. Sections are rendered at full height (no scrolling);
/// `panel-*` shots are the real 400×600 panel.
@MainActor
enum Snapshot {
    static func run(dir: String, sample: Bool, liveAsk: Bool) async -> Int32 {
        let out = URL(fileURLWithPath: (dir as NSString).expandingTildeInPath)
        try? FileManager.default.createDirectory(at: out, withIntermediateDirectories: true)
        let api = API(port: Paths.port)
        let live = sample ? false : await Backend.probe(api)
        let model = AppModel(api: api, backend: nil)
        model.isStatic = true
        model.backendState = .ready(external: true)
        if live {
            print("Using live data from 127.0.0.1:\(api.port)")
            await model.loadAll()
            if model.voice == nil { await model.loadVoice() }
            if let first = (model.tasks ?? []).first(where: { $0.isFinal }) { model.expandedTasks.insert(first.id) }
        } else {
            print(sample ? "Using bundled sample data" : "API not reachable on 127.0.0.1:\(api.port); using bundled sample data")
            Samples.load(into: model)
        }

        // Ask: a real question when live (takes ~20 s on the local model), else the sample answer.
        var askTurn = AskTurn(question: "When is my flight to New York and where am I staying?")
        if live && liveAsk {
            print("Asking the local model a question for the Ask snapshot…")
            if let r: AskResult = try? await api.post("/api/ask", ["question": askTurn.question], timeout: 180) {
                askTurn.result = r
            }
        }
        if askTurn.result == nil { askTurn.result = Samples.decode(AskResult.self, "ask") }
        askTurn.started = Date().addingTimeInterval(-21)
        askTurn.finished = Date()
        if let id = askTurn.result?.citations?.first?.item_id, model.items[id] == nil {
            if live { await model.loadItem(id) }
            if model.items[id] == nil, let it = Samples.decode(Item.self, "item_152") { model.items[id] = it }
        }

        var written: [String] = []
        func shot<V: View>(_ name: String, full: Bool = true, setup: () -> Void = {}, @ViewBuilder _ view: () -> V) {
            setup()
            for dark in [false, true] {
                let url = out.appendingPathComponent("\(name)-\(dark ? "dark" : "light").png")
                if render(view(), model: model, dark: dark, full: full, to: url) { written.append(url.path) }
            }
        }

        // The four sections.
        shot("today", setup: { model.section = .today; model.routes = [] }) { PanelView() }
        shot("ask", setup: { model.section = .ask; model.askTurns = [askTurn]; model.asking = false }) { PanelView() }
        shot("tasks", setup: { model.section = .tasks }) { PanelView() }
        shot("settings", setup: { model.section = .settings }) { PanelView() }

        // The real panel at its real size.
        shot("panel-today", full: false, setup: { model.section = .today }) { PanelView() }
        shot("panel-tasks", full: false, setup: { model.section = .tasks }) { PanelView() }

        // States.
        shot("ask-empty", full: false, setup: { model.section = .ask; model.askTurns = [] }) { PanelView() }
        var thinking = AskTurn(question: "What did I promise Priya, and by when?")
        thinking.started = Date().addingTimeInterval(-12)
        shot("ask-thinking", full: false, setup: { model.section = .ask; model.askTurns = [thinking]; model.asking = true }) { PanelView() }
        model.asking = false
        if let id = askTurn.result?.citations?.first?.item_id {
            shot("item-detail", setup: { model.section = .ask; model.routes = [.item(id)] }) { PanelView() }
        }
        if let brief = (model.cards ?? []).first(where: { $0.kind == "meeting_prep" && ($0.body_md ?? "").hasPrefix("#") }) {
            shot("brief-detail", setup: {
                model.section = .today
                model.routes = [.document(title: Format.cleanTitle(brief), markdown: brief.body_md ?? "",
                                          file: brief.actions?.first?.url)]
            }) { PanelView() }
        }
        shot("new-task", setup: { model.section = .tasks; model.routes = [] }) {
            NewTaskPreview()
        }
        model.routes = []

        // Approval states from the bundled samples (action with screenshot, question, running task).
        let saved = (model.tasks, model.taskDetails, model.status)
        Samples.loadTaskStates(into: model)
        shot("tasks-states", setup: { model.section = .tasks }) { PanelView() }
        (model.tasks, model.taskDetails, model.status) = saved

        shot("starting", full: false, setup: { model.backendState = .starting("Starting Sentient…"); model.status = nil }) { PanelView() }
        shot("failed", full: false, setup: {
            model.backendState = .failed(title: "Sentient’s engine isn’t installed",
                                         message: "There is no Python environment at \(Paths.repo.path)/.venv.",
                                         hint: "cd \(Paths.repo.path) && uv sync")
        }) { PanelView() }
        model.backendState = .ready(external: true)
        let empty = AppModel(api: api, backend: nil)
        empty.isStatic = true
        empty.backendState = .ready(external: true)
        empty.status = Status(now: Date().timeIntervalSince1970, counts: Counts(items: 0), last_run: nil, name: nil)
        empty.cards = []
        empty.briefing = BriefingResponse(briefing: nil, last_run: nil, prepared: nil, now: nil)
        for dark in [false, true] {
            let url = out.appendingPathComponent("today-empty-\(dark ? "dark" : "light").png")
            if render(PanelView(), model: empty, dark: dark, full: false, to: url) { written.append(url.path) }
        }

        // The menu bar glyph itself, at 1x/2x on light and dark bars.
        for (name, rays) in [("glyph", 1.0), ("glyph-working", 0.0)] {
            let url = out.appendingPathComponent("\(name).png")
            if renderGlyph(rays: rays, to: url) { written.append(url.path) }
        }

        for p in written { print(p) }
        print("Wrote \(written.count) snapshots to \(out.path)")
        return written.isEmpty ? 1 : 0
    }

    @discardableResult
    static func render<V: View>(_ view: V, model: AppModel, dark: Bool, full: Bool, to url: URL) -> Bool {
        let root = view
            .environment(model)
            .environment(\.snapshotMode, full)
            .background(Theme.snapshotBackground)
        let host = NSHostingView(rootView: AnyView(root))
        host.appearance = NSAppearance(named: dark ? .darkAqua : .aqua)
        host.frame = NSRect(x: 0, y: 0, width: Theme.panelWidth, height: Theme.panelHeight)
        if full {
            let fit = host.fittingSize
            host.frame.size = NSSize(width: Theme.panelWidth, height: max(200, fit.height))
        }
        let win = NSWindow(contentRect: NSRect(x: -20000, y: -20000, width: host.frame.width, height: host.frame.height),
                           styleMask: [.borderless], backing: .buffered, defer: false)
        win.appearance = host.appearance
        win.contentView = host
        win.orderFrontRegardless()
        host.layoutSubtreeIfNeeded()
        RunLoop.current.run(until: Date().addingTimeInterval(0.35))
        host.layoutSubtreeIfNeeded()
        guard let rep = host.bitmapImageRepForCachingDisplay(in: host.bounds) else { return false }
        host.cacheDisplay(in: host.bounds, to: rep)
        win.orderOut(nil)
        guard let png = rep.representation(using: .png, properties: [:]) else { return false }
        do { try png.write(to: url); return true } catch { print("Couldn't write \(url.path): \(error)"); return false }
    }

    static func renderGlyph(rays: CGFloat, to url: URL) -> Bool {
        let w = 160, h = 44
        guard let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: w * 2, pixelsHigh: h * 2, bitsPerSample: 8,
                                         samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB,
                                         bytesPerRow: 0, bitsPerPixel: 0) else { return false }
        rep.size = NSSize(width: w, height: h)
        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
        for (i, bg) in [NSColor(white: 0.93, alpha: 1), NSColor(white: 0.16, alpha: 1)].enumerated() {
            let r = NSRect(x: i * w / 2, y: 0, width: w / 2, height: h)
            bg.setFill(); r.fill()
            let img = Glyph.image(rays: rays)
            let tinted = NSImage(size: img.size, flipped: false) { rect in
                img.draw(in: rect)
                (i == 0 ? NSColor.black : NSColor.white).set()
                rect.fill(using: .sourceAtop)
                return true
            }
            tinted.draw(in: NSRect(x: r.minX + 14, y: (CGFloat(h) - 18) / 2, width: 18, height: 18))
            let s = NSAttributedString(string: "1", attributes: [.font: NSFont.monospacedDigitSystemFont(ofSize: 12, weight: .semibold),
                                                                 .foregroundColor: i == 0 ? NSColor.black : NSColor.white])
            s.draw(at: NSPoint(x: r.minX + 36, y: (CGFloat(h) - 15) / 2))
        }
        NSGraphicsContext.restoreGraphicsState()
        guard let png = rep.representation(using: .png, properties: [:]) else { return false }
        return (try? png.write(to: url)) != nil
    }
}

/// New task form with a workflow chosen, for the snapshot.
private struct NewTaskPreview: View {
    var body: some View {
        VStack(spacing: 0) {
            PanelHeader()
            Rectangle().fill(Theme.hairline).frame(height: 0.5)
            NewTaskView(initialKind: "cancel_subscription", initialValues: ["service": "Headspace"])
        }
        .frame(width: Theme.panelWidth)
    }
}

/// Bundled sample JSON (Contents/Resources/Samples), captured from the demo persona.
@MainActor
enum Samples {
    static var dir: URL? { Bundle.main.resourceURL?.appendingPathComponent("Samples") }

    static func data(_ name: String) -> Data? {
        guard let dir, var data = try? Data(contentsOf: dir.appendingPathComponent("\(name).json")) else { return nil }
        // "@sample/" paths point at files bundled next to the JSON (screenshots).
        let s = String(decoding: data, as: UTF8.self).replacingOccurrences(of: "@sample/", with: dir.path + "/")
        data = Data(s.utf8)
        return data
    }

    static func decode<T: Decodable>(_ type: T.Type, _ name: String) -> T? {
        guard let d = data(name) else { return nil }
        do { return try API.decode(type, from: d) } catch {
            print("Sample \(name).json: \(API.describe(error))")
            return nil
        }
    }

    static func load(into m: AppModel) {
        m.status = decode(Status.self, "status")
        m.fullStatus = m.status
        if let n = m.status?.now { m.serverOffset = n - Date().timeIntervalSince1970 }
        m.briefing = decode(BriefingResponse.self, "briefing")
        m.cards = decode(CardsResponse.self, "cards")?.cards
        m.tasks = decode(TasksResponse.self, "tasks")?.tasks
        for t in m.tasks ?? [] { if let d = decode(TaskInfo.self, "task_\(t.id)") { m.taskDetails[t.id] = d } }
        m.workflows = decode(WorkflowsResponse.self, "workflows")?.workflows
        m.profile = decode(ProfileResponse.self, "profile")?.facts
        m.settings = decode(SettingsResponse.self, "settings")
        m.runCurrent = decode(RunCurrent.self, "runs_current")
        m.doubletap = decode(DoubleTapStatus.self, "doubletap_status")
        m.voice = decode(VoiceResponse.self, "voice")
        if let it = decode(Item.self, "item_152") { m.items[it.id] = it }
        m.draft.thread = "Hey Maya, are you free for a quick call tomorrow afternoon about the pilot?"
        m.draft.recipient = "Priya Raman"
        m.draft.kind = "email"
        m.draft.result = decode(DraftResult.self, "draft")
        if let first = (m.tasks ?? []).first(where: { $0.isFinal }) { m.expandedTasks.insert(first.id) }
    }

    /// An action approval with a screenshot, a question, a running task and finished ones.
    static func loadTaskStates(into m: AppModel) {
        guard let r = decode(TasksResponse.self, "tasks_states") else { return }
        m.tasks = r.tasks
        for t in r.tasks where t.steps != nil { m.taskDetails[t.id] = t }
        m.status?.counts?.approvals = r.tasks.filter { $0.status == "awaiting_approval" }.count
        m.status?.counts?.tasks_active = r.tasks.filter(\.isActive).count
    }
}
