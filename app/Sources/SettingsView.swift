import AppKit
import SwiftUI

struct SettingsView: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        PanelScroll {
            VStack(alignment: .leading, spacing: 22) {
                VStack(alignment: .leading, spacing: 3) {
                    Text("Settings").font(.panelTitle)
                    Text("Everything stays on this Mac unless you turn on cloud models.")
                        .font(.body12).foregroundStyle(.secondary)
                }
                .padding(.horizontal, 4)
                if let e = model.errors["settings"] {
                    Banner(tone: .error, text: e, onClose: { model.errors["settings"] = nil })
                }
                if model.settings == nil && model.fullStatus == nil {
                    SkeletonCards(count: 3)
                } else {
                    SourcesSection()
                    PermissionsSection()
                    OvernightSection()
                    DoubleTapSection()
                    AutofillSection()
                    ModelsSection()
                    ProfileSection()
                    GeneralSection()
                }
            }
            .padding(Theme.gutter)
        }
        .onAppear { model.invalidate("settings") }
    }
}

// MARK: - Building blocks

struct SettingRow<Trailing: View>: View {
    var icon: KindStyle? = nil
    let title: String
    var subtitle: String? = nil
    var subtitleColor: Color? = nil
    @ViewBuilder var trailing: Trailing

    var body: some View {
        HStack(alignment: .center, spacing: 10) {
            if let icon { KindIcon(style: icon, size: 24) }
            VStack(alignment: .leading, spacing: 1) {
                Text(title).font(.body13)
                if let subtitle, !subtitle.isEmpty {
                    Text(subtitle).font(.caption11).foregroundStyle(subtitleColor ?? .secondary)
                        .lineLimit(2).fixedSize(horizontal: false, vertical: true)
                }
            }
            Spacer(minLength: 8)
            trailing
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 8)
        .frame(minHeight: 40)
    }
}

struct Switch: View {
    @Binding var isOn: Bool
    var body: some View {
        Toggle("", isOn: $isOn).toggleStyle(.switch).controlSize(.small).labelsHidden()
    }
}

struct SettingsGroup<Content: View>: View {
    let title: String
    var footer: String? = nil
    @ViewBuilder var content: Content

    var body: some View {
        VStack(alignment: .leading, spacing: 7) {
            SectionLabel(title: title)
            VStack(alignment: .leading, spacing: 0) { content }.card(padding: 0)
            if let footer {
                Text(footer).font(.caption11).foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(.horizontal, 4)
            }
        }
    }
}

// MARK: - Sources

/// Gmail over IMAP with a Google app password (checked with Google, then kept in the Keychain).
struct GmailRow: View {
    @Environment(AppModel.self) private var model
    let source: SourceRow
    @State private var address = ""
    @State private var password = ""
    @State private var busy = false
    @State private var error: String?

    private var connected: Bool { model.gmail?.connected ?? false }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            SettingRow(icon: KindStyle.source("gmail"), title: "Gmail", subtitle: subtitle,
                       subtitleColor: problem ? Theme.warning : nil) {
                if connected {
                    Button("Disconnect") { model.disconnectGmail() }
                        .buttonStyle(PillButtonStyle(kind: .plain))
                }
            }
            if !connected {
                VStack(alignment: .leading, spacing: 6) {
                    Text("Jarvis reads Gmail directly (read-only — nothing is marked read or changed). Turn on 2-Step Verification, create an app password named “Jarvis”, and paste it here. It’s kept in your Keychain.")
                        .font(.caption11).foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                    PanelTextField(placeholder: "you@gmail.com", text: $address)
                    HStack(spacing: 6) {
                        SecureField("App password (16 letters)", text: $password)
                            .textFieldStyle(.plain).font(.body13)
                            .padding(.horizontal, 9).padding(.vertical, 6)
                            .background(RoundedRectangle(cornerRadius: 7).fill(Color(nsColor: .textBackgroundColor)))
                            .overlay(RoundedRectangle(cornerRadius: 7).strokeBorder(Color.secondary.opacity(0.25)))
                            .onSubmit(connect)
                        Button(action: connect) {
                            if busy { ProgressView().controlSize(.mini) } else { Text("Connect") }
                        }
                        .buttonStyle(PillButtonStyle(kind: .prominent))
                        .disabled(busy || !address.contains("@") || password.filter { !$0.isWhitespace }.count != 16)
                    }
                    Button("Create an app password") {
                        _ = SafeOpen.link(URL(string: "https://myaccount.google.com/apppasswords")!)
                    }
                    .buttonStyle(.link).font(.caption11)
                    if let error { Banner(tone: .error, text: error) }
                }
                .padding(.leading, 46).padding(.trailing, 12).padding(.bottom, 8)
            }
        }
        .task { await model.refreshGmail() }
    }

    private func connect() {
        guard !busy else { return }
        busy = true
        error = nil
        Task {
            error = await model.connectGmail(address: address.trimmingCharacters(in: .whitespaces), appPassword: password)
            busy = false
            if error == nil { password = "" }
        }
    }

    private var problem: Bool { connected && ["unavailable", "error"].contains(source.status ?? "") }

    private var subtitle: String {
        guard connected, let a = model.gmail?.address else { return "Not connected" }
        if problem { return source.detail ?? "Couldn't read it" }
        return "\(a) · \(source.items ?? 0) emails"
    }
}

/// Google Calendar is read from each calendar's secret iCal address (no Google sign-in needed).
struct GoogleCalendarRow: View {
    @Environment(AppModel.self) private var model
    let source: SourceRow
    @State private var draft = ""

