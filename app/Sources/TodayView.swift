import SwiftUI

struct TodayView: View {
    @Environment(AppModel.self) private var model
    @State private var briefingExpanded = false

    var body: some View {
        PanelScroll {
            VStack(alignment: .leading, spacing: 18) {
                greeting
                if model.runActive { RunProgressCard() }
                if let e = model.errors["today"] {
                    Banner(tone: .error, text: e, onClose: { model.errors["today"] = nil })
                }
                if model.cards == nil && model.briefing == nil {
                    SkeletonCards(count: 4)
                } else if isEmptyKnowledge {
                    SetupChecklist()
                    TakeOverBox(compact: true)
                } else {
                    if let md = model.briefing?.briefing?.body_md, !md.isEmpty { briefingCard(md) }
                    cardGroups
                    TakeOverBox(compact: true)
                }
            }
            .padding(Theme.gutter)
        }
    }

    private var isEmptyKnowledge: Bool {
        (model.status?.counts?.items ?? 1) == 0 && (model.cards ?? []).isEmpty && model.briefing?.briefing == nil
    }

    // MARK: Greeting

    private var greeting: some View {
        VStack(alignment: .leading, spacing: 4) {
            let name = model.status?.name?.split(separator: " ").first.map(String.init)
            Text(Format.greeting(now: model.now) + (name.map { ", \($0)" } ?? ""))
                .font(.panelTitle)
            HStack(spacing: 6) {
                Text(Format.longDay(model.now))
                if let line = preparedLine {
                    Text("·").foregroundStyle(.tertiary)
                    Text(line)
                }
            }
            .font(.body12)
            .foregroundStyle(.secondary)
            .lineLimit(1)
        }
        .padding(.horizontal, 4)
    }

    private var preparedLine: String? {
        guard let run = model.briefing?.last_run ?? model.status?.last_run, let finished = run.finished else {
            return model.status?.last_run == nil && model.status != nil ? "No overnight run yet" : nil
        }
        let n = model.briefing?.prepared?.cards?.count ?? run.stats?["cards_open"]?.int ?? 0
        let when = Format.ago(finished, now: model.now)
        return n > 0 ? "Prepared \(Format.plural(n, "thing")) \(when)" : "Last run \(when)"
    }

    // MARK: Briefing

    private func briefingCard(_ md: String) -> some View {
        let blocks = Markdown.droppingGreeting(Markdown.parse(md))
        let cut = collapsedCount(blocks)
        let shown = briefingExpanded ? blocks : Array(blocks.prefix(cut))
        return VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 6) {
                Image(systemName: "sun.horizon.fill")
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundStyle(Theme.sunrise)
                Text("Morning briefing").font(.sectionLabel).foregroundStyle(.secondary)
                Spacer()
                if let ts = model.briefing?.briefing?.created_at {
                    Text(Format.ago(ts, now: model.now)).font(.caption11).foregroundStyle(.tertiary)
                }
            }
            MarkdownView(blocks: shown, baseSize: 12.5)
                .environment(\.openURL, OpenURLAction { url in model.handleLink(url, citations: []) })
            if cut < blocks.count {
                Button(briefingExpanded ? "Show less" : "Read the full briefing") {
                    withAnimation(.easeOut(duration: 0.2)) { briefingExpanded.toggle() }
                }
                .buttonStyle(LinkButtonStyle())
            }
        }
        .card(padding: 14)
    }

    /// Collapsed: everything before the third heading (summary, Today, Tomorrow).
    private func collapsedCount(_ blocks: [MDBlock]) -> Int {
        var headings = 0
        for (i, b) in blocks.enumerated() {
            if case .heading = b {
                headings += 1
                if headings == 3 { return i }
            }
        }
        return min(blocks.count, 8)
    }

    // MARK: Cards

    @ViewBuilder
    private var cardGroups: some View {
        let cards = model.cards ?? []
        if cards.isEmpty {
            VStack(spacing: 6) {
                Image(systemName: "checkmark.seal").font(.system(size: 24, weight: .light)).foregroundStyle(.tertiary)
                Text("You're all caught up").font(.system(size: 13, weight: .semibold))
                Text("Jarvis will prepare more overnight.").font(.body12).foregroundStyle(.secondary)
            }
            .frame(maxWidth: .infinity)
            .padding(.vertical, 18)
        } else {
            let groups: [(String, [Card])] = [
                ("Needs you soon", cards.filter { ($0.priority ?? 2) <= 1 }),
                ("Coming up", cards.filter { ($0.priority ?? 2) == 2 }),
                ("Later", cards.filter { ($0.priority ?? 2) >= 3 }),
            ].filter { !$0.1.isEmpty }
            ForEach(groups, id: \.0) { title, items in
                VStack(alignment: .leading, spacing: 8) {
                    SectionLabel(title: title, count: items.count)
                    ForEach(items) { c in
                        CardRow(card: c)
                            .transition(.asymmetric(insertion: .opacity, removal: .move(edge: .leading).combined(with: .opacity)))
                    }
                }
            }
        }
    }
}

