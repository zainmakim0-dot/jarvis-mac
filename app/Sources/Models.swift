import Foundation

// Shapes of the Jarvis JSON API (jarvis/server/app.py). Property names follow the JSON keys
// (snake_case) on purpose: a key-conversion strategy would also rewrite dictionary keys such as
// task params. Anything the server may omit is optional.

struct Counts: Codable, Hashable, Sendable {
    var items: Int?
    var indexed: Int?
    var chunks: Int?
    var extractions: Int?
    var people: Int?
    var by_kind: [String: Int]?
    var cards_open: Int?
    var cards_new: Int?
    var approvals: Int?
    var tasks_active: Int?
}

struct RunInfo: Codable, Hashable, Sendable {
    var id: Int?
    var kind: String?
    var started: Double?
    var finished: Double?
    var status: String?
    var stats: JSON?
    var log: String?
}

struct OvernightSettings: Codable, Hashable, Sendable {
    var window_start: String?
    var window_end: String?
    var require_ac_power: Bool?
    var min_idle_minutes: Double?
    var check_every_minutes: Double?
}

struct SourceRow: Codable, Hashable, Sendable, Identifiable {
    var name: String
    var enabled: Bool?
    var status: String?
    var detail: String?
    var last_run: Double?
    var last_ok: Double?
    var items: Int?
    var id: String { name }
}

struct ModelStatus: Codable, Hashable, Sendable {
    var id: String?
    var ok: Bool?
    var detail: String?
    var cloud: Bool?
}

struct Permission: Codable, Hashable, Sendable, Identifiable {
    var key: String
    var name: String?
    var ok: Bool?
    var status: String?
    var detail: String?
    var settings_url: String?
    var id: String { key }
}

/// What Take Over is doing right now (`/api/status` → takeover).
struct TakeoverState: Codable, Hashable, Sendable {
    var active: Bool?
    var task_id: Int?
    var step: String?
    var paused: Bool?
    var waiting: Bool?
    var state: String?
    var status: String?
    var reason: String?
}

/// Background tasks (`/api/status` → background).
struct BackgroundState: Codable, Hashable, Sendable {
    var active: Int?
    var working: Int?
    var waiting: Int?
    var queued: Int?
    var web: Int?
    var app: Int?
    var task_ids: [Int]?
}

/// Fill with Jarvis: what the form watcher sees in the front browser (`/api/status` → fill; counts and kinds only).
struct FillFields: Codable, Hashable, Sendable {
    var count: Int?
    var kinds: [String: Int]?
}

struct FillState: Codable, Hashable, Sendable {
    var enabled: Bool?
    var button: Bool?
    var form_detected: Bool?
    var app: String?
    var fields: FillFields?
    var card: Bool?
    var cvc: Bool?
    var dismissed: Bool?
}

/// The saved payment card as the engine reports it: never the full number (`/api/fill/card`).
struct SavedCard: Codable, Hashable, Sendable {
    var brand: String?
    var last4: String?
    var expiry: String?
    var name: String?
    var zip: String?
    var label: String?
}

struct CardResponse: Codable, Sendable {
    var card: SavedCard?
}

struct Status: Codable, Hashable, Sendable {
    var now: Double?
    var home: String?
    var counts: Counts?
    var allow_cloud: Bool?
    var last_run: RunInfo?
    var run_active: Bool?
    var overnight: OvernightSettings?
    var paused: Bool?
    var name: String?
    var takeover: TakeoverState?
    var background: BackgroundState?
    var fill: FillState?
    // full=true only
    var sources: [SourceRow]?
    var models: [String: ModelStatus]?
    var permissions: [Permission]?
    var permissions_error: String?
    var launchd: JSON?
}

struct Briefing: Codable, Hashable, Sendable {
    var id: Int?
    var day: String?
    var body_md: String?
    var created_at: Double?
}

