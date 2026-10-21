import SwiftUI

struct AskView: View {
    @Environment(AppModel.self) private var model
    @Environment(\.snapshotMode) private var snapshot
    @FocusState private var focused: Bool

    private let suggestions = [
        "What’s on my calendar tomorrow?",
        "Which subscriptions renew soon?",
        "What did I promise people this week?",
        "When is my next flight?",
    ]

    var body: some View {
        @Bindable var model = model
        VStack(spacing: 0) {
            conversation
            Rectangle().fill(Theme.hairline).frame(height: 0.5)
            inputBar
        }
        .onAppear { if !snapshot { focused = true } }
        .onChange(of: model.focusAskToken) { _, _ in focused = true }
    }

    @ViewBuilder
    private var conversation: some View {
        if snapshot {
            turns.padding(Theme.gutter)
        } else {
            ScrollViewReader { proxy in
                ScrollView {
                    turns.padding(Theme.gutter)
                    Color.clear.frame(height: 1).id("bottom")
                }
                .onChange(of: model.askTurns) { _, _ in
                    withAnimation(.easeOut(duration: 0.25)) { proxy.scrollTo("bottom", anchor: .bottom) }
                }
                .onAppear { proxy.scrollTo("bottom", anchor: .bottom) }
            }
            .frame(maxHeight: .infinity)
        }
    }

    @ViewBuilder
    private var turns: some View {
        if model.askTurns.isEmpty {
            empty
        } else {
            VStack(alignment: .leading, spacing: 18) {
                HStack {
                    Text("Answers come only from what’s on this Mac.").font(.caption11).foregroundStyle(.tertiary)
                    Spacer()
                    Button("Clear") { model.clearConversation() }
                        .buttonStyle(LinkButtonStyle())
                        .disabled(model.asking)
                }
                ForEach(model.askTurns) { turn in
                    TurnView(turn: turn)
                }
            }
        }
    }

    private var empty: some View {
        VStack(alignment: .leading, spacing: 16) {
            VStack(alignment: .leading, spacing: 6) {
                Image(systemName: "bubble.left.and.text.bubble.right")
                    .font(.system(size: 22, weight: .regular))
                    .foregroundStyle(Theme.sunrise)
                    .padding(.bottom, 4)
                Text("Ask about your life on this Mac").font(.panelTitle)
                Text("Sentient answers from your mail, messages, notes, calendar and files, and shows where each answer came from. It runs on the local model, so an answer takes a little while.")
                    .font(.body12)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            .padding(.horizontal, 4)
            VStack(alignment: .leading, spacing: 6) {
                SectionLabel(title: "Try")
                ForEach(suggestions, id: \.self) { q in
                    Button { model.ask(q) } label: {
                        HStack {
                            Text(q).font(.body13)
                            Spacer()
                            Image(systemName: "arrow.up.right").font(.system(size: 10, weight: .semibold)).foregroundStyle(.tertiary)
                        }
                        .padding(.horizontal, 12)
                        .frame(height: 34)
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(SuggestionStyle())
                }
            }
        }
        .padding(.top, 8)
    }

    private var inputBar: some View {
        @Bindable var model = model
        return HStack(alignment: .bottom, spacing: 8) {
            TextField("Ask anything…", text: $model.askInput, axis: .vertical)
                .textFieldStyle(.plain)
                .font(.body13)
                .lineLimit(1...4)
                .focused($focused)
                .onSubmit { model.ask(model.askInput) }
                .padding(.horizontal, 12)
                .padding(.vertical, 8)
                .background(RoundedRectangle(cornerRadius: 17, style: .continuous).fill(Theme.card))
                .overlay(RoundedRectangle(cornerRadius: 17, style: .continuous).strokeBorder(Theme.cardStroke, lineWidth: 0.5))
            if model.asking {
                Button { model.cancelAsk() } label: {
                    Image(systemName: "stop.circle.fill").font(.system(size: 26)).foregroundStyle(.secondary)
                }
                .buttonStyle(.plain)
                .help("Stop (Esc)")
            } else {
                Button { model.ask(model.askInput) } label: {
                    Image(systemName: "arrow.up.circle.fill")
                        .font(.system(size: 26))
                        .foregroundStyle(model.askInput.trimmingCharacters(in: .whitespaces).isEmpty ? Color.secondary.opacity(0.5) : Color.accentColor)
                }
                .buttonStyle(.plain)
                .disabled(model.askInput.trimmingCharacters(in: .whitespaces).isEmpty)
                .help("Ask (Return)")
            }
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 10)
    }
}

struct SuggestionStyle: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View {
        Inner(configuration: configuration)
    }
    private struct Inner: View {
        let configuration: Configuration
        @State private var hovering = false
        var body: some View {
            configuration.label
                .background(RoundedRectangle(cornerRadius: 10, style: .continuous)
                    .fill(hovering || configuration.isPressed ? Theme.fillHover : Theme.card))
                .overlay(RoundedRectangle(cornerRadius: 10, style: .continuous).strokeBorder(Theme.cardStroke, lineWidth: 0.5))
                .onHover { hovering = $0 }
        }
    }
}

struct TurnView: View {
    @Environment(AppModel.self) private var model
    let turn: AskTurn

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Spacer(minLength: 50)
                Text(turn.question)
                    .font(.body13)
                    .foregroundStyle(.white)
                    .padding(.horizontal, 12)
                    .padding(.vertical, 8)
                    .background(RoundedRectangle(cornerRadius: 16, style: .continuous).fill(Color.accentColor))
                    .textSelection(.enabled)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let r = turn.result {
                answer(r)
            } else if let e = turn.error {
                Banner(tone: .error, text: e, actionTitle: "Try again", action: { model.ask(turn.question) })
            } else if turn.cancelled {
                Text("Stopped.").font(.body12).foregroundStyle(.secondary).padding(.leading, 4)
            } else {
                ThinkingView(started: turn.started)
            }
        }
    }

    private func answer(_ r: AskResult) -> some View {
        let cites = r.citations ?? []
        return VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .top, spacing: 8) {
                BrandMark(size: 18).padding(.top, 1)
                MarkdownView(r.answer, citations: true, baseSize: 13)
                    .textSelection(.enabled)
                    .environment(\.openURL, OpenURLAction { url in model.handleLink(url, citations: cites) })
            }
            if !cites.isEmpty {
                VStack(alignment: .leading, spacing: 0) {
                    ForEach(Array(cites.enumerated()), id: \.offset) { i, c in
                        if i > 0 { RowDivider(inset: 36) }
                        CitationRow(citation: c)
                    }
                }
                .card(padding: 0)
                .padding(.leading, 26)
            }
            if let f = turn.finished {
                Text("Answered in \(Int(f.timeIntervalSince(turn.started).rounded())) s on this Mac")
                    .font(.caption11).foregroundStyle(.tertiary)
                    .padding(.leading, 26)
            }
        }
    }
}

