import SwiftUI

/// "Give Jarvis a task" — the one entry point (top of Tasks, and on Today). It works in the background;
/// "Use my screen instead" is the explicit Take Over.
struct TakeOverBox: View {
    @Environment(AppModel.self) private var model
    /// Today shows a smaller version: the explanation appears once you start typing.
    var compact = false
    @FocusState private var focused: Bool

    var body: some View {
        @Bindable var model = model
        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .center, spacing: 10) {
                KindIcon(style: KindStyle.task("task"), size: 24)
                VStack(alignment: .leading, spacing: 1) {
                    Text("Give Jarvis a task").font(.cardTitle)
                    Text("It works in the background — keep using your Mac").font(.caption11).foregroundStyle(.secondary)
                }
                Spacer(minLength: 0)
            }
            if model.takeoverActive {
                activeRow
            } else {
                HStack(spacing: 8) {
                    PanelTextField(placeholder: "e.g. Add milk to my Reminders", text: $model.takeoverGoal,
                                   onSubmit: { model.startTask(viaButton: false) })
                        .focused($focused)
                    Button { model.startTask(viaButton: true) } label: {
                        if model.takeoverStarting { ProgressView().controlSize(.mini) } else { Text("Start") }
                    }
                    .buttonStyle(PillButtonStyle(kind: .prominent, small: false))
                    .disabled(model.takeoverGoal.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                              || model.takeoverStarting || !model.isReady
                              || (model.linkGoal != nil && !model.linkGoalArmed))
                    .help("Jarvis works in its own browser or in the app, in the background")
                }
                HStack {
                    Button("Use my screen instead") { model.startTakeover(viaButton: true) }
                        .buttonStyle(.link)
                        .font(.caption11)
                        .disabled(model.takeoverGoal.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                                  || model.takeoverStarting || !model.isReady
                                  || (model.linkGoal != nil && !model.linkGoalArmed))
                        .help("Take Over: Jarvis uses your mouse and keyboard while you watch (esc stops it)")
                    Spacer(minLength: 0)
                }
                fillRow
                if model.linkGoal != nil {
                    Label("Filled in from a link — read it carefully. Only a button starts it (Return won’t).",
                          systemImage: "link.badge.plus")
                        .font(.caption11.weight(.semibold))
                        .foregroundStyle(.orange)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if !compact || focused || !model.takeoverGoal.isEmpty {
                    Text("Jarvis does it in its own browser or straight in the Mac app, without touching your screen. It asks before anything that sends, pays or deletes — and before it ever needs your screen.")
                        .font(.caption11)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            if let e = model.errors["takeover"] {
                Banner(tone: .error, text: e, onClose: { model.errors["takeover"] = nil })
            }
        }
        .card(padding: 14)
        .onChange(of: model.focusTakeoverToken) { _, _ in focused = true }
        .onChange(of: model.unfocusTakeoverToken) { _, _ in focused = false }
        .onAppear { if model.focusTakeoverToken > 0 && model.linkGoal == nil { focused = true } }
    }

    /// "Fill this form": a fill-only Take Over in the browser you were in before opening Jarvis.
    private var fillRow: some View {
        let browser = model.previousBrowser
        return HStack(spacing: 8) {
            Button { model.fillThisForm() } label: {
                Label(browser.map { "Fill this form in \($0)" } ?? "Fill this form",
                      systemImage: "rectangle.and.pencil.and.ellipsis")
            }
            .buttonStyle(PillButtonStyle(kind: .secondary))
            .disabled(browser == nil || model.takeoverStarting || !model.isReady || !model.fillEnabled)
            .help(browser == nil ? "Open a form in Safari, Chrome or another browser first"
                                 : "Jarvis fills the form with your details and stops before submitting or paying")
            Text(browser == nil ? "Open a form in your browser first" : "Your details, never submitted")
                .font(.caption11).foregroundStyle(.tertiary).lineLimit(1)
            Spacer(minLength: 0)
        }
    }

    private var activeRow: some View {
        let t = model.takeover
        let title = t?.paused == true ? "Paused" : t?.waiting == true ? "Waiting for you" : "Jarvis is in control"
        return HStack(spacing: 9) {
            Circle().fill(t?.paused == true || t?.waiting == true ? Theme.warning : Theme.control)
                .frame(width: 8, height: 8)
            VStack(alignment: .leading, spacing: 1) {
                Text(title).font(.body12.weight(.semibold))
                Text(t?.reason ?? t?.step ?? "Working… press esc to stop")
                    .font(.caption11).foregroundStyle(.secondary).lineLimit(1)
            }
            Spacer(minLength: 4)
            if t?.paused == true, t?.waiting == true {
                Button("Resume") { model.resumeTakeover() }.buttonStyle(PillButtonStyle(kind: .prominent))
            }
            Button("Stop") { model.stopTakeover() }.buttonStyle(PillButtonStyle(kind: .destructive))
        }
    }
}

/// Today, before Jarvis has read anything: the permissions it needs on this Mac and a button to read it now.
struct SetupChecklist: View {
    @Environment(AppModel.self) private var model