struct Artifact: Codable, Hashable, Sendable {
    var label: String?
    var path: String?
    var url: String?
    var modified: Double?
}

struct Prepared: Codable, Hashable, Sendable {
    var cards: [Card]?
    var tasks: [TaskInfo]?
    var artifacts: [Artifact]?
}

struct BriefingResponse: Codable, Hashable, Sendable {
    var briefing: Briefing?
    var last_run: RunInfo?
    var prepared: Prepared?
    var now: Double?
}

struct CardAction: Codable, Hashable, Sendable {
    var label: String?
    var type: String?
    var task: JSON?
    var url: String?
    var href: String?
    var question: String?
    var task_id: Int?
}

struct Card: Codable, Hashable, Sendable, Identifiable {
    var id: Int
    var kind: String
    var title: String
    var summary: String?
    var body_md: String?
    var actions: [CardAction]?
    var sources: [Int]?
    var due_ts: Double?
    var priority: Int?
    var status: String?
    var created_at: Double?
    var updated_at: Double?
}

struct CardsResponse: Codable, Sendable {
    var cards: [Card]
    var now: Double?
}

struct CardActionResult: Codable, Sendable {
    var type: String?
    var task_id: Int?
    var card: Card?
    var url: String?
    var body_md: String?
    var title: String?
    var question: String?
    var result: AskResult?
}

struct Pending: Codable, Hashable, Sendable {
    var type: String?
    var action: JSON?
    var element: JSON?
    var reason: String?
    var summary: String?
    var question: String?
    var screenshot: String?
    var screenshot_url: String?
    var url: String?
    var title: String?
    var report_path: String?
    var report_url: String?
    var app: String?
    var host: String?
}

struct Step: Codable, Hashable, Sendable, Identifiable {
    var id: Int
    var n: Int?
    var thought: String?
    var action: JSON?
    var observation: String?
    var screenshot: String?
    var screenshot_url: String?
    var ts: Double?
}

struct TaskInfo: Codable, Hashable, Sendable, Identifiable {
    var id: Int
    var kind: String
    var title: String?
    var params: [String: JSON]?
    var status: String
    var card_id: Int?
    var pending: Pending?
    var result: JSON?
    var artifacts: [Artifact]?
    var created_at: Double?
    var updated_at: Double?
    var step_count: Int?
    var steps: [Step]?
    var approve_result: String?

    var isFinal: Bool { ["done", "failed", "cancelled", "rejected"].contains(status) }
    var isActive: Bool { ["queued", "running", "approved"].contains(status) }
    /// "Give Jarvis a task": web | app | screen (decided by the engine's router).
    var mode: String? { params?["mode"]?.string }
    /// Runs in Jarvis's own browser (so it has a window you can watch).
    var usesBrowser: Bool {
        kind == "task" ? mode == "web" : ["fill_form", "book_travel", "cancel_subscription", "custom", "expense_report"].contains(kind)
    }
    var usesScreen: Bool { kind == "takeover" || (kind == "task" && mode == "screen") }
    var resultText: String? {
        guard let r = result, !r.isNull else { return nil }
        if let s = r.string { return s }
        if let s = r["summary"]?.string ?? r["message"]?.string { return s }
        return r.display
    }
}

struct TasksResponse: Codable, Sendable {
    var tasks: [TaskInfo]
    var now: Double?
}

struct Workflow: Codable, Hashable, Sendable, Identifiable {
    var kind: String
    var title: String
    var description: String?
    var params: [String]
    var id: String { kind }
}

struct WorkflowsResponse: Codable, Sendable {
    var workflows: [Workflow]
}

struct ProfileFact: Codable, Hashable, Sendable, Identifiable {
    var key: String
    var value: String
    var source: String?
    var updated: Double?
    var id: String { key }
}

struct ProfileResponse: Codable, Sendable {
    var facts: [ProfileFact]
}

