import AppKit
import SwiftUI

struct TasksView: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        PanelScroll {
            VStack(alignment: .leading, spacing: 18) {
                header
                TakeOverBox()
                if let e = model.errors["tasks"] {
                    Banner(tone: .error, text: e, onClose: { model.errors["tasks"] = nil })
                }
                if let tasks = model.tasks {
                    let waiting = tasks.filter { $0.status == "awaiting_approval" }
                    let active = tasks.filter { $0.isActive }
                    let finished = tasks.filter { $0.isFinal }
                    if tasks.isEmpty {
                        EmptyState(symbol: "cursorarrow.motionlines",
                                   title: "Nothing in progress",
                                   message: "Jarvis can fill in forms, cancel subscriptions, book a hotel or work a Mac app with its own cursor, or take over your Mac while you watch. It always stops and asks before anything is submitted, paid, booked or sent.",
                                   buttonTitle: "New Task", buttonSymbol: "plus",
                                   action: { model.push(.newTask) })
                            .card(padding: 4)
                    }
                    if !waiting.isEmpty {
                        VStack(alignment: .leading, spacing: 8) {
                            SectionLabel(title: "Waiting for you", count: waiting.count)
                            ForEach(waiting) { t in ApprovalCard(task: model.taskDetails[t.id] ?? t) }
                        }
                    }
                    if !active.isEmpty {
                        VStack(alignment: .leading, spacing: 8) {
                            SectionLabel(title: "Working on it", count: active.count)
                            ForEach(active) { t in RunningTaskCard(task: model.taskDetails[t.id] ?? t) }
                        }
                    }
                    if !finished.isEmpty {
                        VStack(alignment: .leading, spacing: 8) {
                            SectionLabel(title: "Finished", count: finished.count)
                            VStack(spacing: 0) {
                                ForEach(Array(finished.prefix(25).enumerated()), id: \.element.id) { i, t in
                                    if i > 0 { RowDivider(inset: 44) }
                                    FinishedTaskRow(task: t)
                                }
                            }
                            .card(padding: 0)
                        }
                    }
                } else {
                    SkeletonCards(count: 2)
                }
            }
            .padding(Theme.gutter)
        }
    }

    private var header: some View {
        HStack(alignment: .firstTextBaseline) {
            VStack(alignment: .leading, spacing: 3) {
                Text("Tasks").font(.panelTitle)
                Text(subtitle).font(.body12).foregroundStyle(.secondary)
            }
            Spacer()
            Button { model.push(.newTask) } label: { Label("New Task", systemImage: "plus") }
                .buttonStyle(PillButtonStyle(kind: .secondary))
                .help("New task (⌘N)")
        }
        .padding(.horizontal, 4)
    }

    private var subtitle: String {
        let a = model.approvalsCount, r = model.status?.counts?.tasks_active ?? 0
        if model.takeoverActive { return "Jarvis is in control of your Mac · press esc to stop" }
        if a > 0 { return a == 1 ? "One step needs your OK" : "\(a) steps need your OK" }
        if r > 0 { return "Working in the background — keep using your Mac" }
        return "Nothing is submitted without your approval"
    }
}

// MARK: - Approval

struct ApprovalCard: View {
    @Environment(AppModel.self) private var model
    let task: TaskInfo
    @State private var note = ""
    @State private var answer = ""
    @State private var showNote = false

    private var pending: Pending { task.pending ?? Pending() }
    private var kind: String { pending.type ?? "action" }
    private var busy: Bool { model.taskBusy.contains(task.id) }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(alignment: .top, spacing: 10) {
                KindIcon(style: KindStyle.task(task.kind))
                VStack(alignment: .leading, spacing: 2) {
                    Text(task.title ?? "Task #\(task.id)").font(.cardTitle).lineLimit(2)
                        .fixedSize(horizontal: false, vertical: true)
                    Label(kind == "question" ? "Has a question for you" : kind == "action" ? "Waiting for your approval"
                            : kind == "paused" ? "Paused — your Mac is yours" : kind == "signin" ? "Needs you to sign in"
                            : kind == "use_screen" ? "Needs your screen" : "Ready for your review",
                          systemImage: kind == "question" ? "questionmark.circle.fill" : kind == "paused" ? "pause.circle.fill" : "hand.raised.fill")
                        .font(.system(size: 11.5, weight: .medium))
                        .foregroundStyle(Theme.warning)
                }
                Spacer(minLength: 0)
            }

