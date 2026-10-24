import AppKit
import SwiftUI

// MARK: - Tokens

enum Theme {
    static let panelWidth: CGFloat = 400
    static let panelHeight: CGFloat = 600
    static let gutter: CGFloat = 16
    static let radius: CGFloat = 12

    static func dynamic(light: NSColor, dark: NSColor) -> Color {
        Color(nsColor: NSColor(name: nil) { appearance in
            appearance.bestMatch(from: [.aqua, .darkAqua]) == .darkAqua ? dark : light
        })
    }

    static let card = dynamic(light: NSColor.white.withAlphaComponent(0.78), dark: NSColor.white.withAlphaComponent(0.065))
    static let cardStroke = dynamic(light: NSColor.black.withAlphaComponent(0.075), dark: NSColor.white.withAlphaComponent(0.09))
    static let fill = dynamic(light: NSColor.black.withAlphaComponent(0.05), dark: NSColor.white.withAlphaComponent(0.09))
    static let fillHover = dynamic(light: NSColor.black.withAlphaComponent(0.085), dark: NSColor.white.withAlphaComponent(0.14))
    static let hairline = dynamic(light: NSColor.black.withAlphaComponent(0.08), dark: NSColor.white.withAlphaComponent(0.08))
    static let shadow = dynamic(light: NSColor.black.withAlphaComponent(0.05), dark: NSColor.black.withAlphaComponent(0.25))
    /// The panel background used when there is no popover material behind us (snapshots).
    static let snapshotBackground = dynamic(light: NSColor(white: 0.955, alpha: 1), dark: NSColor(white: 0.135, alpha: 1))
    /// Sunrise accent for the brand mark only.
    static let sunrise = LinearGradient(colors: [Color(red: 1.0, green: 0.62, blue: 0.24), Color(red: 0.96, green: 0.36, blue: 0.42)],
                                        startPoint: .topLeading, endPoint: .bottomTrailing)
    static let warning = Color(nsColor: .systemOrange)
    /// Take Over's violet (the same as the on-screen border, pill and virtual cursor).
    static let controlNS = NSColor(calibratedRed: 0.55, green: 0.36, blue: 0.96, alpha: 1)
    static let control = Color(nsColor: controlNS)
    static let positive = Color(nsColor: .systemGreen)
    static let negative = Color(nsColor: .systemRed)
}

extension Font {
    static let panelTitle = Font.system(size: 20, weight: .semibold)
    static let cardTitle = Font.system(size: 13, weight: .semibold)
    static let body13 = Font.system(size: 13)
    static let body12 = Font.system(size: 12)
    static let caption11 = Font.system(size: 11)
    static let sectionLabel = Font.system(size: 12, weight: .semibold)
}

// MARK: - Kinds → symbol + tint

struct KindStyle {
    let symbol: String
    let color: Color

    static func card(_ kind: String) -> KindStyle {
        switch kind {
        case "subscription": return .init(symbol: "arrow.triangle.2.circlepath", color: Color(nsColor: .systemPink))
        case "meeting_prep": return .init(symbol: "person.2.fill", color: Color(nsColor: .systemBlue))
        case "travel": return .init(symbol: "airplane", color: Color(nsColor: .systemTeal))
        case "expense": return .init(symbol: "creditcard.fill", color: Color(nsColor: .systemGreen))
        case "task": return .init(symbol: "checklist", color: Color(nsColor: .systemOrange))
        case "digest": return .init(symbol: "tray.full.fill", color: Color(nsColor: .systemIndigo))
        case "reply": return .init(symbol: "bubble.left.and.text.bubble.right.fill", color: Color(nsColor: .systemGreen))
        default: return .init(symbol: "sparkles", color: Color(nsColor: .systemPurple))
        }
    }

    static func task(_ kind: String) -> KindStyle {
        switch kind {
        case "fill_form": return .init(symbol: "list.bullet.rectangle.fill", color: Color(nsColor: .systemBlue))
        case "book_travel": return .init(symbol: "bed.double.fill", color: Color(nsColor: .systemTeal))
        case "cancel_subscription": return .init(symbol: "scissors", color: Color(nsColor: .systemPink))
        case "expense_report": return .init(symbol: "creditcard.fill", color: Color(nsColor: .systemGreen))
        case "desktop": return .init(symbol: "macwindow", color: Color(nsColor: .systemIndigo))
        case "takeover": return .init(symbol: "cursorarrow.rays", color: Theme.control)
        case "task": return .init(symbol: "sparkles", color: Color(nsColor: .systemPurple))
        default: return .init(symbol: "globe", color: Color(nsColor: .systemPurple))
        }
    }