struct OmniRouteStatus: Codable, Hashable, Sendable {
    var has_key: Bool?
    var dashboard: String?
    var enabled: Bool?
    var model: String?
    var running: Bool?
    var detail: String?
    var url: String?
}

struct GmailStatus: Codable, Hashable, Sendable {
    var connected: Bool?
    var address: String?
    var status: String?
    var detail: String?
    var items: Int?
    var app_password_url: String?
}

struct GoogleCalendarSettings: Codable, Hashable, Sendable {
    var ics_urls: [String]?
}

struct DoubleTapSettings: Codable, Hashable, Sendable {
    var enabled: Bool?
    var key: String?
    var interval_ms: Double?
    var model_role: String?
    var confirm: Bool?
}

struct FillSettings: Codable, Hashable, Sendable {
    var enabled: Bool?
    var button: Bool?
}

struct ServerSettings: Codable, Hashable, Sendable {
    var host: String?
    var port: Int?
}

struct Settings: Codable, Hashable, Sendable {
    var sources: [String: Bool]?
    var overnight: OvernightSettings?
    var models: [String: String]?
    var allow_cloud: Bool?
    var server: ServerSettings?
    var doubletap: DoubleTapSettings?
    var google_calendar: GoogleCalendarSettings?
    var fill: FillSettings?
}

struct SettingsResponse: Codable, Sendable {
    var settings: Settings
    var cloud_keys: [String: Bool]?
}

struct RunLine: Codable, Hashable, Sendable {
    var ts: Double?
    var msg: String
}

struct RunCurrent: Codable, Hashable, Sendable {
    var running: Bool
    var lines: [RunLine]?
    var started: Double?
    var finished: Double?
    var error: String?
    var stop_requested: Bool?
    var external: RunInfo?
}

struct PauseState: Codable, Sendable {
    var paused: Bool
}

struct ActivityEntry: Codable, Hashable, Sendable, Identifiable {
    var id: Int
    var ts: Double?
    var kind: String?
    var message: String?
    var data: JSON?
}

struct ActivityResponse: Codable, Sendable {
    var activity: [ActivityEntry]
}

struct VoiceResponse: Codable, Hashable, Sendable {
    var profile: JSON?
    var notes: String?
}

struct DoubleTapStatus: Codable, Hashable, Sendable {
    var enabled: Bool?
    var key: String?
    var interval_ms: Double?
    var confirm: Bool?
    var model_role: String?
    var accessibility: Bool?
    var accessibility_detail: String?
    var accessibility_url: String?
    var listener_running: Bool?
    var heartbeat_age: Double?
    var available: Bool?
    var unavailable_reason: String?
}

struct Citation: Codable, Hashable, Sendable {
    var n: Int
    var item_id: Int?
    var title: String?
    var source: String?
    var kind: String?
    var ts: Double?
}

struct AskResult: Codable, Hashable, Sendable {
    var question: String?
    var answer: String
    var citations: [Citation]?
}

struct Extraction: Codable, Hashable, Sendable, Identifiable {
    var id: Int
    var kind: String?
    var data: JSON?
    var ts: Double?
    var confidence: Double?
    var method: String?
}

struct Item: Codable, Hashable, Sendable, Identifiable {
    var id: Int
    var source: String?
    var kind: String?
    var title: String?
    var body: String?
    var author: String?
    var participants: JSON?
    var ts: Double?
    var url: String?
    var meta: JSON?
    var extractions: [Extraction]?
    var artifact_url: String?
}

struct KBHit: Codable, Hashable, Sendable {
    var item_id: Int?
    var title: String?
    var kind: String?
    var ts: Double?
    var why: String?
}

struct DraftResult: Codable, Hashable, Sendable {
    var text: String
    var recipient: String?
    var kind: String?
    var examples_used: Int?
    var kb_hits: [KBHit]?
    var model: String?
    var ms: Double?
}

struct ErrorBody: Codable, Sendable {
    var error: String
}