            switch kind {
            case "question": questionBody
            case "review", "report": reviewBody
            case "paused": pausedBody
            case "signin": signinBody
            case "use_screen": useScreenBody
            default: actionBody
            }

            if let e = model.errors["task-\(task.id)"] {
                Banner(tone: .error, text: e, onClose: { model.errors["task-\(task.id)"] = nil })
            }
        }
        .card(padding: 14, highlighted: true)
    }

    // MARK: action

    @ViewBuilder
    private var actionBody: some View {
        VStack(alignment: .leading, spacing: 8) {
            if let reason = pending.reason {
                Text(reason).font(.body13).fixedSize(horizontal: false, vertical: true)
            }
            VStack(alignment: .leading, spacing: 5) {
                if let what = actionDescription {
                    InfoLine(label: "Wants to", value: what)
                }
                if pending.title != nil || pending.url != nil || pending.app != nil {
                    InfoLine(label: "On", value: [pending.app, pending.title, Format.host(pending.url)].compactMap { $0 }
                        .filter { !$0.isEmpty }.joined(separator: " — "))
                }
            }
        }
        if let path = pending.screenshot { ScreenshotThumb(path: path, title: task.title ?? "Screenshot") }
        noteField
        decisionButtons(approve: "Approve", reject: "Reject")
    }

    private var actionDescription: String? {
        if let s = pending.summary, !s.isEmpty { return s }
        guard let a = pending.action else { return nil }
        let type = a["type"]?.string ?? "act"
        let name = pending.element?["name"]?.string ?? pending.element?["label"]?.string
        switch type {
        case "click": return "Click “\(name ?? "a button")”"
        case "type": return "Type into “\(name ?? "a field")”"
        case "select": return "Choose “\(a["option"]?.string ?? "")” in “\(name ?? "a list")”"
        case "press": return "Press \(a["key"]?.string ?? "a key")"
        default: return Format.humanize(type) + (name.map { " “\($0)”" } ?? "")
        }
    }

    // MARK: paused (Take Over: you touched the mouse / keyboard)

    @ViewBuilder
    private var pausedBody: some View {
        Text(pending.reason ?? "Jarvis paused.").font(.body13)
        Text("Resume and Jarvis looks at the screen again, then carries on after a 3-second countdown.")
            .font(.caption11).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
        if let path = pending.screenshot { ScreenshotThumb(path: path, title: task.title ?? "Screenshot") }
        HStack(spacing: 8) {
            Spacer()
            if busy { ProgressView().controlSize(.small) }
            Button("Stop") { model.approve(task, approved: false, note: nil) }
                .buttonStyle(PillButtonStyle(kind: .secondary, small: false))
                .disabled(busy)
            Button("Resume") { model.resume(taskID: task.id) }
                .buttonStyle(PillButtonStyle(kind: .prominent, small: false))
                .disabled(busy)
        }
    }

    // MARK: sign-in (background web task) and "use my screen?"

    @ViewBuilder
    private var signinBody: some View {
        Text(pending.question ?? "Sign in in Jarvis's browser, then press Resume.").font(.body13)
            .fixedSize(horizontal: false, vertical: true)
        HStack(spacing: 8) {
            Button { model.watch(task) } label: { Label("Show Jarvis's browser", systemImage: "macwindow") }
                .buttonStyle(PillButtonStyle(kind: .secondary))
            Spacer()
            if busy { ProgressView().controlSize(.small) }
            Button("Stop") { model.approve(task, approved: false, note: nil) }
                .buttonStyle(PillButtonStyle(kind: .secondary, small: false)).disabled(busy)
            Button("Resume") { model.approve(task, approved: true, note: nil) }
                .buttonStyle(PillButtonStyle(kind: .prominent, small: false)).disabled(busy)
        }
    }

    @ViewBuilder
    private var useScreenBody: some View {
        Text(pending.question ?? "This needs your screen for a moment — use it now?").font(.body13)
        if let r = pending.reason { Text(r).font(.caption11).foregroundStyle(.secondary) }
        HStack(spacing: 8) {
            Spacer()
            if busy { ProgressView().controlSize(.small) }
            Button("Not now") { model.approve(task, approved: false, note: nil) }
                .buttonStyle(PillButtonStyle(kind: .secondary, small: false)).disabled(busy)
            Button("Use my screen") { model.approve(task, approved: true, note: nil) }
                .buttonStyle(PillButtonStyle(kind: .prominent, small: false)).disabled(busy)
        }
    }

    // MARK: question

    @ViewBuilder
    private var questionBody: some View {
        Text(pending.question ?? pending.reason ?? "Jarvis needs an answer to continue.")
            .font(.body13)
            .fixedSize(horizontal: false, vertical: true)
        if let path = pending.screenshot { ScreenshotThumb(path: path, title: task.title ?? "Screenshot") }
        HStack(spacing: 8) {
            PanelTextField(placeholder: "Your answer", text: $answer, onSubmit: sendAnswer)
            Button("Send", action: sendAnswer)
                .buttonStyle(PillButtonStyle(kind: .prominent, small: false))
                .disabled(answer.trimmingCharacters(in: .whitespaces).isEmpty || busy)
        }
        HStack {
            Spacer()
            Button("Stop this task") { model.approve(task, approved: false, note: nil) }
                .buttonStyle(PillButtonStyle(kind: .plain))
                .disabled(busy)
        }
    }

    private func sendAnswer() {
        let a = answer.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !a.isEmpty else { return }
        model.approve(task, approved: true, note: a)
    }

    // MARK: review (expense report)

    @ViewBuilder
    private var reviewBody: some View {
        VStack(alignment: .leading, spacing: 6) {
            if let r = task.resultText {
                Text(r).font(.body12).foregroundStyle(.secondary).lineLimit(5)
                    .fixedSize(horizontal: false, vertical: true)
            } else if let reason = pending.reason {
                Text(reason).font(.body13)
            }
            if let total = task.params?["total"]?.double {
                HStack(spacing: 6) {
                    Text(total, format: .currency(code: task.params?["currency"]?.string ?? "USD").presentation(.narrow))
                        .font(.system(size: 20, weight: .semibold).monospacedDigit())
                    if let n = task.params?["receipt_ids"]?.array?.count {
                        Text(Format.plural(n, "receipt")).font(.body12).foregroundStyle(.secondary)
                    }
                }
                .padding(.top, 2)
            }
        }
        if let report = pending.report_path ?? task.params?["report_html"]?.string {
            Button { model.openTarget(report) } label: {
                Label("Open the report", systemImage: "doc.richtext")
            }
            .buttonStyle(PillButtonStyle(kind: .secondary))
        }
        noteField
        decisionButtons(approve: task.params?["submit_url"]?.string == nil ? "Approve" : "Approve and Submit",
                        reject: "Reject")
    }

    // MARK: shared

    @ViewBuilder
    private var noteField: some View {
        if showNote {
            PanelTextField(placeholder: "Note for Jarvis (optional)", text: $note)
        }
    }

    private func decisionButtons(approve: String, reject: String) -> some View {
        HStack(spacing: 8) {
            if !showNote {
                Button { withAnimation { showNote = true } } label: { Label("Add note", systemImage: "text.bubble") }
                    .buttonStyle(PillButtonStyle(kind: .plain))
            }
            Spacer()
            if busy { ProgressView().controlSize(.small) }
            Button(reject) { model.approve(task, approved: false, note: note) }
                .buttonStyle(PillButtonStyle(kind: .secondary, small: false))
                .disabled(busy)
            Button(approve) { model.approve(task, approved: true, note: note) }
                .buttonStyle(PillButtonStyle(kind: .prominent, small: false))
                .disabled(busy)
        }
    }
}