    private var urls: [String] { model.settings?.settings.google_calendar?.ics_urls ?? [] }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            SettingRow(icon: KindStyle.source("google_calendar"), title: "Google Calendar",
                       subtitle: subtitle, subtitleColor: problem ? Theme.warning : nil) {
                if !urls.isEmpty {
                    Button("Remove") { model.setGoogleCalendar([]) }
                        .buttonStyle(PillButtonStyle(kind: .plain))
                }
            }
            if urls.isEmpty || !draft.isEmpty {
                VStack(alignment: .leading, spacing: 6) {
                    Text("In Google Calendar: Settings › your calendar › Integrate calendar › copy “Secret address in iCal format” and paste it here. It stays on this Mac.")
                        .font(.caption11).foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                    HStack(spacing: 6) {
                        PanelTextField(placeholder: "https://calendar.google.com/calendar/ical/…/basic.ics",
                                       text: $draft, monospaced: true, onSubmit: save)
                        Button("Connect", action: save)
                            .buttonStyle(PillButtonStyle(kind: .prominent))
                            .disabled(!valid)
                    }
                    Button("Open Google Calendar settings") {
                        _ = SafeOpen.link(URL(string: "https://calendar.google.com/calendar/r/settings")!)
                    }
                    .buttonStyle(.link).font(.caption11)
                    if let e = model.errors["gcal"] { Banner(tone: .error, text: e) }
                }
                .padding(.leading, 46).padding(.trailing, 12).padding(.bottom, 8)
            } else {
                Button("Add another calendar") { draft = " " }
                    .buttonStyle(.link).font(.caption11)
                    .padding(.leading, 46).padding(.bottom, 8)
            }
        }
    }

    private var valid: Bool {
        let u = draft.trimmingCharacters(in: .whitespacesAndNewlines)
        return u.hasPrefix("https://calendar.google.com/calendar/ical/") && u.hasSuffix(".ics")
    }

    private func save() {
        guard valid else { return }
        let u = draft.trimmingCharacters(in: .whitespacesAndNewlines)
        model.setGoogleCalendar(Array(Set(urls + [u])).sorted())
        draft = ""
    }

    private var problem: Bool { !urls.isEmpty && ["unavailable", "error"].contains(source.status ?? "") }

    private var subtitle: String {
        if urls.isEmpty { return "Not connected" }
        if problem { return source.detail ?? "Couldn't read it" }
        let n = urls.count == 1 ? "1 calendar" : "\(urls.count) calendars"
        return "\(n) · \(source.items ?? 0) events"
    }
}

struct SourcesSection: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        // The synthetic demo source is for development only: listed just when it is switched on.
        let rows = (model.fullStatus?.sources ?? []).filter { $0.name != "demo" || ($0.enabled ?? false) }
        SettingsGroup(title: "Knowledge sources",
                      footer: "Sources are read-only. Jarvis never changes your mail, messages, notes or files.") {
            if rows.isEmpty {
                Skeleton().padding(12)
            }
            ForEach(Array(rows.enumerated()), id: \.element.name) { i, s in
                if i > 0 { RowDivider(inset: 46) }
                if s.name == "google_calendar" {
                    GoogleCalendarRow(source: s)
                } else if s.name == "gmail" {
                    GmailRow(source: s)
                } else {
                SettingRow(icon: KindStyle.source(s.name), title: Format.sourceName(s.name),
                           subtitle: subtitle(s), subtitleColor: problem(s) ? Theme.warning : nil) {
                    Switch(isOn: Binding(
                        get: { model.settings?.settings.sources?[s.name] ?? s.enabled ?? false },
                        set: { on in
                            model.settings?.settings.sources?[s.name] = on
                            model.setSource(s.name, enabled: on)
                        }))
                }
                }
            }
            if let e = model.errors["sources"] { Banner(tone: .error, text: e).padding(10) }
        }
    }

    private func problem(_ s: SourceRow) -> Bool {
        (s.enabled ?? false) && ["unavailable", "error"].contains(s.status ?? "")
    }

    private func subtitle(_ s: SourceRow) -> String {
        if problem(s) { return s.detail ?? "Unavailable" }
        var parts: [String] = []
        if let n = s.items, n > 0 { parts.append(Format.plural(n, "item")) }
        if let t = s.last_ok ?? s.last_run { parts.append("read " + Format.ago(t, now: model.now)) }
        if !(s.enabled ?? false) { parts.insert("Off", at: 0) }
        else if parts.isEmpty { parts.append("Not read yet. It will be read on the next run") }
        return parts.joined(separator: " · ")
    }
}

// MARK: - Permissions

struct PermissionsSection: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        let perms = model.fullStatus?.permissions ?? []
        SettingsGroup(title: "Permissions",
                      footer: "Jarvis’s engine runs inside this app, so macOS asks about Jarvis. Grant permissions to Jarvis (not Terminal), then come back here.") {
            if let e = model.fullStatus?.permissions_error {
                Banner(tone: .warning, text: e).padding(10)
            }
            ForEach(Array(perms.enumerated()), id: \.element.key) { i, p in
                if i > 0 { RowDivider(inset: 34) }
                HStack(alignment: .center, spacing: 10) {
                    Image(systemName: p.ok == true ? "checkmark.circle.fill" : "exclamationmark.circle.fill")
                        .font(.system(size: 14))
                        .foregroundStyle(p.ok == true ? Theme.positive : Theme.warning)
                        .frame(width: 14)
                    VStack(alignment: .leading, spacing: 1) {
                        Text(p.name ?? Format.humanize(p.key)).font(.body13)
                            .fixedSize(horizontal: false, vertical: true)
                        if let d = p.detail {
                            Text(d).font(.caption11).foregroundStyle(.secondary).lineLimit(3)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                    }
                    Spacer(minLength: 8)
                    if let url = p.settings_url, let u = URL(string: url) {
                        Button(p.ok == true ? "Open" : (p.key == "ollama" ? "Get Ollama" : "Grant…")) {
                            NSWorkspace.shared.open(u)
                        }
                        .buttonStyle(PillButtonStyle(kind: p.ok == true ? .plain : .secondary))
                    }
                }
                .padding(.horizontal, 12)
                .padding(.vertical, 8)
            }
            if perms.isEmpty && model.fullStatus?.permissions_error == nil {
                Skeleton().padding(12)
            }
        }
    }
}

