import AppKit
import SwiftUI

/// A small block-level Markdown renderer. Blocks (headings, lists, quotes, code, rules, paragraphs)
/// are parsed here; inline syntax (bold, italics, code, links) goes through AttributedString(markdown:).
enum MDBlock: Hashable {
    case heading(level: Int, text: String)
    case paragraph(String)
    case list([MDListItem])
    case quote(String)
    case code(String)
    case rule
}

struct MDListItem: Hashable {
    var text: String
    var marker: String?     // "1." for ordered lists, nil for bullets
    var indent: Int
}

enum Markdown {
    static func parse(_ source: String) -> [MDBlock] {
        var blocks: [MDBlock] = []
        var para: [String] = []
        var list: [MDListItem] = []
        var quote: [String] = []
        let lines = source.replacingOccurrences(of: "\r\n", with: "\n").components(separatedBy: "\n")

        func flushPara() {
            if !para.isEmpty { blocks.append(.paragraph(para.joined(separator: "\n"))); para = [] }
        }
        func flushList() {
            if !list.isEmpty { blocks.append(.list(list)); list = [] }
        }
        func flushQuote() {
            if !quote.isEmpty { blocks.append(.quote(quote.joined(separator: "\n"))); quote = [] }
        }
        func flushAll() { flushPara(); flushList(); flushQuote() }

        var i = 0
        while i < lines.count {
            let raw = lines[i]
            let line = raw.trimmingCharacters(in: .whitespaces)
            i += 1
            if line.hasPrefix("```") {
                flushAll()
                var code: [String] = []
                while i < lines.count, !lines[i].trimmingCharacters(in: .whitespaces).hasPrefix("```") {
                    code.append(lines[i]); i += 1
                }
                i += 1
                blocks.append(.code(code.joined(separator: "\n")))
                continue
            }
            if line.isEmpty { flushAll(); continue }
            if let m = line.firstMatch(of: /^(#{1,6})\s+(.+?)\s*#*$/) {
                flushAll()
                blocks.append(.heading(level: m.1.count, text: String(m.2)))
                continue
            }
            if line.wholeMatch(of: /(-\s*){3,}|(\*\s*){3,}|(_\s*){3,}/) != nil {
                flushAll(); blocks.append(.rule); continue
            }
            if let m = raw.firstMatch(of: /^(\s*)([-*+•]|\d{1,3}[.)])\s+(.*)$/) {
                flushPara(); flushQuote()
                let marker = String(m.2)
                let ordered = marker.first?.isNumber == true
                list.append(MDListItem(text: String(m.3), marker: ordered ? marker.replacingOccurrences(of: ")", with: ".") : nil,
                                       indent: min(m.1.count / 2, 3)))
                continue
            }
            if let m = line.firstMatch(of: /^>\s?(.*)$/) {
                flushPara(); flushList()
                quote.append(String(m.1))
                continue
            }
            if !list.isEmpty, raw.hasPrefix("  ") {   // continuation of a list item
                list[list.count - 1].text += " " + line
                continue
            }
            flushList(); flushQuote()
            para.append(line)
        }
        flushAll()
        return blocks
    }

    static let citeScheme = "sentient-cite"