    static func item(_ kind: String?) -> KindStyle {
        switch kind {
        case "email": return .init(symbol: "envelope.fill", color: Color(nsColor: .systemBlue))
        case "message": return .init(symbol: "message.fill", color: Color(nsColor: .systemGreen))
        case "note": return .init(symbol: "note.text", color: Color(nsColor: .systemYellow))
        case "event": return .init(symbol: "calendar", color: Color(nsColor: .systemRed))
        case "file": return .init(symbol: "doc.fill", color: Color(nsColor: .systemGray))
        case "screenshot": return .init(symbol: "camera.viewfinder", color: Color(nsColor: .systemPurple))
        default: return .init(symbol: "doc.text", color: Color(nsColor: .systemGray))
        }
    }

    static func source(_ name: String) -> KindStyle {
        switch name {
        case "mail": return .init(symbol: "envelope.fill", color: Color(nsColor: .systemBlue))
        case "messages": return .init(symbol: "message.fill", color: Color(nsColor: .systemGreen))
        case "notes": return .init(symbol: "note.text", color: Color(nsColor: .systemYellow))
        case "calendar": return .init(symbol: "calendar", color: Color(nsColor: .systemRed))
        case "gmail": return .init(symbol: "envelope.badge.fill", color: Color(nsColor: .systemRed))
        case "google_calendar": return .init(symbol: "calendar.badge.clock", color: Color(nsColor: .systemBlue))
        case "files": return .init(symbol: "folder.fill", color: Color(nsColor: .systemCyan))
        case "screenshots": return .init(symbol: "camera.viewfinder", color: Color(nsColor: .systemPurple))
        case "demo": return .init(symbol: "theatermasks.fill", color: Color(nsColor: .systemOrange))
        default: return .init(symbol: "tray.fill", color: Color(nsColor: .systemGray))
        }
    }
}

/// Small tinted rounded-square icon used for cards, tasks and sources.
struct KindIcon: View {
    let style: KindStyle
    var size: CGFloat = 26

    var body: some View {
        RoundedRectangle(cornerRadius: size * 0.28, style: .continuous)
            .fill(style.color.opacity(0.16))
            .frame(width: size, height: size)
            .overlay(
                Image(systemName: style.symbol)
                    .font(.system(size: size * 0.48, weight: .semibold))
                    .foregroundStyle(style.color)
            )
    }
}

// MARK: - Surfaces

struct CardSurface: ViewModifier {
    var padding: CGFloat = 12
    var highlighted = false

    func body(content: Content) -> some View {
        content
            .padding(padding)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(
                RoundedRectangle(cornerRadius: Theme.radius, style: .continuous)
                    .fill(Theme.card)
                    .shadow(color: Theme.shadow, radius: 1.5, y: 0.5)
            )
            .overlay(
                RoundedRectangle(cornerRadius: Theme.radius, style: .continuous)
                    .strokeBorder(highlighted ? Color.accentColor.opacity(0.55) : Theme.cardStroke, lineWidth: highlighted ? 1 : 0.5)
            )
    }
}

extension View {
    func card(padding: CGFloat = 12, highlighted: Bool = false) -> some View {
        modifier(CardSurface(padding: padding, highlighted: highlighted))
    }
}

/// A group of rows inside one card, separated by hairlines (System Settings style).
struct RowGroup<Content: View>: View {
    @ViewBuilder var content: Content

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            content
        }
        .card(padding: 0)
    }
}

struct RowDivider: View {
    var inset: CGFloat = 12
    var body: some View {
        Rectangle().fill(Theme.hairline).frame(height: 0.5).padding(.leading, inset)
    }
}

struct SectionLabel: View {
    let title: String
    var count: Int? = nil
    var trailing: AnyView? = nil

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 6) {
            Text(title).font(.sectionLabel).foregroundStyle(.secondary)
            if let count, count > 0 {
                Text("\(count)").font(.system(size: 11, weight: .semibold).monospacedDigit())
                    .foregroundStyle(.tertiary)
            }
            Spacer(minLength: 0)
            if let trailing { trailing }
        }
        .padding(.horizontal, 4)
    }
}

// MARK: - Buttons

enum PillKind { case prominent, secondary, plain, destructive }

struct PillButtonStyle: ButtonStyle {
    var kind: PillKind = .secondary
    var small = true

    func makeBody(configuration: Configuration) -> some View {
        PillBody(configuration: configuration, kind: kind, small: small)
    }