// MARK: - Overnight

struct OvernightSection: View {
    @Environment(AppModel.self) private var model

    private static let slots: [String] = (0..<48).map { String(format: "%02d:%02d", $0 / 2, ($0 % 2) * 30) }

    var body: some View {
        let o = model.settings?.settings.overnight ?? model.status?.overnight
        VStack(alignment: .leading, spacing: 8) {
            SettingsGroup(title: "Overnight",
                          footer: "Runs only on power, while you’re away, inside this window. Heavy work never interrupts you.") {
                SettingRow(icon: .init(symbol: "moon.stars.fill", color: Color(nsColor: .systemIndigo)), title: "Window") {
                    HStack(spacing: 4) {
                        timePicker(o?.window_start ?? "00:30", key: "window_start")
                        Text("to").font(.caption11).foregroundStyle(.secondary)
                        timePicker(o?.window_end ?? "06:30", key: "window_end")
                    }
                }
                RowDivider(inset: 46)
                SettingRow(icon: .init(symbol: "powerplug.fill", color: Color(nsColor: .systemGreen)), title: "Only while charging") {
                    Switch(isOn: Binding(get: { o?.require_ac_power ?? true }, set: { v in
                        model.settings?.settings.overnight?.require_ac_power = v
                        model.setOvernight("require_ac_power", v)
                    }))
                }
                RowDivider(inset: 46)
                SettingRow(icon: .init(symbol: "pause.circle.fill", color: Color(nsColor: .systemGray)), title: "Pause overnight runs",
                           subtitle: (model.status?.paused ?? false) ? "Paused until you turn this off" : nil) {
                    Switch(isOn: Binding(get: { model.status?.paused ?? false }, set: { v in
                        model.status?.paused = v
                        model.setPaused(v)
                    }))
                }
                RowDivider(inset: 12)
                HStack(spacing: 10) {
                    VStack(alignment: .leading, spacing: 1) {
                        Text("Last run").font(.body13)
                        Text(lastRunText).font(.caption11).foregroundStyle(.secondary)
                    }
                    Spacer()
                    Button { model.runOvernight() } label: { Label("Run Now", systemImage: "play.fill") }
                        .buttonStyle(PillButtonStyle(kind: .secondary))
                        .disabled(model.runActive)
                }
                .padding(.horizontal, 12)
                .padding(.vertical, 9)
            }
            if model.runActive { RunProgressCard() }
            if let e = model.errors["run"] ?? model.errors["overnight"] {
                Banner(tone: .error, text: e, onClose: { model.errors["run"] = nil; model.errors["overnight"] = nil })
            }
        }
    }

    private var lastRunText: String {
        guard let r = model.status?.last_run, let started = r.started else { return "Never. Choose Run Now to build your knowledge base" }
        var parts = [Format.ago(r.finished ?? started, now: model.now)]
        if let s = r.status { parts.append(s == "ok" ? "finished" : s) }
        if let secs = r.stats?["seconds"]?.double { parts.append("\(Int(secs.rounded())) s") }
        return parts.joined(separator: " · ")
    }

    private func timePicker(_ value: String, key: String) -> some View {
        Picker("", selection: Binding(get: { value }, set: { v in
            if key == "window_start" { model.settings?.settings.overnight?.window_start = v }
            else { model.settings?.settings.overnight?.window_end = v }
            model.setOvernight(key, v)
        })) {
            ForEach(Self.slots.contains(value) ? Self.slots : [value] + Self.slots, id: \.self) { Text($0).tag($0) }
        }
        .labelsHidden()
        .pickerStyle(.menu)
        .controlSize(.small)
        .fixedSize()
    }
}

// MARK: - Double Tap

struct DoubleTapSection: View {
    @Environment(AppModel.self) private var model
    @State private var showGuide = false
    @State private var copied = false