    private static let rows: [(key: String, title: String, why: String)] = [
        ("full_disk_access", "Full Disk Access", "Mail and Messages"),
        ("calendars", "Calendar", "Your meetings and trips"),
        ("automation_notes", "Notes", "Your notes"),
        ("accessibility", "Accessibility", "Double Tap and Take Over"),
        ("screen_recording", "Screen Recording", "Screenshots in task reviews"),
    ]

    var body: some View {
        let perms = model.fullStatus?.permissions ?? []
        VStack(alignment: .leading, spacing: 12) {
            HStack(alignment: .top, spacing: 10) {
                KindIcon(style: .init(symbol: "checklist", color: Color(nsColor: .systemBlue)))
                VStack(alignment: .leading, spacing: 2) {
                    Text("Set up Jarvis").font(.cardTitle)
                    Text("Let Jarvis read your own Mac, then it prepares your mornings. Everything stays on this Mac.")
                        .font(.body12).foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            VStack(spacing: 0) {
                if perms.isEmpty {
                    Skeleton(lines: [0.7, 0.5, 0.6]).padding(10)
                } else {
                    ForEach(Array(Self.rows.enumerated()), id: \.element.key) { i, row in
                        if i > 0 { RowDivider(inset: 34) }
                        line(row, perms.first { $0.key == row.key })
                    }
                }
            }
            .background(RoundedRectangle(cornerRadius: 9, style: .continuous).fill(Theme.fill))
            if model.runActive {
                Text("Jarvis is reading your Mac. The first read can take a while; keep working as usual.")
                    .font(.caption11).foregroundStyle(.secondary)
            }
            if let e = model.errors["run"] { Banner(tone: .error, text: e, onClose: { model.errors["run"] = nil }) }
            HStack(spacing: 8) {
                Button("Recheck") { model.recheckPermissions() }
                    .buttonStyle(PillButtonStyle(kind: .plain))
                Spacer()
                Button { model.readMyMac() } label: {
                    Label(model.runActive ? "Reading…" : "Read my Mac now", systemImage: "sparkles")
                }
                .buttonStyle(PillButtonStyle(kind: .prominent, small: false))
                .disabled(model.runActive || !model.isReady)
            }
            Text("After this, Jarvis reads overnight while your Mac charges.")
                .font(.caption11).foregroundStyle(.tertiary)
        }
        .card(padding: 14)
        .onAppear { if model.fullStatus?.permissions == nil { model.recheckPermissions() } }
    }

    private func line(_ row: (key: String, title: String, why: String), _ p: Permission?) -> some View {
        let ok = p?.ok == true
        return HStack(spacing: 10) {
            Image(systemName: ok ? "checkmark.circle.fill" : "circle")
                .font(.system(size: 14))
                .foregroundStyle(ok ? Theme.positive : Color.secondary)
                .frame(width: 14)
            VStack(alignment: .leading, spacing: 1) {
                Text(row.title).font(.body12.weight(.medium))
                Text(ok ? row.why : (p?.detail.flatMap { $0.isEmpty ? nil : $0 } ?? row.why))
                    .font(.caption11).foregroundStyle(.secondary).lineLimit(2)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Spacer(minLength: 6)
            if !ok, let s = p?.settings_url, let u = URL(string: s) {
                Button("Grant…") { NSWorkspace.shared.open(u) }
                    .buttonStyle(PillButtonStyle(kind: .secondary))
            }
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 7)
    }
}