    private struct PillBody: View {
        let configuration: Configuration
        let kind: PillKind
        let small: Bool
        @State private var hovering = false
        @Environment(\.isEnabled) private var enabled

        var body: some View {
            configuration.label
                .font(.system(size: small ? 12 : 13, weight: .medium))
                .lineLimit(1)
                .padding(.horizontal, small ? 10 : 14)
                .frame(height: small ? 24 : 28)
                .foregroundStyle(foreground)
                .background(Capsule(style: .continuous).fill(background))
                .contentShape(Capsule())
                .opacity(enabled ? 1 : 0.45)
                .scaleEffect(configuration.isPressed ? 0.97 : 1)
                .animation(.easeOut(duration: 0.12), value: configuration.isPressed)
                .onHover { hovering = $0 }
        }

        private var foreground: Color {
            switch kind {
            case .prominent: return .white
            case .destructive: return Theme.negative
            case .secondary, .plain: return .primary
            }
        }

        private var background: Color {
            switch kind {
            case .prominent:
                return Color.accentColor.opacity(configuration.isPressed ? 0.8 : hovering ? 0.92 : 1)
            case .secondary:
                return hovering || configuration.isPressed ? Theme.fillHover : Theme.fill
            case .destructive:
                return Theme.negative.opacity(hovering ? 0.16 : 0.1)
            case .plain:
                return hovering ? Theme.fill : .clear
            }
        }
    }
}

/// Round icon-only button with a hover circle.
struct IconButtonStyle: ButtonStyle {
    var size: CGFloat = 24

    func makeBody(configuration: Configuration) -> some View {
        IconBody(configuration: configuration, size: size)
    }

    private struct IconBody: View {
        let configuration: Configuration
        let size: CGFloat
        @State private var hovering = false

        var body: some View {
            configuration.label
                .font(.system(size: size * 0.5, weight: .medium))
                .foregroundStyle(.secondary)
                .frame(width: size, height: size)
                .background(Circle().fill(hovering || configuration.isPressed ? Theme.fillHover : .clear))
                .contentShape(Circle())
                .onHover { hovering = $0 }
        }
    }
}

/// Plain text link-style button (accent colored).
struct LinkButtonStyle: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.system(size: 12, weight: .medium))
            .foregroundStyle(Color.accentColor)
            .opacity(configuration.isPressed ? 0.6 : 1)
            .contentShape(Rectangle())
    }
}

// MARK: - Feedback

struct Banner: View {
    enum Tone { case error, warning, info, success }
    let tone: Tone
    let text: String
    var actionTitle: String? = nil
    var action: (() -> Void)? = nil
    var onClose: (() -> Void)? = nil

    var body: some View {
        HStack(alignment: .top, spacing: 8) {
            Image(systemName: symbol)
                .font(.system(size: 12, weight: .semibold))
                .foregroundStyle(color)
                .padding(.top, 1)
            Text(text)
                .font(.body12)
                .foregroundStyle(.primary)
                .fixedSize(horizontal: false, vertical: true)
                .textSelection(.enabled)
            Spacer(minLength: 4)
            if let actionTitle, let action {
                Button(actionTitle, action: action).buttonStyle(LinkButtonStyle())
            }
            if let onClose {
                Button(action: onClose) { Image(systemName: "xmark") }
                    .buttonStyle(IconButtonStyle(size: 18))
            }
        }
        .padding(10)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: 10, style: .continuous).fill(color.opacity(0.11)))
        .overlay(RoundedRectangle(cornerRadius: 10, style: .continuous).strokeBorder(color.opacity(0.22), lineWidth: 0.5))
    }

    private var symbol: String {
        switch tone {
        case .error: return "exclamationmark.triangle.fill"
        case .warning: return "exclamationmark.circle.fill"
        case .info: return "info.circle.fill"
        case .success: return "checkmark.circle.fill"
        }
    }

    private var color: Color {
        switch tone {
        case .error: return Theme.negative
        case .warning: return Theme.warning
        case .info: return Color.accentColor
        case .success: return Theme.positive
        }
    }
}

struct EmptyState: View {
    let symbol: String
    let title: String
    let message: String
    var buttonTitle: String? = nil
    var buttonSymbol: String? = nil
    var busy = false
    var action: (() -> Void)? = nil

