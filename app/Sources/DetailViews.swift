import AppKit
import SwiftUI

// MARK: - A knowledge-base item (citation target)

struct ItemDetailView: View {
    @Environment(AppModel.self) private var model
    let itemID: Int

    var body: some View {
        VStack(spacing: 0) {
            DetailHeader(title: model.items[itemID]?.title ?? "Source")
            PanelScroll {
                VStack(alignment: .leading, spacing: 14) {
                    if let it = model.items[itemID] {
                        content(it)
                    } else if let e = model.errors["item"] {
                        Banner(tone: .error, text: e)
                    } else {
                        Skeleton(lines: [0.7, 0.4, 1, 0.95, 0.9, 0.6]).card()
                    }
                }
                .padding(Theme.gutter)
            }
        }
    }

    @ViewBuilder
    private func content(_ it: Item) -> some View {
        let style = KindStyle.item(it.kind)
        HStack(alignment: .top, spacing: 10) {
            KindIcon(style: style, size: 30)
            VStack(alignment: .leading, spacing: 3) {
                Text(it.title ?? "Untitled").font(.system(size: 16, weight: .semibold))
                    .fixedSize(horizontal: false, vertical: true)
                    .textSelection(.enabled)
                Text(metaLine(it)).font(.body12).foregroundStyle(.secondary).lineLimit(2)
            }
        }
        if let ex = it.extractions, !ex.isEmpty {
            FlowRow(spacing: 6) {
                ForEach(ex) { e in Chip(text: extractionText(e), symbol: "sparkle", color: Color.accentColor) }
            }
        }
        if let body = it.body, !body.isEmpty {
            Text(body)
                .font(.body13)
                .lineSpacing(2)
                .textSelection(.enabled)
                .fixedSize(horizontal: false, vertical: true)
                .card(padding: 14)
        }
        if let url = it.url, !url.isEmpty {
            Button { model.openTarget(url) } label: {
                Label(openLabel(it), systemImage: url.hasPrefix("message:") ? "envelope" : "arrow.up.right.square")
            }
            .buttonStyle(PillButtonStyle(kind: .secondary))
        }
    }

    private func metaLine(_ it: Item) -> String {
        var parts = [Format.itemKind(it.kind)]
        if let a = it.author, !a.isEmpty { parts.append(a.replacing(/\s*<[^>]+>/, with: "")) }
        if let ts = it.ts { parts.append(Format.stamp(ts)) }
        if it.source == "demo" { parts.append("demo data") }
        return parts.joined(separator: " · ")
    }

    private func openLabel(_ it: Item) -> String {
        switch it.kind {
        case "email": return "Open in Mail"
        case "file", "screenshot": return "Open File"
        default: return "Open Original"
        }
    }

    private func extractionText(_ e: Extraction) -> String {
        let d = e.data
        switch e.kind {
        case "subscription": return [d?["service"]?.string, d?["amount"]?.string.map { "$" + $0 }].compactMap { $0 }.joined(separator: " ")
        case "flight": return [d?["airline"]?.string, d?["flight_number"]?.string].compactMap { $0 }.joined(separator: " ")
        case "hotel": return d?["name"]?.string ?? "Hotel"
        case "receipt": return [d?["merchant"]?.string, d?["amount"]?.string.map { "$" + $0 }].compactMap { $0 }.joined(separator: " ")
        case "task": return "Commitment" + (d?["due"]?.string.map { " · due \($0)" } ?? "")
        default: return Format.humanize(e.kind ?? "fact")
        }
    }
}

// MARK: - A prepared document (meeting brief, itinerary)

struct DocumentView: View {
    @Environment(AppModel.self) private var model
    let title: String
    let markdown: String
    let file: String?

    var body: some View {
        VStack(spacing: 0) {
            DetailHeader(title: title, trailing: file.map { f in
                AnyView(Button { model.openTarget(f) } label: { Label("Open", systemImage: "arrow.up.right.square") }
                    .buttonStyle(PillButtonStyle(kind: .plain))
                    .help("Open the prepared file"))
            })
            PanelScroll {
                MarkdownView(markdown, baseSize: 13)
                    .textSelection(.enabled)
                    .environment(\.openURL, OpenURLAction { url in model.handleLink(url, citations: []) })
                    .padding(.horizontal, Theme.gutter + 2)
                    .padding(.vertical, 12)
            }
        }
    }
}

// MARK: - New task

struct NewTaskView: View {
    @Environment(AppModel.self) private var model
    @State private var kind: String?
    @State private var values: [String: String] = [:]
    @State private var dates: [String: Date] = [:]
    @State private var error: String?
    @State private var starting = false

    init(initialKind: String? = nil, initialValues: [String: String] = [:]) {
        _kind = State(initialValue: initialKind)
        _values = State(initialValue: initialValues)
    }