struct InfoLine: View {
    let label: String
    let value: String
    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Text(label).font(.caption11).foregroundStyle(.secondary).frame(width: 52, alignment: .leading)
            Text(value).font(.body12).lineLimit(2).fixedSize(horizontal: false, vertical: true)
                .textSelection(.enabled)
        }
    }
}

/// A screenshot from disk; click to see it full size in its own window.
struct ScreenshotThumb: View {
    let path: String
    let title: String
    var maxHeight: CGFloat = 170
    @State private var hovering = false

    var body: some View {
        if let img = NSImage(contentsOfFile: path) {
            Button { ScreenshotWindow.show(image: img, title: title) } label: {
                Image(nsImage: img)
                    .resizable()
                    .interpolation(.high)
                    .aspectRatio(contentMode: .fill)
                    .frame(maxWidth: .infinity)
                    .frame(height: min(maxHeight, 340 * img.size.height / max(img.size.width, 1)), alignment: .top)
                    .clipped()
                    .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
                    .overlay(RoundedRectangle(cornerRadius: 8, style: .continuous).strokeBorder(Theme.cardStroke, lineWidth: 0.5))
                    .overlay(alignment: .bottomTrailing) {
                        Label("Enlarge", systemImage: "arrow.up.left.and.arrow.down.right")
                            .font(.system(size: 10.5, weight: .medium))
                            .padding(.horizontal, 7).padding(.vertical, 4)
                            .background(.ultraThinMaterial, in: Capsule())
                            .padding(6)
                            .opacity(hovering ? 1 : 0.85)
                    }
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .onHover { hovering = $0 }
            .help("Show full size")
        }
    }
}

/// Floating window showing a screenshot at full size.
@MainActor
enum ScreenshotWindow {
    private static var window: NSPanel?