    /// Inline Markdown → AttributedString, with bare URLs linked and (optionally) [n] citations
    /// turned into tappable `sentient-cite://n` links.
    static func inline(_ text: String, citations: Bool = false) -> AttributedString {
        var src = text
        if citations {
            src = src.replacing(/\[(\d{1,2})\](?!\()/) { m in "[\\[\(m.1)\\]](\(citeScheme)://\(m.1))" }
        }
        let opts = AttributedString.MarkdownParsingOptions(allowsExtendedAttributes: false,
                                                           interpretedSyntax: .inlineOnlyPreservingWhitespace,
                                                           failurePolicy: .returnPartiallyParsedIfPossible)
        var out = (try? AttributedString(markdown: src, options: opts)) ?? AttributedString(text)

        // Link bare URLs that the Markdown parser left as text.
        let plain = String(out.characters)
        if let detector = try? NSDataDetector(types: NSTextCheckingResult.CheckingType.link.rawValue) {
            let ns = plain as NSString
            for match in detector.matches(in: plain, range: NSRange(location: 0, length: ns.length)) {
                guard let url = match.url, ["http", "https"].contains(url.scheme?.lowercased() ?? ""),
                      let r = Range(match.range, in: plain),
                      let lo = AttributedString.Index(r.lowerBound, within: out),
                      let hi = AttributedString.Index(r.upperBound, within: out) else { continue }
                if out[lo..<hi].runs.contains(where: { $0.link != nil }) { continue }
                out[lo..<hi].link = url
            }
        }
        // Citations: small, raised, accent.
        if citations {
            for run in out.runs where run.link?.scheme == citeScheme {
                out[run.range].font = .system(size: 9.5, weight: .bold)
                out[run.range].baselineOffset = 4
            }
        }
        return out
    }

    /// Removes a leading "# Good evening, Maya" style heading (the panel already greets the user).
    static func droppingGreeting(_ blocks: [MDBlock]) -> [MDBlock] {
        guard case .heading(1, _)? = blocks.first else { return blocks }
        return Array(blocks.dropFirst())
    }
}

struct MarkdownView: View {
    let blocks: [MDBlock]
    var citations = false
    var baseSize: CGFloat = 13

    init(_ source: String, citations: Bool = false, baseSize: CGFloat = 13) {
        self.blocks = Markdown.parse(source)
        self.citations = citations
        self.baseSize = baseSize
    }

    init(blocks: [MDBlock], citations: Bool = false, baseSize: CGFloat = 13) {
        self.blocks = blocks
        self.citations = citations
        self.baseSize = baseSize
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 7) {
            ForEach(Array(blocks.enumerated()), id: \.offset) { i, block in
                view(for: block, first: i == 0)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    @ViewBuilder
    private func view(for block: MDBlock, first: Bool) -> some View {
        switch block {
        case .heading(let level, let text):
            Text(Markdown.inline(text, citations: citations))
                .font(.system(size: level == 1 ? baseSize + 4 : level == 2 ? baseSize : baseSize - 1,
                              weight: .semibold))
                .foregroundStyle(level >= 3 ? AnyShapeStyle(.secondary) : AnyShapeStyle(.primary))
                .padding(.top, first ? 0 : (level <= 2 ? 6 : 2))
                .fixedSize(horizontal: false, vertical: true)
        case .paragraph(let text):
            Text(Markdown.inline(text, citations: citations))
                .font(.system(size: baseSize))
                .lineSpacing(2)
                .fixedSize(horizontal: false, vertical: true)
        case .list(let items):
            VStack(alignment: .leading, spacing: 4) {
                ForEach(Array(items.enumerated()), id: \.offset) { _, item in
                    HStack(alignment: .firstTextBaseline, spacing: 7) {
                        Text(item.marker ?? "•")
                            .font(.system(size: baseSize, weight: item.marker == nil ? .bold : .regular).monospacedDigit())
                            .foregroundStyle(.tertiary)
                            .frame(minWidth: item.marker == nil ? 6 : 14, alignment: .leading)
                        Text(Markdown.inline(item.text, citations: citations))
                            .font(.system(size: baseSize))
                            .lineSpacing(1.5)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    .padding(.leading, CGFloat(item.indent) * 14)
                }
            }
        case .quote(let text):
            HStack(spacing: 8) {
                RoundedRectangle(cornerRadius: 1).fill(Theme.hairline).frame(width: 3)
                Text(Markdown.inline(text, citations: citations))
                    .font(.system(size: baseSize))
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
        case .code(let text):
            Text(text)
                .font(.system(size: baseSize - 1, design: .monospaced))
                .padding(8)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(RoundedRectangle(cornerRadius: 6).fill(Theme.fill))
        case .rule:
            Rectangle().fill(Theme.hairline).frame(height: 0.5).padding(.vertical, 4)
        }
    }
}
