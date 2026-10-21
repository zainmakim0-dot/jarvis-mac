import SwiftUI

/// The whole panel: header with the section switcher, then the section (or a pushed detail view).
struct PanelView: View {
    @Environment(AppModel.self) private var model
    @Environment(\.snapshotMode) private var snapshot

    var body: some View {
        VStack(spacing: 0) {
            PanelHeader()
            Rectangle().fill(Theme.hairline).frame(height: 0.5)
            ZStack {
                content
            }
            .frame(maxWidth: .infinity, maxHeight: snapshot ? nil : .infinity, alignment: .top)
        }
        .frame(width: Theme.panelWidth)
        .frame(height: snapshot ? nil : Theme.panelHeight, alignment: .top)
        .overlay(alignment: .bottom) { ToastView() }
    }

    @ViewBuilder
    private var content: some View {
        switch model.backendState {
        case .starting(let message) where model.status == nil:
            StartingView(message: message)
        case .failed(let title, let message, let hint):
            FailedView(title: title, message: message, hint: hint)
        default:
            if let route = model.routes.last {
                RouteView(route: route)
                    .id(route)
                    .transition(.asymmetric(insertion: .move(edge: .trailing).combined(with: .opacity),
                                            removal: .move(edge: .trailing).combined(with: .opacity)))
            } else {
                SectionView(section: model.section)
            }
        }
    }
}

struct SectionView: View {
    let section: PanelSection
    var body: some View {
        switch section {
        case .today: TodayView()
        case .ask: AskView()
        case .tasks: TasksView()
        case .settings: SettingsView()
        }
    }
}

struct RouteView: View {
    let route: Route
    var body: some View {
        switch route {
        case .item(let id): ItemDetailView(itemID: id)
        case .document(let title, let md, let file): DocumentView(title: title, markdown: md, file: file)
        case .newTask: NewTaskView()
        }
    }
}

/// Wraps section content in a ScrollView, except in snapshots (which render the full height).
struct PanelScroll<Content: View>: View {
    @Environment(\.snapshotMode) private var snapshot
    @ViewBuilder var content: Content

    var body: some View {
        if snapshot {
            content.frame(maxWidth: .infinity, alignment: .topLeading)
        } else {
            ScrollView(.vertical) {
                content.frame(maxWidth: .infinity, alignment: .topLeading)
            }
            .scrollIndicators(.automatic)
        }
    }
}

// MARK: - Header

struct PanelHeader: View {
    @Environment(AppModel.self) private var model
    @Namespace private var ns

    var body: some View {
        HStack(spacing: 8) {
            BrandMark(size: 22)
                .help(brandHelp)
            HStack(spacing: 2) {
                ForEach([PanelSection.today, .ask, .tasks]) { s in
                    tab(s)
                }
            }
            .padding(2)
            .background(Capsule(style: .continuous).fill(Theme.fill))
            .disabled(!model.isReady)
            .opacity(model.isReady ? 1 : 0.5)
            Spacer(minLength: 0)
            if model.runActive {
                ProgressView().controlSize(.mini).help("An overnight run is in progress")
            }
            Button { model.show(.settings) } label: {
                Image(systemName: model.section == .settings && model.routes.isEmpty ? "gearshape.fill" : "gearshape")
                    .foregroundStyle(model.section == .settings ? Color.primary : Color.secondary)
            }
            .buttonStyle(IconButtonStyle(size: 28))
            .help("Settings (⌘4)")
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 10)
    }

    private var brandHelp: String {
        switch model.backendState {
        case .ready(let external): return external ? "Sentient (using an engine that was already running)" : "Sentient"
        case .starting(let s): return s
        case .failed(let t, _, _): return t
        }
    }

    private func tab(_ s: PanelSection) -> some View {
        let selected = model.section == s
        let badge = s == .tasks ? model.approvalsCount : 0
        return Button {
            withAnimation(.snappy(duration: 0.22)) { model.show(s) }
        } label: {
            HStack(spacing: 5) {
                Text(s.title)
                    .font(.system(size: 12.5, weight: selected ? .semibold : .medium))
                if badge > 0 {
                    Text("\(badge)")
                        .font(.system(size: 10, weight: .bold).monospacedDigit())
                        .foregroundStyle(.white)
                        .padding(.horizontal, 5)
                        .frame(minWidth: 16, minHeight: 16)
                        .background(Capsule().fill(Theme.warning))
                }
            }
            .foregroundStyle(selected ? Color.primary : Color.secondary)
            .padding(.horizontal, 11)
            .frame(height: 26)
            .background {
                if selected {
                    Capsule(style: .continuous)
                        .fill(Theme.card)
                        .shadow(color: .black.opacity(0.12), radius: 1.5, y: 0.5)
                        .matchedGeometryEffect(id: "tab", in: ns)
                }
            }
            .contentShape(Capsule())
        }
        .buttonStyle(.plain)
        .help("\(s.title) (⌘\((PanelSection.allCases.firstIndex(of: s) ?? 0) + 1))")
    }
}