    static func show(image: NSImage, title: String) {
        let screen = NSScreen.main?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        let scale = min(1, (screen.width * 0.6) / max(image.size.width, 1), (screen.height * 0.8) / max(image.size.height, 1))
        let size = NSSize(width: max(320, image.size.width * scale), height: max(200, image.size.height * scale))
        let panel = window ?? NSPanel(contentRect: NSRect(origin: .zero, size: size),
                                      styleMask: [.titled, .closable, .resizable, .utilityWindow],
                                      backing: .buffered, defer: false)
        panel.title = title
        panel.isFloatingPanel = true
        panel.level = .floating
        panel.hidesOnDeactivate = false
        panel.isReleasedWhenClosed = false
        let view = NSImageView(image: image)
        view.imageScaling = .scaleProportionallyUpOrDown
        panel.contentView = view
        panel.setContentSize(size)
        panel.contentAspectRatio = image.size
        let x = screen.minX + 40
        let y = screen.maxY - size.height - 40
        panel.setFrameOrigin(NSPoint(x: x, y: max(screen.minY, y)))
        window = panel
        panel.makeKeyAndOrderFront(nil)
    }
}

// MARK: - Running

struct RunningTaskCard: View {
    @Environment(AppModel.self) private var model
    let task: TaskInfo

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .top, spacing: 10) {
                KindIcon(style: KindStyle.task(task.kind))
                VStack(alignment: .leading, spacing: 2) {
                    Text(task.title ?? "Task #\(task.id)").font(.cardTitle).lineLimit(2)
                    HStack(spacing: 5) {
                        ProgressView().controlSize(.mini)
                        Text(statusText).font(.system(size: 11.5)).foregroundStyle(.secondary)
                    }
                }
                Spacer(minLength: 0)
                if task.usesBrowser && task.status == "running" {
                    let on = model.watching.contains(task.id)
                    Button(on ? "Hide" : "Watch") { model.watch(task, show: !on) }
                        .buttonStyle(PillButtonStyle(kind: .secondary))
                        .help(on ? "Park Jarvis's browser off-screen again" : "Bring Jarvis's browser window to the front")
                }
                Button("Stop") { model.cancel(task) }
                    .buttonStyle(PillButtonStyle(kind: .secondary))
                    .disabled(model.taskBusy.contains(task.id))
            }
            if let shot = task.steps?.last(where: { $0.screenshot != nil })?.screenshot {
                ScreenshotThumb(path: shot, title: task.title ?? "Latest screenshot", maxHeight: 120)
            }
            if let steps = task.steps, !steps.isEmpty {
                StepTimeline(steps: Array(steps.suffix(5)), live: true)
            }
            if let e = model.errors["task-\(task.id)"] { Banner(tone: .error, text: e) }
        }
        .card(padding: 14)
    }

    private var statusText: String {
        let n = task.steps?.count ?? task.step_count ?? 0
        if task.usesScreen, task.status == "running" {
            let step = model.takeover?.task_id == task.id ? model.takeover?.step : nil
            return "In control of your Mac" + (step.map { " · \($0)" } ?? " · press esc to stop")
        }
        switch task.status {
        case "queued": return task.resultText ?? "Starting…"
        case "approved": return "Approved, carrying on…"
        default: return n > 0 ? "Step \(n + 1)" : "Working…"
        }
    }
}