    var body: some View {
        @Bindable var model = model
        let dt = model.doubletap
        let enabled = model.settings?.settings.doubletap?.enabled ?? dt?.enabled ?? false
        VStack(alignment: .leading, spacing: 8) {
            SettingsGroup(title: "Double Tap",
                          footer: "Tap the key twice in any text field and Jarvis drafts the reply you would write. Nothing is sent until you press send, and nothing you type is logged.") {
                SettingRow(icon: .init(symbol: "keyboard.fill", color: Color(nsColor: .systemPurple)), title: "Double Tap",
                           subtitle: listenerText(dt, enabled: enabled),
                           subtitleColor: enabled && dt?.listener_running == false ? Theme.warning : nil) {
                    Switch(isOn: Binding(get: { enabled }, set: { v in
                        model.settings?.settings.doubletap?.enabled = v
                        model.setDoubleTap(v)
                    }))
                }
                RowDivider(inset: 46)
                SettingRow(icon: .init(symbol: "option", color: Color(nsColor: .systemGray)), title: "Key") {
                    Picker("", selection: Binding(get: { model.settings?.settings.doubletap?.key ?? dt?.key ?? "right_option" },
                                                  set: { v in
                                                      model.settings?.settings.doubletap?.key = v
                                                      model.setDoubleTapKey(v)
                                                  })) {
                        ForEach(Format.keyNames, id: \.0) { k, name in Text(name).tag(k) }
                    }
                    .labelsHidden().pickerStyle(.menu).controlSize(.small).fixedSize()
                }
                if dt?.accessibility == false {
                    RowDivider(inset: 46)
                    SettingRow(icon: .init(symbol: "accessibility", color: Theme.warning), title: "Accessibility needed",
                               subtitle: dt?.accessibility_detail) {
                        Button("Open Settings") {
                            if let u = URL(string: dt?.accessibility_url ?? "") { NSWorkspace.shared.open(u) }
                        }
                        .buttonStyle(PillButtonStyle(kind: .secondary))
                    }
                }
                RowDivider(inset: 12)
                voiceProfile
            }
            if let e = model.errors["doubletap"] { Banner(tone: .error, text: e, onClose: { model.errors["doubletap"] = nil }) }
            tryIt
        }
    }

    private func listenerText(_ dt: DoubleTapStatus?, enabled: Bool) -> String {
        guard enabled else { return "Off" }
        guard let dt else { return "Checking…" }
        if dt.available == false { return dt.unavailable_reason ?? "Not installed" }
        if dt.listener_running == true { return "Listening for \(Format.keyName(dt.key)) twice" }
        if dt.accessibility == false { return "Waiting for Accessibility permission" }
        return "Not listening right now. It starts with the engine"
    }

    // MARK: voice

    @ViewBuilder
    private var voiceProfile: some View {
        let p = model.voice?.profile
        VStack(alignment: .leading, spacing: 8) {
            VStack(alignment: .leading, spacing: 1) {
                Text("Your voice").font(.body13)
                Text(voiceSummary(p)).font(.caption11).foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            let guide = p?["guide"]?.string ?? p?["stats_guide"]?.string ?? ""
            if !guide.isEmpty {
                let lines = guide.split(separator: "\n").map(String.init)
                let shown = showGuide ? lines : Array(lines.filter { $0.hasPrefix("- ") }.prefix(3))
                MarkdownView(shown.joined(separator: "\n"), baseSize: 11.5)
                    .foregroundStyle(.secondary)
            }
            HStack {
                if !guide.isEmpty {
                    Button(showGuide ? "Show less" : "Show the full style guide") {
                        withAnimation(.easeOut(duration: 0.2)) { showGuide.toggle() }
                    }
                    .buttonStyle(LinkButtonStyle())
                }
                Spacer()
                Button {
                    model.rebuildVoice()
                } label: {
                    HStack(spacing: 4) {
                        if model.voiceRebuilding { ProgressView().controlSize(.mini) }
                        Text(model.voiceRebuilding ? "Rebuilding…" : "Rebuild from My Writing")
                    }
                }
                .buttonStyle(PillButtonStyle(kind: .secondary))
                .disabled(model.voiceRebuilding)
                .help("Re-learn your style from your sent mail and messages (takes a minute)")
            }
            if let e = model.errors["voice"] { Banner(tone: .warning, text: e) }
        }
        .padding(12)
    }

    private func voiceSummary(_ p: JSON?) -> String {
        guard let p else { return "Not built yet" }
        let e = p["counts"]?["email"]?.int ?? 0, m = p["counts"]?["message"]?.int ?? 0
        var s = "Learned from \(Format.plural(e, "email")) and \(Format.plural(m, "message"))"
        if let t = p["built_at"]?.double { s += " · " + Format.ago(t, now: model.now) }
        return s
    }

    // MARK: try it

    private var tryIt: some View {
        @Bindable var model = model
        return VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text("Try it").font(.body13.weight(.medium))
                Spacer()
                Picker("", selection: $model.draft.kind) {
                    Text("Message").tag("message")
                    Text("Email").tag("email")
                }
                .labelsHidden().pickerStyle(.segmented).controlSize(.small).fixedSize()
            }
            PanelTextField(placeholder: "Paste a message you got…", text: $model.draft.thread, axis: .vertical)
            HStack(spacing: 8) {
                PanelTextField(placeholder: "From (optional)", text: $model.draft.recipient)
                Button {
                    model.runDraft()
                } label: {
                    HStack(spacing: 4) {
                        if model.draft.busy { ProgressView().controlSize(.mini) }
                        Text(model.draft.busy ? "Drafting…" : "Draft Reply")
                    }
                }
                .buttonStyle(PillButtonStyle(kind: .prominent, small: false))
                .disabled(model.draft.busy || model.draft.thread.trimmingCharacters(in: .whitespaces).isEmpty)
            }
            if let r = model.draft.result {
                VStack(alignment: .leading, spacing: 6) {
                    Text(r.text).font(.body13).textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
                    HStack {
                        Text(draftMeta(r)).font(.caption11).foregroundStyle(.tertiary)
                        Spacer()
                        Button(copied ? "Copied" : "Copy") {
                            NSPasteboard.general.clearContents()
                            NSPasteboard.general.setString(r.text, forType: .string)
                            copied = true
                            DispatchQueue.main.asyncAfter(deadline: .now() + 2) { copied = false }
                        }
                        .buttonStyle(PillButtonStyle(kind: .secondary))
                    }
                }
                .padding(10)
                .background(RoundedRectangle(cornerRadius: 9, style: .continuous).fill(Color.accentColor.opacity(0.08)))
            }
            if let e = model.draft.error { Banner(tone: .error, text: e) }
        }
        .card()
    }

    private func draftMeta(_ r: DraftResult) -> String {
        var parts: [String] = []
        if let n = r.examples_used, n > 0 { parts.append("in your voice from \(Format.plural(n, "example"))") }
        if let ms = r.ms { parts.append(String(format: "%.0f s", ms / 1000)) }
        return parts.joined(separator: " · ")
    }
}