/// Live progress of an overnight run (Today and Settings).
struct RunProgressCard: View {
    @Environment(AppModel.self) private var model
    var showStop = true

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 8) {
                ProgressView().controlSize(.small)
                VStack(alignment: .leading, spacing: 1) {
                    Text(model.runCurrent?.stop_requested == true ? "Stopping after this step…" : "Preparing overnight now")
                        .font(.cardTitle)
                    if let started = model.runCurrent?.started ?? model.runCurrent?.external?.started {
                        Text("Started \(Format.ago(started, now: model.now))").font(.caption11).foregroundStyle(.secondary)
                    }
                }
                Spacer()
                if showStop, model.runCurrent?.running == true, model.runCurrent?.stop_requested != true {
                    Button("Stop") { model.stopOvernight() }.buttonStyle(PillButtonStyle(kind: .secondary))
                }
            }
            let lines = (model.runCurrent?.lines ?? []).suffix(4)
            if !lines.isEmpty {
                VStack(alignment: .leading, spacing: 2) {
                    ForEach(Array(lines.enumerated()), id: \.offset) { i, l in
                        Text(l.msg)
                            .font(.system(size: 11, design: .monospaced))
                            .foregroundStyle(i == lines.count - 1 ? .primary : .secondary)
                            .lineLimit(1)
                            .truncationMode(.middle)
                    }
                }
                .padding(8)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(RoundedRectangle(cornerRadius: 8, style: .continuous).fill(Theme.fill))
            }
        }
        .card()
    }
}

struct CardRow: View {
    @Environment(AppModel.self) private var model
    @Environment(\.snapshotMode) private var snapshot
    let card: Card
    @State private var hovering = false

    var body: some View {
        let style = KindStyle.card(card.kind)
        HStack(alignment: .top, spacing: 10) {
            KindIcon(style: style)
            VStack(alignment: .leading, spacing: 4) {
                HStack(alignment: .firstTextBaseline, spacing: 6) {
                    Text(Format.cleanTitle(card))
                        .font(.cardTitle)
                        .lineLimit(2)
                        .fixedSize(horizontal: false, vertical: true)
                    Spacer(minLength: 4)
                    if hovering && !snapshot {
                        hoverButtons
                    } else if let due = card.due_ts {
                        dueChip(due)
                    }
                }
                if let s = card.summary, !s.isEmpty {
                    Text(s)
                        .font(.body12)
                        .foregroundStyle(.secondary)
                        .lineLimit(3)
                        .fixedSize(horizontal: false, vertical: true)
                }
                actions.padding(.top, 4)
            }
        }
        .card()
        .contentShape(Rectangle())
        .onHover { h in withAnimation(.easeOut(duration: 0.12)) { hovering = h } }
        .contextMenu {
            Button("Mark as Done") { model.setCard(card, status: "done") }
            Button("Dismiss") { model.setCard(card, status: "dismissed") }
        }
    }

    private func dueChip(_ due: Double) -> some View {
        // Day only: the summary already says the time (and due_ts can be a meeting's end).
        let text = Format.due(due, now: model.now)
        let soon = due - model.now < 36 * 3600
        return Text(text)
            .font(.system(size: 11, weight: .medium))
            .foregroundStyle(text == "Overdue" ? Theme.negative : soon ? Theme.warning : Color.secondary)
            .lineLimit(1)
            .fixedSize()
    }

    private var hoverButtons: some View {
        HStack(spacing: 0) {
            Button { model.setCard(card, status: "done") } label: { Image(systemName: "checkmark") }
                .buttonStyle(IconButtonStyle(size: 20)).help("Done")
            Button { model.setCard(card, status: "dismissed") } label: { Image(systemName: "xmark") }
                .buttonStyle(IconButtonStyle(size: 20)).help("Dismiss")
        }
        .padding(.vertical, -4)
    }

