import Foundation

/// Friendly words for dates, counts and keys.
enum Format {
    static let calendar = Calendar.current

    static func date(_ ts: Double) -> Date { Date(timeIntervalSince1970: ts) }

    private static func f(_ fmt: String) -> DateFormatter {
        let d = DateFormatter()
        d.locale = Locale.current
        d.setLocalizedDateFormatFromTemplate(fmt)
        return d
    }

    private static let timeF = f("jmm")
    private static let hourF = f("j")
    private static let weekdayF = f("EEEE")
    private static let shortDayF = f("MMMd")
    private static let longDayF = f("EEEEMMMMd")
    private static let fullF = f("MMMdjmm")

    /// 10 AM / 11:30 AM
    static func time(_ ts: Double) -> String {
        let d = date(ts)
        let m = calendar.component(.minute, from: d)
        return (m == 0 ? hourF : timeF).string(from: d)
    }

    static func longDay(_ ts: Double) -> String { longDayF.string(from: date(ts)) }
    static func shortDay(_ ts: Double) -> String { shortDayF.string(from: date(ts)) }

    /// "Today", "Tomorrow", "Friday", "Oct 30" (+ time when asked), or "Overdue".
    static func due(_ ts: Double, now: Double, withTime: Bool = false) -> String {
        let d = date(ts), n = date(now)
        let days = calendar.dateComponents([.day], from: calendar.startOfDay(for: n), to: calendar.startOfDay(for: d)).day ?? 0
        let t = withTime ? " " + time(ts) : ""
        switch days {
        case ..<(-1): return "Overdue"
        case -1: return "Yesterday"
        case 0: return (withTime && ts < now) ? "Now" : "Today" + t
        case 1: return "Tomorrow" + t
        case 2...6: return weekdayF.string(from: d) + t
        default: return shortDayF.string(from: d)
        }
    }

    /// "just now", "5 min ago", "today 7:16 PM", "yesterday 4:31 AM", "Oct 12".
    static func ago(_ ts: Double, now: Double) -> String {
        let s = now - ts
        if s < 60 { return "just now" }
        if s < 3600 { return "\(Int(s / 60)) min ago" }
        let d = date(ts), n = date(now)
        if calendar.isDate(d, inSameDayAs: n) { return "today " + time(ts) }
        if let y = calendar.date(byAdding: .day, value: -1, to: n), calendar.isDate(d, inSameDayAs: y) {
            return "yesterday " + time(ts)
        }
        return shortDayF.string(from: d)
    }

    static func stamp(_ ts: Double) -> String { fullF.string(from: date(ts)) }

    static func plural(_ n: Int, _ one: String, _ many: String? = nil) -> String {
        "\(n) \(n == 1 ? one : (many ?? one + "s"))"
    }

    /// "first_name" → "First name"
    static func humanize(_ key: String) -> String {
        let s = key.replacingOccurrences(of: "_", with: " ").replacingOccurrences(of: "-", with: " ")
        return s.prefix(1).uppercased() + s.dropFirst()
    }

    static func greeting(now: Double) -> String {
        let h = calendar.component(.hour, from: date(now))
        switch h {
        case 5..<12: return "Good morning"
        case 12..<17: return "Good afternoon"
        default: return "Good evening"
        }
    }

    /// Card titles without the bits the UI already shows ("Prep: " prefix, "(tomorrow 10 AM)").
    static func cleanTitle(_ card: Card) -> String {
        var t = card.title
        if card.kind == "meeting_prep" {
            if t.hasPrefix("Prep: ") { t = String(t.dropFirst(6)) }
            t = t.replacing(/\s*\((today|tomorrow|mon|tue|wed|thu|fri|sat|sun)[^)]*\)\s*$/.ignoresCase(), with: "")
        }
        return t
    }

    static func sourceName(_ s: String) -> String {
        switch s {
        case "demo": return "Demo persona"
        case "calendar": return "Apple Calendar"
        case "mail": return "Apple Mail"
        case "gmail": return "Gmail"
        case "google_calendar": return "Google Calendar"
        default: return humanize(s)
        }
    }

    static func itemKind(_ k: String?) -> String {
        switch k {
        case "email": return "Email"
        case "message": return "Messages"
        case "note": return "Note"
        case "event": return "Calendar"
        case "file": return "File"
        case "screenshot": return "Screenshot"
        default: return humanize(k ?? "Item")
        }
    }

    static func host(_ url: String?) -> String? {
        guard let url, let u = URL(string: url) else { return nil }
        if let h = u.host { return u.port.map { "\(h):\($0)" } ?? h }
        return nil
    }

    static let keyNames: [(String, String)] = [
        ("command", "Command ⌘ (either)"), ("option", "Option ⌥ (either)"),
        ("right_option", "Right Option ⌥"), ("left_option", "Left Option ⌥"), ("right_command", "Right Command ⌘"),
        ("left_command", "Left Command ⌘"),
        ("right_control", "Right Control ⌃"), ("right_shift", "Right Shift ⇧"), ("fn", "Fn / Globe"),
    ]

    static func keyName(_ k: String?) -> String {
        keyNames.first { $0.0 == k }?.1 ?? humanize(k ?? "right_option")
    }

    static let paramLabels: [String: (String, String)] = [
        "url": ("Web address", "https://…"),
        "instructions": ("Anything Jarvis should know", "e.g. use my work email"),
        "destination": ("Destination", "City or neighbourhood"),
        "check_in": ("Check in", "YYYY-MM-DD"),
        "check_out": ("Check out", "YYYY-MM-DD"),
        "notes": ("Notes", "Preferences, budget…"),
        "service": ("Service", "e.g. Netflix"),
        "manage_url": ("Account page", "https://…"),
        "report_path": ("Report file", "/path/to/report.html"),
        "submit_url": ("Submit at", "https://… expense site"),
        "goal": ("What should Jarvis do?", "Describe the goal in a sentence or two"),
        "app": ("App", "e.g. Numbers"),
    ]

    static func paramLabel(_ p: String) -> (String, String) {
        paramLabels[p] ?? (humanize(p), "")
    }

    static let roleInfo: [(String, String)] = [
        ("fast", "Extraction and quick summaries"),
        ("smart", "Briefings, meeting prep, answers, drafts"),
        ("agent", "Computer use"),
        ("embed", "Search index"),
    ]
}