// MARK: - Autofill (Fill with Jarvis)

struct AutofillSection: View {
    @Environment(AppModel.self) private var model

    /// The profile facts forms use (keys shared with the engine's inferred profile).
    static let formFacts: [(key: String, title: String, placeholder: String)] = [
        ("name", "Name", "Jane Appleseed"), ("email", "Email", "jane@example.com"), ("phone", "Phone", "+1 415 555 0100"),
        ("address_line1", "Address", "1 Infinite Loop"), ("address_line2", "Address line 2", "Apt 4"),
        ("city", "City", "Cupertino"), ("state", "State / region", "CA"), ("zip", "Postal code", "95014"),
        ("country", "Country", "United States"), ("company", "Company", "Optional"),
    ]

    var body: some View {
        let enabled = model.settings?.settings.fill?.enabled ?? model.status?.fill?.enabled ?? true
        let button = model.settings?.settings.fill?.button ?? model.status?.fill?.button ?? true
        VStack(alignment: .leading, spacing: 8) {
            SettingsGroup(title: "Autofill",
                          footer: "Fill with Jarvis types these into web forms with Take Over while you watch. It never submits or pays: you press the final button. Your card stays in this Mac’s Keychain, and Jarvis never stores the security code.") {
                SettingRow(icon: .init(symbol: "rectangle.and.pencil.and.ellipsis", color: Theme.control),
                           title: "Fill with Jarvis",
                           subtitle: enabled ? "Notices forms in Safari, Chrome, Arc and other browsers" : "Off") {
                    Switch(isOn: Binding(get: { enabled }, set: { v in
                        model.settings?.settings.fill?.enabled = v
                        model.setFill("enabled", v)
                    }))
                }
                RowDivider(inset: 46)
                SettingRow(icon: .init(symbol: "hand.tap.fill", color: Theme.control), title: "Floating button",
                           subtitle: button ? "Shows “Fill with Jarvis” at the bottom right of the browser window" : "Off. Use Fill This Form in the menu instead") {
                    Switch(isOn: Binding(get: { button }, set: { v in
                        model.settings?.settings.fill?.button = v
                        model.setFill("button", v)
                    }))
                    .disabled(!enabled)
                }
                RowDivider(inset: 46)
                PaymentCardRow()
                if let e = model.errors["autofill"] { Banner(tone: .error, text: e).padding(10) }
            }
            SettingsGroup(title: "Details for forms") {
                ForEach(Array(Self.formFacts.enumerated()), id: \.element.key) { i, f in
                    if i > 0 { RowDivider(inset: 12) }
                    FormFactRow(key: f.key, title: f.title, placeholder: f.placeholder)
                }
                if let e = model.errors["profile"] { Banner(tone: .error, text: e).padding([.horizontal, .bottom], 10) }
            }
        }
    }
}

struct FormFactRow: View {
    @Environment(AppModel.self) private var model
    @Environment(\.snapshotMode) private var snapshot
    let key: String
    let title: String
    let placeholder: String
    @State private var editing = false
    @State private var text = ""
    @State private var hovering = false

    private var value: String? { model.profile?.first(where: { $0.key == key })?.value }

    var body: some View {
        HStack(spacing: 8) {
            Text(title).font(.body12).foregroundStyle(.secondary).frame(width: 104, alignment: .leading).lineLimit(1)
            if editing {
                PanelTextField(placeholder: placeholder, text: $text, onSubmit: save)
                Button("Cancel") { editing = false }.buttonStyle(PillButtonStyle(kind: .plain))
                Button("Save", action: save).buttonStyle(PillButtonStyle(kind: .prominent))
            } else {
                Text(value ?? "Not set").font(.body12).foregroundStyle(value == nil ? .tertiary : .primary)
                    .lineLimit(1).textSelection(.enabled)
                Spacer(minLength: 4)
                if hovering && !snapshot || value == nil {
                    Button { text = value ?? ""; editing = true } label: {
                        Image(systemName: value == nil ? "plus" : "pencil")
                    }
                    .buttonStyle(IconButtonStyle(size: 20)).help(value == nil ? "Add" : "Edit")
                }
                if hovering && !snapshot, value != nil {
                    Button { model.deleteFact(key) } label: { Image(systemName: "trash") }
                        .buttonStyle(IconButtonStyle(size: 20)).help("Remove")
                }
            }
        }
        .padding(.horizontal, 12)
        .frame(minHeight: 34)
        .contentShape(Rectangle())
        .onHover { hovering = $0 }
    }

    private func save() {
        let v = text.trimmingCharacters(in: .whitespacesAndNewlines)
        Task {
            if v.isEmpty {
                if value != nil { model.deleteFact(key) }
                editing = false
            } else if await model.saveFact(key, v) {
                editing = false
            }
        }
    }
}