/// The app's mark: the sun-on-horizon glyph on a sunrise tile.
struct BrandMark: View {
    var size: CGFloat = 22
    var body: some View {
        RoundedRectangle(cornerRadius: size * 0.27, style: .continuous)
            .fill(Theme.sunrise)
            .frame(width: size, height: size)
            .overlay(
                Image(nsImage: Glyph.image(size: size * 0.78))
                    .renderingMode(.template)
                    .foregroundStyle(.white)
            )
    }
}

// MARK: - Backend states

struct StartingView: View {
    let message: String
    @State private var rise = false
    @Environment(\.snapshotMode) private var snapshot

    var body: some View {
        VStack(spacing: 14) {
            Spacer()
            ZStack {
                Circle().fill(Theme.sunrise).frame(width: 56, height: 56).opacity(0.18)
                    .scaleEffect(rise ? 1.12 : 0.92)
                BrandMark(size: 40)
            }
            Text(message).font(.system(size: 15, weight: .semibold))
            Text("Waking up the engine on this Mac. Your data stays here.")
                .font(.body12).foregroundStyle(.secondary)
            ProgressView().controlSize(.small).padding(.top, 2)
            Spacer()
        }
        .frame(maxWidth: .infinity)
        .frame(minHeight: snapshot ? 420 : nil)
        .onAppear {
            guard !snapshot else { return }
            withAnimation(.easeInOut(duration: 1.6).repeatForever(autoreverses: true)) { rise = true }
        }
    }
}

struct FailedView: View {
    @Environment(AppModel.self) private var model
    let title: String
    let message: String
    let hint: String?
    @State private var copied = false

    var body: some View {
        VStack(spacing: 12) {
            Spacer()
            Image(systemName: "exclamationmark.triangle")
                .font(.system(size: 30, weight: .light))
                .foregroundStyle(Theme.warning)
            Text(title).font(.system(size: 15, weight: .semibold)).multilineTextAlignment(.center)
            Text(message)
                .font(.body12).foregroundStyle(.secondary)
                .multilineTextAlignment(.center)
                .textSelection(.enabled)
                .fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: 320)
            if let hint {
                VStack(alignment: .leading, spacing: 6) {
                    Text("In Terminal, run:").font(.caption11).foregroundStyle(.secondary)
                    HStack {
                        Text(hint).font(.system(size: 11.5, design: .monospaced)).textSelection(.enabled)
                            .lineLimit(2)
                        Spacer(minLength: 4)
                        Button(copied ? "Copied" : "Copy") {
                            NSPasteboard.general.clearContents()
                            NSPasteboard.general.setString(hint, forType: .string)
                            copied = true
                        }
                        .buttonStyle(LinkButtonStyle())
                    }
                    .padding(9)
                    .background(RoundedRectangle(cornerRadius: 8).fill(Theme.fill))
                    Text("then click Retry.").font(.caption11).foregroundStyle(.secondary)
                }
                .frame(maxWidth: 330)
            }
            HStack(spacing: 8) {
                Button("Show Log") { model.backend?.showLog() }
                    .buttonStyle(PillButtonStyle(kind: .secondary, small: false))
                Button("Retry") { model.backend?.retry() }
                    .buttonStyle(PillButtonStyle(kind: .prominent, small: false))
            }
            .padding(.top, 6)
            Spacer()
        }
        .padding(.horizontal, 24)
        .frame(maxWidth: .infinity)
        .frame(minHeight: 420)
    }
}

// MARK: - Toast

struct ToastView: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        if let t = model.toast {
            HStack(spacing: 8) {
                Image(systemName: t.symbol).foregroundStyle(Color.accentColor)
                Text(t.text).font(.body12).lineLimit(2).fixedSize(horizontal: false, vertical: true)
                if let s = t.section, s != model.section {
                    Spacer(minLength: 4)
                    Button("View") { model.show(s); model.toast = nil }.buttonStyle(LinkButtonStyle())
                }
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 9)
            .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
            .overlay(RoundedRectangle(cornerRadius: 12, style: .continuous).strokeBorder(Theme.cardStroke, lineWidth: 0.5))
            .shadow(color: .black.opacity(0.15), radius: 10, y: 4)
            .padding(.horizontal, 16)
            .padding(.bottom, model.section == .ask ? 64 : 14)
            .transition(.move(edge: .bottom).combined(with: .opacity))
            .id(t.id)
        }
    }
}

/// Back bar for pushed views.
struct DetailHeader: View {
    @Environment(AppModel.self) private var model
    let title: String
    var trailing: AnyView? = nil

    var body: some View {
        HStack(spacing: 6) {
            Button { model.pop() } label: {
                HStack(spacing: 3) {
                    Image(systemName: "chevron.left").font(.system(size: 12, weight: .semibold))
                    Text(model.section.title).font(.system(size: 12.5, weight: .medium))
                }
                .foregroundStyle(Color.accentColor)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .help("Back (Esc)")
            Spacer()
            if let trailing { trailing }
        }
        .padding(.horizontal, Theme.gutter)
        .padding(.top, 12)
        .padding(.bottom, 4)
        .overlay {
            Text(title).font(.system(size: 12.5, weight: .semibold)).lineLimit(1)
                .padding(.horizontal, 90)
                .padding(.top, 8)
                .opacity(0)   // title lives in the content; kept for accessibility
        }
    }
}