    var body: some View {
        VStack(spacing: 10) {
            Image(systemName: symbol)
                .font(.system(size: 30, weight: .light))
                .foregroundStyle(.tertiary)
                .padding(.bottom, 2)
            Text(title).font(.system(size: 15, weight: .semibold))
            Text(message)
                .font(.body12)
                .foregroundStyle(.secondary)
                .multilineTextAlignment(.center)
                .fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: 300)
            if let buttonTitle, let action {
                Button(action: action) {
                    HStack(spacing: 6) {
                        if busy { ProgressView().controlSize(.mini) }
                        else if let buttonSymbol { Image(systemName: buttonSymbol) }
                        Text(buttonTitle)
                    }
                }
                .buttonStyle(PillButtonStyle(kind: .prominent, small: false))
                .disabled(busy)
                .padding(.top, 6)
            }
        }
        .frame(maxWidth: .infinity)
        .padding(.vertical, 28)
        .padding(.horizontal, 20)
    }
}

/// Placeholder bars that breathe while content loads.
struct Skeleton: View {
    var lines: [CGFloat] = [0.55, 0.95, 0.8]
    @State private var dim = false
    @Environment(\.snapshotMode) private var snapshot

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            ForEach(Array(lines.enumerated()), id: \.offset) { i, w in
                GeometryReader { g in
                    RoundedRectangle(cornerRadius: 4, style: .continuous)
                        .fill(Theme.fillHover)
                        .frame(width: g.size.width * w)
                }
                .frame(height: i == 0 ? 12 : 9)
            }
        }
        .opacity(dim ? 0.45 : 1)
        .onAppear {
            guard !snapshot else { return }
            withAnimation(.easeInOut(duration: 0.9).repeatForever(autoreverses: true)) { dim = true }
        }
    }
}

struct SkeletonCards: View {
    var count = 3
    var body: some View {
        VStack(spacing: 10) {
            ForEach(0..<count, id: \.self) { _ in
                HStack(alignment: .top, spacing: 10) {
                    RoundedRectangle(cornerRadius: 7, style: .continuous).fill(Theme.fillHover).frame(width: 26, height: 26)
                    Skeleton()
                }
                .card()
            }
        }
    }
}

struct StatusDot: View {
    let ok: Bool?
    var body: some View {
        Circle()
            .fill(ok == true ? Theme.positive : ok == false ? Theme.warning : Color.secondary.opacity(0.5))
            .frame(width: 7, height: 7)
    }
}

/// A small capsule label ("Tomorrow", "inferred").
struct Chip: View {
    let text: String
    var symbol: String? = nil
    var color: Color? = nil

    var body: some View {
        HStack(spacing: 3) {
            if let symbol { Image(systemName: symbol).font(.system(size: 9, weight: .semibold)) }
            Text(text).font(.system(size: 11, weight: .medium))
        }
        .lineLimit(1)
        .foregroundStyle(color ?? .secondary)
        .padding(.horizontal, 7)
        .frame(height: 18)
        .background(Capsule(style: .continuous).fill((color ?? .primary).opacity(color == nil ? 0.06 : 0.12)))
    }
}

// MARK: - Text fields

/// A rounded text field that looks at home in the panel (and renders in snapshots).
struct PanelTextField: View {
    let placeholder: String
    @Binding var text: String
    var axis: Axis = .horizontal
    var monospaced = false
    var onSubmit: (() -> Void)? = nil

    var body: some View {
        TextField(placeholder, text: $text, axis: axis)
            .textFieldStyle(.plain)
            .font(monospaced ? .system(size: 12, design: .monospaced) : .body13)
            .lineLimit(axis == .vertical ? 1...6 : 1...1)
            .padding(.horizontal, 9)
            .padding(.vertical, 6)
            .background(RoundedRectangle(cornerRadius: 8, style: .continuous).fill(Theme.fill))
            .overlay(RoundedRectangle(cornerRadius: 8, style: .continuous).strokeBorder(Theme.hairline, lineWidth: 0.5))
            .onSubmit { onSubmit?() }
    }
}

// MARK: - Environment

private struct SnapshotModeKey: EnvironmentKey { static let defaultValue = false }

extension EnvironmentValues {
    /// True while rendering --snapshot PNGs: no animations, hover or polling side effects.
    var snapshotMode: Bool {
        get { self[SnapshotModeKey.self] }
        set { self[SnapshotModeKey.self] = newValue }
    }
}

// MARK: - Hover

struct HoverReveal: ViewModifier {
    @Binding var hovering: Bool
    func body(content: Content) -> some View {
        content.onHover { h in withAnimation(.easeOut(duration: 0.12)) { hovering = h } }
    }
}