    private let multiline: Set<String> = ["instructions", "notes", "goal"]
    private let dateParams: Set<String> = ["check_in", "check_out"]
    private let required: [String: Set<String>] = [
        "fill_form": ["url"], "book_travel": ["destination", "check_in", "check_out"], "cancel_subscription": ["service"],
        "expense_report": ["report_path"], "custom": ["goal"], "desktop": ["app", "goal"],
    ]

    var body: some View {
        VStack(spacing: 0) {
            DetailHeader(title: "New Task")
            PanelScroll {
                VStack(alignment: .leading, spacing: 16) {
                    VStack(alignment: .leading, spacing: 3) {
                        Text("New task").font(.panelTitle)
                        Text("Sentient works in its own window with its own cursor, and stops for your approval before anything is submitted, paid, booked or sent.")
                            .font(.body12).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                    }
                    .padding(.horizontal, 4)
                    if let wfs = model.workflows {
                        picker(wfs)
                        if let wf = wfs.first(where: { $0.kind == kind }) { form(wf) }
                    } else if let e = model.errors["newtask"] {
                        Banner(tone: .error, text: e)
                    } else {
                        SkeletonCards(count: 3)
                    }
                }
                .padding(Theme.gutter)
            }
        }
    }

    private func picker(_ wfs: [Workflow]) -> some View {
        VStack(spacing: 0) {
            ForEach(Array(wfs.enumerated()), id: \.element.kind) { i, wf in
                if i > 0 { RowDivider(inset: 46) }
                Button {
                    withAnimation(.easeOut(duration: 0.15)) { kind = wf.kind; error = nil }
                } label: {
                    HStack(spacing: 10) {
                        KindIcon(style: KindStyle.task(wf.kind), size: 24)
                        VStack(alignment: .leading, spacing: 1) {
                            Text(wf.title).font(.body13.weight(kind == wf.kind ? .semibold : .regular))
                            if let d = wf.description {
                                Text(d).font(.caption11).foregroundStyle(.secondary).lineLimit(2)
                                    .fixedSize(horizontal: false, vertical: true)
                            }
                        }
                        Spacer(minLength: 4)
                        Image(systemName: kind == wf.kind ? "checkmark.circle.fill" : "circle")
                            .foregroundStyle(kind == wf.kind ? Color.accentColor : Color.secondary.opacity(0.4))
                    }
                    .padding(.horizontal, 12)
                    .padding(.vertical, 8)
                    .background(kind == wf.kind ? Color.accentColor.opacity(0.07) : .clear)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
            }
        }
        .card(padding: 0)
    }

    private func form(_ wf: Workflow) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            ForEach(wf.params, id: \.self) { p in
                let (label, placeholder) = Format.paramLabel(p)
                let req = required[wf.kind]?.contains(p) == true
                VStack(alignment: .leading, spacing: 5) {
                    Text(label + (req ? "" : " (optional)")).font(.system(size: 11.5, weight: .medium)).foregroundStyle(.secondary)
                    if dateParams.contains(p) {
                        DatePicker("", selection: Binding(get: { dates[p] ?? defaultDate(p) }, set: { dates[p] = $0 }),
                                   displayedComponents: .date)
                            .labelsHidden()
                            .datePickerStyle(.field)
                            .controlSize(.small)
                            .fixedSize()
                    } else {
                        PanelTextField(placeholder: placeholder,
                                       text: Binding(get: { values[p] ?? "" }, set: { values[p] = $0 }),
                                       axis: multiline.contains(p) ? .vertical : .horizontal)
                    }
                }
            }
            if let error { Banner(tone: .error, text: error) }
            HStack {
                Spacer()
                Button("Cancel") { model.pop() }.buttonStyle(PillButtonStyle(kind: .secondary, small: false))
                Button {
                    start(wf)
                } label: {
                    HStack(spacing: 5) {
                        if starting { ProgressView().controlSize(.mini) }
                        Text("Start Task")
                    }
                }
                .buttonStyle(PillButtonStyle(kind: .prominent, small: false))
                .disabled(starting || !complete(wf))
            }
        }
        .card(padding: 14)
    }

    private func defaultDate(_ p: String) -> Date {
        Date().addingTimeInterval(p == "check_out" ? 8 * 86400 : 7 * 86400)
    }

    private func complete(_ wf: Workflow) -> Bool {
        (required[wf.kind] ?? []).allSatisfy { p in
            dateParams.contains(p) || !(values[p] ?? "").trimmingCharacters(in: .whitespaces).isEmpty
        }
    }

    private func start(_ wf: Workflow) {
        var params: [String: String] = [:]
        let f = DateFormatter()
        f.dateFormat = "yyyy-MM-dd"
        f.locale = Locale(identifier: "en_US_POSIX")
        for p in wf.params {
            if dateParams.contains(p) { params[p] = f.string(from: dates[p] ?? defaultDate(p)) }
            else if let v = values[p]?.trimmingCharacters(in: .whitespacesAndNewlines), !v.isEmpty { params[p] = v }
        }
        starting = true
        error = nil
        Task {
            let err = await model.createTask(kind: wf.kind, params: params)
            starting = false
            if let err { error = err } else { model.pop() }
        }
    }
}
