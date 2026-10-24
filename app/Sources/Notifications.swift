import AppKit
import Foundation
import UserNotifications

/// Posts "needs your approval" and "prepared overnight" notifications. Asks for permission the first
/// time one is needed and stays quiet if it's denied. Clicking one opens the panel on its section.
@MainActor
final class Notifier: NSObject, UNUserNotificationCenterDelegate {
    var onOpen: ((PanelSection) -> Void)?
    /// The section currently on screen, if the panel is open (we don't notify about what you're looking at).
    var visibleSection: (() -> PanelSection?)?

    private let defaults = UserDefaults.standard
    private var center: UNUserNotificationCenter? {
        Bundle.main.bundleIdentifier == nil ? nil : UNUserNotificationCenter.current()
    }
    private var knownApprovals: Set<Int>?
    /// Background tasks seen working: a notification when each one finishes.
    private var activeTasks: Set<Int> = []
    var tracking: Bool { !activeTasks.isEmpty }

    func track(_ id: Int) { activeTasks.insert(id) }

    /// Notifies once when a background task (not Take Over) that was working has finished.
    func observeFinished(_ tasks: [TaskInfo]) {
        for t in tasks where !t.usesScreen {
            if t.isActive || t.status == "awaiting_approval" { activeTasks.insert(t.id); continue }
            guard t.isFinal, activeTasks.remove(t.id) != nil else { continue }
            let title: String
            switch t.status {
            case "done": title = "Jarvis finished a task"
            case "failed": title = "Jarvis couldn't finish a task"
            default: title = "Task stopped"
            }
            post(id: "done-\(t.id)", title: title, subtitle: t.title, body: t.resultText ?? "See Jarvis › Tasks.",
                 section: .tasks)
        }
    }

    func setUp() {
        center?.delegate = self
        if let saved = defaults.array(forKey: "notifiedApprovals") as? [Int] { knownApprovals = Set(saved) }
    }

    // MARK: Triggers

    /// Notifies once for each task that newly entered awaiting_approval.
    func observeApprovals(_ tasks: [TaskInfo]) {
        let waiting = tasks.filter { $0.status == "awaiting_approval" }
        let ids = Set(waiting.map(\.id))
        defer {
            // Keep only ids still waiting, so a task that pauses again later notifies again.
            let keep = (knownApprovals ?? []).intersection(ids).union(ids)
            knownApprovals = keep
            defaults.set(Array(keep), forKey: "notifiedApprovals")
        }
        guard let known = knownApprovals else { return }        // first ever look: seed silently
        for t in waiting where !known.contains(t.id) {
            guard visibleSection?() != .tasks else { continue }
            let p = t.pending
            let body: String
            switch p?.type {
            case "question": body = p?.question ?? "Jarvis has a question for you."
            case "review", "report": body = p?.reason ?? "Review it before it's submitted."
            case "paused": body = (p?.reason ?? "Jarvis paused.") + " Resume or stop it in Jarvis › Tasks."
            case "signin": body = p?.question ?? "Sign in in Jarvis's browser, then press Resume."
            case "use_screen": body = (p?.question ?? "This needs your screen for a moment — use it now?")
                + " Answer in Jarvis › Tasks."
            default: body = p?.reason ?? p?.summary ?? "Jarvis is waiting for your OK."
            }
            post(id: "approval-\(t.id)", title: p?.type == "question" ? "Jarvis has a question"
                    : p?.type == "paused" ? "Jarvis paused" : p?.type == "signin" ? "Jarvis needs you to sign in"
                    : p?.type == "use_screen" ? "Jarvis needs your screen" : "Jarvis needs your approval",
                 subtitle: t.title, body: body, section: .tasks)
        }
    }

    func clearApproval(_ id: Int) {
        center?.removeDeliveredNotifications(withIdentifiers: ["approval-\(id)"])
    }

    /// After an overnight run finishes: "Jarvis prepared N things". Runs that end during the night
    /// are announced at 7:00, not at 4 AM.
    func observeRun(_ run: RunInfo?, active: Bool) {
        guard let run, let id = run.id, run.finished != nil, run.status != "running", !active else { return }
        let key = "lastNotifiedRun"
        guard defaults.object(forKey: key) != nil else { defaults.set(id, forKey: key); return }
        guard id > defaults.integer(forKey: key) else { return }
        defaults.set(id, forKey: key)
        guard ["ok", "partial"].contains(run.status ?? "") else { return }
        let n = run.stats?["cards_open"]?.int ?? 0
        guard n > 0 else { return }
        var parts: [String] = []
        if let open = run.stats?["stages"]?["sidekick"]?["open"]?.object {
            let names: [(String, String, String)] = [
                ("meeting_prep", "meeting brief", "meeting briefs"), ("subscription", "renewal", "renewals"),
                ("travel", "trip", "trips"), ("expense", "expense report", "expense reports"),
                ("task", "commitment", "commitments"), ("digest", "digest", "digests"),
            ]
            for (k, one, many) in names { if let c = open[k]?.int, c > 0 { parts.append("\(c) \(c == 1 ? one : many)") } }
        }
        let body = parts.isEmpty ? "Your morning briefing is ready." : "Your briefing is ready: " + parts.joined(separator: ", ") + "."
        var at: Date? = nil
        let cal = Calendar.current
        let hour = cal.component(.hour, from: Date())
        if hour < 7, let seven = cal.date(bySettingHour: 7, minute: 0, second: 0, of: Date()) { at = seven }
        post(id: "run-\(id)", title: "Jarvis prepared \(Format.plural(n, "thing"))", subtitle: nil, body: body,
             section: .today, at: at)
    }

    // MARK: Posting

    private func post(id: String, title: String, subtitle: String?, body: String, section: PanelSection, at: Date? = nil) {
        guard let center else { return }
        center.getNotificationSettings { settings in
            let status = settings.authorizationStatus
            Task { @MainActor in
                switch status {
                case .notDetermined:
                    center.requestAuthorization(options: [.alert, .sound]) { granted, _ in
                        if granted { Task { @MainActor in self.deliver(id, title, subtitle, body, section, at) } }
                    }
                case .denied:
                    return
                default:
                    self.deliver(id, title, subtitle, body, section, at)
                }
            }
        }
    }

    private func deliver(_ id: String, _ title: String, _ subtitle: String?, _ body: String, _ section: PanelSection, _ at: Date?) {
        let c = UNMutableNotificationContent()
        c.title = title
        if let subtitle { c.subtitle = subtitle }
        c.body = body
        c.sound = .default
        c.userInfo = ["section": section.rawValue]
        c.threadIdentifier = section.rawValue
        var trigger: UNNotificationTrigger? = nil
        if let at, at > Date() {
            let comps = Calendar.current.dateComponents([.year, .month, .day, .hour, .minute], from: at)
            trigger = UNCalendarNotificationTrigger(dateMatching: comps, repeats: false)
        }
        center?.add(UNNotificationRequest(identifier: id, content: c, trigger: trigger))
    }

    // MARK: UNUserNotificationCenterDelegate

    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse,
                                            withCompletionHandler completionHandler: @escaping () -> Void) {
        let raw = response.notification.request.content.userInfo["section"] as? String
        Task { @MainActor in
            self.onOpen?(PanelSection(rawValue: raw ?? "") ?? .today)
            completionHandler()
        }
    }

    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification,
                                            withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void) {
        completionHandler([.banner, .list, .sound])
    }
}