/// The payment card: add / replace / remove. The number is sent once to the engine, which keeps it only in the
/// Keychain; afterwards Jarvis shows just "Visa •••• 4242, exp 08/29". There is no security-code field on purpose.
struct PaymentCardRow: View {
    @Environment(AppModel.self) private var model
    @State private var editing = false
    @State private var number = ""
    @State private var name = ""
    @State private var expiry = ""
    @State private var zip = ""
    @State private var error: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            SettingRow(icon: .init(symbol: "creditcard.fill", color: Color(nsColor: .systemGreen)), title: "Payment card",
                       subtitle: model.savedCard?.label ?? (model.cardLoaded ? "None saved" : "Checking the Keychain…")) {
                if !editing {
                    if model.savedCard != nil {
                        Button("Remove") { model.removeCard() }.buttonStyle(PillButtonStyle(kind: .plain))
                        Button("Replace") { start() }.buttonStyle(PillButtonStyle(kind: .secondary))
                    } else {
                        Button("Add Card") { start() }.buttonStyle(PillButtonStyle(kind: .secondary))
                            .disabled(!model.isReady)
                    }
                }
            }
            if editing { editor }
            if let e = model.errors["card"] { Banner(tone: .error, text: e).padding(.horizontal, 10) }
        }
    }

    private var editor: some View {
        VStack(alignment: .leading, spacing: 7) {
            PanelTextField(placeholder: "Card number", text: $number, monospaced: true, onSubmit: save)
            HStack(spacing: 6) {
                PanelTextField(placeholder: "Name on card", text: $name, onSubmit: save)
                PanelTextField(placeholder: "MM/YY", text: $expiry, monospaced: true, onSubmit: save).frame(width: 74)
                PanelTextField(placeholder: "Billing ZIP", text: $zip, onSubmit: save).frame(width: 92)
            }
            HStack(spacing: 6) {
                Text(hint).font(.caption11).foregroundStyle(hintIsProblem ? Theme.warning : .secondary)
                    .fixedSize(horizontal: false, vertical: true)
                Spacer(minLength: 6)
                if model.cardSaving { ProgressView().controlSize(.mini) }
                Button("Cancel") { clear(); editing = false }.buttonStyle(PillButtonStyle(kind: .plain))
                Button("Save to Keychain", action: save).buttonStyle(PillButtonStyle(kind: .prominent))
                    .disabled(!valid || model.cardSaving)
            }
            if let error { Banner(tone: .error, text: error) }
        }
        .padding(.leading, 46).padding(.trailing, 12).padding(.bottom, 10)
    }

    private var digits: String { number.filter(\.isNumber) }
    private var luhnOK: Bool { Luhn.valid(digits) }
    private var expiryOK: Bool { expiry.range(of: #"^\s*(0?[1-9]|1[0-2])\s*/\s*(\d{2}|\d{4})\s*$"#, options: .regularExpression) != nil }
    private var valid: Bool { luhnOK && expiryOK && !name.trimmingCharacters(in: .whitespaces).isEmpty }
    private var hintIsProblem: Bool { digits.count >= 12 && !luhnOK }

    private var hint: String {
        if digits.count >= 12 && !luhnOK { return "That number doesn’t look right — check the digits." }
        if luhnOK { return "\(Luhn.brand(digits)) •••• \(digits.suffix(4)). No security code: you type it at checkout." }
        return "Stored only in your Keychain. Jarvis never stores the security code."
    }

    private func start() { clear(); name = model.savedCard?.name ?? ""; zip = model.savedCard?.zip ?? ""; editing = true }
    private func clear() { number = ""; name = ""; expiry = ""; zip = ""; error = nil }

    private func save() {
        guard valid else { return }
        Task {
            if let e = await model.saveCard(number: digits, name: name, expiry: expiry, zip: zip) {
                error = e
            } else {
                clear()
                editing = false
            }
        }
    }
}

enum Luhn {
    static func valid(_ digits: String) -> Bool {
        let d = digits.compactMap { $0.wholeNumberValue }
        guard (12...19).contains(d.count) else { return false }
        var sum = 0
        for (i, n) in d.reversed().enumerated() {
            if i % 2 == 1 { let x = n * 2; sum += x > 9 ? x - 9 : x } else { sum += n }
        }
        return sum % 10 == 0
    }

    static func brand(_ d: String) -> String {
        if d.hasPrefix("4") { return "Visa" }
        if let p2 = Int(d.prefix(2)), (51...55).contains(p2) { return "Mastercard" }
        if let p4 = Int(d.prefix(4)), (2221...2720).contains(p4) { return "Mastercard" }
        if d.hasPrefix("34") || d.hasPrefix("37") { return "Amex" }
        if d.hasPrefix("6011") || d.hasPrefix("65") { return "Discover" }
        return "Card"
    }
}

// MARK: - Models + privacy

/// One switch: Double Tap, Ask and Take Over go through OmniRoute (a gateway on this Mac that forwards to the
/// cloud providers connected in its dashboard) — much faster than the on-device model. Overnight reading stays local.
struct OmniRouteGroup: View {
    @Environment(AppModel.self) private var model
    @State private var busy = false
    @State private var key = ""
    @State private var keyError: String?

    var body: some View {
        let s = model.omniroute
        SettingsGroup(title: "Speed") {
            SettingRow(icon: .init(symbol: "bolt.fill", color: Color(nsColor: .systemOrange)), title: "Use OmniRoute",
                       subtitle: subtitle(s), subtitleColor: (s?.enabled == true && s?.running == false) ? Theme.warning : nil) {
                if busy { ProgressView().controlSize(.mini) }
                Switch(isOn: Binding(get: { s?.enabled ?? false }, set: { v in
                    busy = true
                    Task { await model.setOmniRoute(v); busy = false }
                }))
            }
            VStack(alignment: .leading, spacing: 6) {
                Text("Double Tap, Ask and Take Over use OmniRoute instead of the model on this Mac. The text of those requests (the conversation you’re replying to, your question) goes to the providers you connected in OmniRoute. Overnight reading of your mail and messages, and search, stay on this Mac.")
                    .font(.caption11).foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
                HStack(spacing: 6) {
                    SecureField(s?.has_key == true ? "OmniRoute API key saved — paste to replace" : "OmniRoute API key for Jarvis",
                                text: $key)
                        .textFieldStyle(.plain).font(.body13)
                        .padding(.horizontal, 9).padding(.vertical, 6)
                        .background(RoundedRectangle(cornerRadius: 7).fill(Color(nsColor: .textBackgroundColor)))
                        .overlay(RoundedRectangle(cornerRadius: 7).strokeBorder(Color.secondary.opacity(0.25)))
                    Button("Save") {
                        Task { keyError = await model.saveOmniRouteKey(key); if keyError == nil { key = "" } }
                    }
                    .buttonStyle(PillButtonStyle(kind: .secondary))
                    .disabled(key.trimmingCharacters(in: .whitespaces).count < 8)
                }
                Button("Open OmniRoute dashboard (connect providers, create a key)") {
                    _ = SafeOpen.link(URL(string: s?.dashboard ?? "http://127.0.0.1:20128")!)
                }
                .buttonStyle(.link).font(.caption11)
                if let keyError { Banner(tone: .error, text: keyError) }
            }
            .padding(.horizontal, 12).padding(.bottom, 10)
        }
        .task { await model.refreshOmniRoute() }
    }

    private func subtitle(_ s: OmniRouteStatus?) -> String {
        guard let s, s.enabled == true else { return "Off · replies are written on this Mac" }
        if s.running == false { return s.detail ?? "OmniRoute isn't running" }
        return "On · \(s.model ?? "auto") via \(s.url ?? "127.0.0.1:20128")"
    }
}

struct ModelsSection: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        let models = model.fullStatus?.models ?? [:]
        let cloud = model.settings?.settings.allow_cloud ?? model.status?.allow_cloud ?? false
        VStack(alignment: .leading, spacing: 8) {
            OmniRouteGroup()
            SettingsGroup(title: "Models") {
                ForEach(Array(Format.roleInfo.enumerated()), id: \.element.0) { i, info in
                    if i > 0 { RowDivider(inset: 12) }
                    ModelRow(role: info.0, purpose: info.1,
                             id: model.settings?.settings.models?[info.0] ?? models[info.0]?.id ?? "",
                             status: models[info.0])
                }
                if let e = model.errors["models"] { Banner(tone: .error, text: e).padding(10) }
            }
            SettingsGroup(title: "Privacy") {
                SettingRow(icon: .init(symbol: "icloud.fill", color: Color(nsColor: .systemBlue)), title: "Allow cloud models",
                           subtitle: cloud ? "On. Only roles you point at a cloud provider use it" : "Off. Every model runs on this Mac") {
                    Switch(isOn: Binding(get: { cloud }, set: { v in
                        model.settings?.settings.allow_cloud = v
                        model.setAllowCloud(v)
                    }))
                }
                VStack(alignment: .leading, spacing: 6) {
                    Text("When a role uses a cloud provider (gemini:, openrouter:, anthropic:, omniroute:), the text of that request is sent to the provider: your question or the thread, plus the snippets from your knowledge base it needs. Your knowledge base itself never leaves this Mac, and roles left on ollama: stay local.")
                        .font(.caption11).foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                    let keys = (model.settings?.cloud_keys ?? [:]).filter(\.value).map(\.key).sorted()
                    Text(keys.isEmpty ? "No cloud API keys found." : "API keys found for: " + keys.joined(separator: ", ") + ".")
                        .font(.caption11).foregroundStyle(.tertiary)
                }
                .padding(.horizontal, 12)
                .padding(.bottom, 10)
            }
        }
    }
}