struct CitationRow: View {
    @Environment(AppModel.self) private var model
    let citation: Citation
    @State private var hovering = false

    var body: some View {
        Button {
            if let id = citation.item_id { model.push(.item(id)) }
        } label: {
            HStack(spacing: 8) {
                Text("\(citation.n)")
                    .font(.system(size: 10, weight: .bold).monospacedDigit())
                    .foregroundStyle(Color.accentColor)
                    .frame(width: 18, height: 18)
                    .background(Circle().fill(Color.accentColor.opacity(0.13)))
                Image(systemName: KindStyle.item(citation.kind).symbol)
                    .font(.system(size: 11))
                    .foregroundStyle(KindStyle.item(citation.kind).color)
                    .frame(width: 14)
                Text(citation.title ?? "Untitled").font(.body12).lineLimit(1)
                Spacer(minLength: 6)
                if let ts = citation.ts {
                    Text(Format.shortDay(ts)).font(.caption11).foregroundStyle(.tertiary)
                }
                Image(systemName: "chevron.right").font(.system(size: 9, weight: .semibold)).foregroundStyle(.tertiary)
            }
            .padding(.horizontal, 10)
            .frame(height: 32)
            .background(hovering ? Theme.fill : .clear)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .onHover { hovering = $0 }
    }
}

/// A calm progress state for the 15–60 s a local answer takes.
struct ThinkingView: View {
    let started: Date
    @Environment(\.snapshotMode) private var snapshot

    var body: some View {
        TimelineView(.periodic(from: started, by: 1)) { ctx in
            let s = max(0, Int(ctx.date.timeIntervalSince(started)))
            HStack(alignment: .center, spacing: 10) {
                PulsingDots(animate: !snapshot)
                VStack(alignment: .leading, spacing: 2) {
                    Text(stage(s)).font(.body13)
                    Text(s < 3 ? "Esc to stop" : "\(s) s · Esc to stop").font(.caption11).foregroundStyle(.tertiary)
                }
            }
            .padding(.leading, 4)
        }
    }

    private func stage(_ s: Int) -> String {
        switch s {
        case ..<3: return "Searching your knowledge base…"
        case ..<9: return "Reading the most relevant mail, notes and events…"
        case ..<30: return "Writing an answer on this Mac…"
        default: return "Still working. Local models take a little while."
        }
    }
}

struct PulsingDots: View {
    var animate = true
    @State private var on = false
    var body: some View {
        HStack(spacing: 4) {
            ForEach(0..<3) { i in
                Circle()
                    .fill(Theme.sunrise)
                    .frame(width: 6, height: 6)
                    .opacity(animate ? (on ? 1 : 0.3) : [1, 0.65, 0.3][i])
                    .animation(animate ? .easeInOut(duration: 0.6).repeatForever().delay(Double(i) * 0.2) : nil, value: on)
            }
        }
        .onAppear { on = animate ? true : false }
    }
}