    @ViewBuilder
    private var actions: some View {
        let list = Array((card.actions ?? []).enumerated())
        if let tid = model.cardStarted[card.id] {
            Button { model.show(.tasks) } label: {
                Label("Started. Follow it in Tasks", systemImage: "checkmark.circle.fill")
            }
            .buttonStyle(LinkButtonStyle())
            .help("Task #\(tid)")
        } else if !list.isEmpty {
            FlowRow(spacing: 6) {
                ForEach(list, id: \.offset) { i, a in
                    Button { model.perform(card, actionAt: i) } label: {
                        HStack(spacing: 4) {
                            if model.cardBusy.contains(card.id) && a.type == "task" {
                                ProgressView().controlSize(.mini)
                            } else if let sym = symbol(a) {
                                Image(systemName: sym).font(.system(size: 10, weight: .semibold))
                            }
                            Text(label(a))
                        }
                    }
                    .buttonStyle(PillButtonStyle(kind: kind(a, index: i)))
                    .disabled(model.cardBusy.contains(card.id))
                }
                if let draft = suggestedReply {
                    Button {
                        NSPasteboard.general.clearContents()
                        NSPasteboard.general.setString(draft, forType: .string)
                        model.flash("Suggested reply copied — paste it in Messages", symbol: "doc.on.doc.fill")
                    } label: {
                        HStack(spacing: 4) {
                            Image(systemName: "doc.on.doc").font(.system(size: 10, weight: .semibold))
                            Text("Copy suggested reply")
                        }
                    }
                    .buttonStyle(PillButtonStyle(kind: .prominent))
                }
            }
        }
    }

    /// Reply cards carry a reply drafted overnight in your voice: "**Suggested reply** …" then "> " lines.
    private var suggestedReply: String? {
        guard card.kind == "reply", let md = card.body_md,
              let r = md.range(of: "**Suggested reply**") else { return nil }
        var lines: [String] = []
        for ln in md[r.upperBound...].split(separator: "\n", omittingEmptySubsequences: false).dropFirst() {
            if ln.hasPrefix(">") { lines.append(ln.dropFirst().trimmingCharacters(in: .whitespaces)) }
            else if !lines.isEmpty { break }
        }
        let text = lines.joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines)
        return text.isEmpty ? nil : text
    }

    private func label(_ a: CardAction) -> String {
        var l = a.label ?? "Open"
        if l.hasPrefix("Open: ") { l = String(l.dropFirst(6)) }
        return l.count > 34 ? String(l.prefix(32)) + "…" : l
    }

    private func symbol(_ a: CardAction) -> String? {
        switch a.type {
        case "task": return "sparkles"
        case "ask": return "bubble.left"
        case "open":
            let u = a.url ?? ""
            if u.hasPrefix("sms:") || u.hasPrefix("imessage:") { return "message" }
            return u.hasPrefix("message:") ? "envelope" : (u.hasPrefix("http") ? "arrow.up.right" : "doc.text")
        default: return nil
        }
    }

    private func kind(_ a: CardAction, index: Int) -> PillKind {
        if a.type == "dismiss" { return .plain }
        // The one main thing to do: start a task, or open something Jarvis prepared (a brief, a report).
        func isMain(_ x: CardAction) -> Bool {
            if x.type == "task" { return true }
            if x.type == "open", let u = x.url ?? x.href {
                return !(u.hasPrefix("message:") || u.hasPrefix("http") || u.hasPrefix("sms:") || u.hasPrefix("imessage:"))
            }
            return false
        }
        let firstMain = (card.actions ?? []).firstIndex(where: isMain)
        return index == firstMain ? .prominent : .secondary
    }
}

/// Lays children out left to right, wrapping onto new lines.
struct FlowRow: Layout {
    var spacing: CGFloat = 6

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let maxW = proposal.width ?? .infinity
        var x: CGFloat = 0, y: CGFloat = 0, rowH: CGFloat = 0, widest: CGFloat = 0
        for s in subviews {
            let sz = s.sizeThatFits(.unspecified)
            if x > 0 && x + sz.width > maxW { y += rowH + spacing; x = 0; rowH = 0 }
            x += sz.width + spacing
            rowH = max(rowH, sz.height)
            widest = max(widest, x - spacing)
        }
        return CGSize(width: proposal.width ?? widest, height: y + rowH)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        var x = bounds.minX, y = bounds.minY, rowH: CGFloat = 0
        for s in subviews {
            let sz = s.sizeThatFits(.unspecified)
            if x > bounds.minX && x + sz.width > bounds.maxX { y += rowH + spacing; x = bounds.minX; rowH = 0 }
            s.place(at: CGPoint(x: x, y: y), proposal: ProposedViewSize(sz))
            x += sz.width + spacing
            rowH = max(rowH, sz.height)
        }
    }
}