struct ModelRow: View {
    @Environment(AppModel.self) private var model
    let role: String
    let purpose: String
    let id: String
    let status: ModelStatus?
    @State private var editing = false
    @State private var text = ""
    @State private var saving = false

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            VStack(alignment: .leading, spacing: 1) {
                HStack(spacing: 6) {
                    Text(Format.humanize(role)).font(.body13)
                    Spacer(minLength: 8)
                    if !editing {
                        StatusDot(ok: status?.ok)
                        Text(id).font(.system(size: 11.5, design: .monospaced)).foregroundStyle(.secondary).lineLimit(1)
                        if status?.cloud == true { Chip(text: "cloud", color: Color(nsColor: .systemBlue)) }
                        Button { text = id; editing = true } label: { Image(systemName: "pencil") }
                            .buttonStyle(IconButtonStyle(size: 20)).help("Change model")
                    }
                }
                Text(purpose).font(.caption11).foregroundStyle(.secondary)
            }
            if editing {
                HStack(spacing: 6) {
                    PanelTextField(placeholder: "provider:model", text: $text, monospaced: true, onSubmit: save)
                    if saving { ProgressView().controlSize(.mini) }
                    Button("Cancel") { editing = false }.buttonStyle(PillButtonStyle(kind: .plain))
                    Button("Save", action: save).buttonStyle(PillButtonStyle(kind: .prominent))
                }
            }
            if let s = status, s.ok == false, let d = s.detail {
                Text(d).font(.caption11).foregroundStyle(Theme.warning).lineLimit(2)
            }
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 8)
    }

    private func save() {
        let v = text.trimmingCharacters(in: .whitespaces)
        guard !v.isEmpty, v != id else { editing = false; return }
        saving = true
        Task {
            if await model.setModel(role, v) { editing = false }
            saving = false
        }
    }
}

// MARK: - Profile