struct StepTimeline: View {
    let steps: [Step]
    var live = false

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            ForEach(Array(steps.enumerated()), id: \.element.id) { i, s in
                HStack(alignment: .top, spacing: 9) {
                    VStack(spacing: 0) {
                        Circle()
                            .fill(i == steps.count - 1 && live ? Color.accentColor : Color.secondary.opacity(0.45))
                            .frame(width: 7, height: 7)
                            .padding(.top, 5)
                        if i < steps.count - 1 {
                            Rectangle().fill(Theme.hairline).frame(width: 1).frame(maxHeight: .infinity)
                        }
                    }
                    .frame(width: 9)
                    VStack(alignment: .leading, spacing: 2) {
                        Text(s.observation ?? describe(s.action))
                            .font(.body12)
                            .lineLimit(2)
                            .fixedSize(horizontal: false, vertical: true)
                        if let t = s.thought, !t.isEmpty {
                            Text(t).font(.caption11).foregroundStyle(.secondary).lineLimit(2)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                    }
                    .padding(.bottom, 8)
                    Spacer(minLength: 0)
                    if let shot = s.screenshot, let img = NSImage(contentsOfFile: shot) {
                        Button { ScreenshotWindow.show(image: img, title: "Step \(s.n ?? i + 1)") } label: {
                            Image(nsImage: img).resizable().aspectRatio(contentMode: .fill)
                                .frame(width: 44, height: 28).clipped()
                                .clipShape(RoundedRectangle(cornerRadius: 4))
                                .overlay(RoundedRectangle(cornerRadius: 4).strokeBorder(Theme.cardStroke, lineWidth: 0.5))
                        }
                        .buttonStyle(.plain)
                        .help("Step \(s.n ?? i + 1) screenshot")
                    }
                }
            }
        }
    }

    private func describe(_ a: JSON?) -> String {
        guard let a else { return "Step" }
        return Format.humanize(a["type"]?.string ?? "step")
    }
}

// MARK: - Finished

struct FinishedTaskRow: View {
    @Environment(AppModel.self) private var model
    let task: TaskInfo
    @State private var hovering = false

    var body: some View {
        let expanded = model.expandedTasks.contains(task.id)
        VStack(alignment: .leading, spacing: 0) {
            Button { model.toggleExpanded(task.id) } label: {
                HStack(spacing: 10) {
                    Image(systemName: statusSymbol)
                        .font(.system(size: 15))
                        .foregroundStyle(statusColor)
                        .frame(width: 22)
                    VStack(alignment: .leading, spacing: 1) {
                        Text(task.title ?? "Task #\(task.id)").font(.body12.weight(.medium)).lineLimit(1)
                        Text(statusLine).font(.caption11).foregroundStyle(.secondary).lineLimit(1)
                    }
                    Spacer(minLength: 4)
                    Image(systemName: "chevron.right")
                        .font(.system(size: 10, weight: .semibold))
                        .foregroundStyle(.tertiary)
                        .rotationEffect(.degrees(expanded ? 90 : 0))
                }
                .padding(.horizontal, 12)
                .frame(minHeight: 44)
                .background(hovering ? Theme.fill : .clear)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .onHover { hovering = $0 }

            if expanded {
                VStack(alignment: .leading, spacing: 10) {
                    if let r = task.resultText {
                        Text(r).font(.body12).fixedSize(horizontal: false, vertical: true).textSelection(.enabled)
                    }
                    let arts = task.artifacts ?? []
                    if !arts.isEmpty {
                        FlowRow(spacing: 6) {
                            ForEach(Array(arts.enumerated()), id: \.offset) { _, a in
                                Button { if let p = a.path { model.openTarget(p) } } label: {
                                    Label(a.label ?? "File", systemImage: "doc")
                                }
                                .buttonStyle(PillButtonStyle(kind: .secondary))
                            }
                        }
                    }
                    if let steps = model.taskDetails[task.id]?.steps, !steps.isEmpty {
                        StepTimeline(steps: steps)
                    } else if (task.step_count ?? 0) > 0 {
                        Skeleton(lines: [0.6, 0.8])
                    }
                }
                .padding(.leading, 44)
                .padding(.trailing, 12)
                .padding(.bottom, 12)
            }
        }
    }

    private var statusSymbol: String {
        switch task.status {
        case "done": return "checkmark.circle.fill"
        case "failed": return "exclamationmark.circle.fill"
        case "rejected": return "hand.raised.circle.fill"
        default: return "minus.circle.fill"
        }
    }

    private var statusColor: Color {
        switch task.status {
        case "done": return Theme.positive
        case "failed": return Theme.negative
        default: return .secondary
        }
    }

    private var statusLine: String {
        let word: String
        switch task.status {
        case "done": word = "Done"
        case "failed": word = "Couldn’t finish"
        case "rejected": word = "You rejected it"
        case "cancelled": word = "Stopped"
        default: word = Format.humanize(task.status)
        }
        let when = (task.updated_at ?? task.created_at).map { " · " + Format.ago($0, now: model.now) } ?? ""
        let steps = (task.step_count ?? 0) > 0 ? " · " + Format.plural(task.step_count ?? 0, "step") : ""
        return word + when + steps
    }
}