struct ProfileSection: View {
    @Environment(AppModel.self) private var model
    @State private var newKey = ""
    @State private var newValue = ""
    @State private var showAll = false

    var body: some View {
        let facts = model.profile ?? []
        let shown = showAll ? facts : Array(facts.prefix(8))
        SettingsGroup(title: "About you",
                      footer: "Jarvis uses these to fill forms for you. Inferred facts come from your own mail and documents; edit anything that’s wrong.") {
            ForEach(Array(shown.enumerated()), id: \.element.key) { i, f in
                if i > 0 { RowDivider(inset: 12) }
                FactRow(fact: f)
            }
            if facts.count > 8 {
                RowDivider(inset: 12)
                Button(showAll ? "Show fewer" : "Show all \(facts.count)") { withAnimation { showAll.toggle() } }
                    .buttonStyle(LinkButtonStyle())
                    .padding(.horizontal, 12).padding(.vertical, 9)
            }
            RowDivider(inset: 12)
            HStack(spacing: 6) {
                PanelTextField(placeholder: "New fact", text: $newKey).frame(width: 130)
                PanelTextField(placeholder: "Value", text: $newValue, onSubmit: add)
                Button("Add", action: add)
                    .buttonStyle(PillButtonStyle(kind: .secondary))
                    .disabled(newKey.trimmingCharacters(in: .whitespaces).isEmpty || newValue.trimmingCharacters(in: .whitespaces).isEmpty)
            }
            .padding(10)
            if let e = model.errors["profile"] { Banner(tone: .error, text: e).padding([.horizontal, .bottom], 10) }
        }
    }

    private func add() {
        let k = newKey.trimmingCharacters(in: .whitespaces).lowercased().replacingOccurrences(of: " ", with: "_")
        let v = newValue.trimmingCharacters(in: .whitespaces)
        guard !k.isEmpty, !v.isEmpty else { return }
        Task {
            if await model.saveFact(k, v) { newKey = ""; newValue = "" }
        }
    }
}

struct FactRow: View {
    @Environment(AppModel.self) private var model
    @Environment(\.snapshotMode) private var snapshot
    let fact: ProfileFact
    @State private var hovering = false
    @State private var editing = false
    @State private var text = ""

    var body: some View {
        HStack(spacing: 8) {
            Text(Format.humanize(fact.key)).font(.body12).foregroundStyle(.secondary)
                .frame(width: 118, alignment: .leading).lineLimit(1)
            if editing {
                PanelTextField(placeholder: "Value", text: $text, onSubmit: save)
                Button("Save", action: save).buttonStyle(PillButtonStyle(kind: .prominent))
            } else {
                Text(fact.value).font(.body12).lineLimit(2).textSelection(.enabled)
                Spacer(minLength: 4)
                if hovering && !snapshot {
                    Button { text = fact.value; editing = true } label: { Image(systemName: "pencil") }
                        .buttonStyle(IconButtonStyle(size: 20)).help("Edit")
                    Button { model.deleteFact(fact.key) } label: { Image(systemName: "trash") }
                        .buttonStyle(IconButtonStyle(size: 20)).help("Delete")
                } else if fact.source == "inferred" {
                    Chip(text: "inferred")
                }
            }
        }
        .padding(.horizontal, 12)
        .frame(minHeight: 34)
        .contentShape(Rectangle())
        .onHover { hovering = $0 }
    }

    private func save() {
        Task { if await model.saveFact(fact.key, text) { editing = false } }
    }
}

// MARK: - General

struct GeneralSection: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        SettingsGroup(title: "General") {
            SettingRow(icon: .init(symbol: "power", color: Color(nsColor: .systemGray)), title: "Open at Login",
                       subtitle: model.loginItemNeedsApproval ? "Approve Jarvis in System Settings → Login Items" : nil,
                       subtitleColor: model.loginItemNeedsApproval ? Theme.warning : nil) {
                Switch(isOn: Binding(get: { model.loginItemEnabled }, set: { model.setLoginItem($0) }))
            }
            RowDivider(inset: 46)
            SettingRow(icon: .init(symbol: "cpu", color: Color(nsColor: .systemGray)), title: "Engine", subtitle: engineText) {
                Button("Show Log") { model.backend?.showLog() }.buttonStyle(PillButtonStyle(kind: .plain))
            }
            RowDivider(inset: 46)
            SettingRow(icon: .init(symbol: "folder.fill", color: Color(nsColor: .systemGray)), title: "Data folder",
                       subtitle: (model.status?.home ?? Paths.home.path).replacingOccurrences(of: NSHomeDirectory(), with: "~")) {
                Button("Show") {
                    NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: model.status?.home ?? Paths.home.path)])
                }
                .buttonStyle(PillButtonStyle(kind: .plain))
            }
            RowDivider(inset: 12)
            HStack {
                Text("Jarvis \(Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "")")
                    .font(.caption11).foregroundStyle(.tertiary)
                Spacer()
                Button("Quit Jarvis") { NSApp.terminate(nil) }
                    .buttonStyle(PillButtonStyle(kind: .secondary))
                    .keyboardShortcut("q", modifiers: .command)
            }
            .padding(.horizontal, 12).padding(.vertical, 9)
            if let e = model.errors["general"] { Banner(tone: .error, text: e).padding(10) }
        }
    }

    private var engineText: String {
        switch model.backendState {
        case .ready(let external):
            let port = model.api.port
            if external { return "Using the engine already running on port \(port)" }
            return "Running on 127.0.0.1:\(port)" + (model.backend?.pid.map { " · pid \($0)" } ?? "")
        case .starting(let s): return s
        case .failed(let t, _, _): return t
        }
    }
}
