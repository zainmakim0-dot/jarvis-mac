import Foundation

/// `Jarvis --selftest [--full]`: decodes every endpoint the app uses from the live backend.
/// --full also asks the local model a question and drafts a reply (slow: ~20–60 s each).
@MainActor
enum SelfTest {
    private static var passed = 0
    private static var failed = 0

    static func run(full: Bool) async -> Bool {
        let api = API(port: Paths.port)
        print("Jarvis self-test")
        print("  home: \(Paths.home.path)")
        print("  repo: \(Paths.repo.path)  (engine \(FileManager.default.isExecutableFile(atPath: Paths.executable.path) ? "found" : "MISSING"))")
        print("  api:  http://127.0.0.1:\(api.port)")

        // Bundled samples decode too (they back --snapshot when the API is down).
        await sampleChecks()
        linkPolicyChecks()
        keychainCheck()

        guard await Backend.probe(api) else {
            print("FAIL  the API isn't answering on 127.0.0.1:\(api.port). Start Jarvis (or `jarvis backend`) first.")
            return false
        }

        let quick: Status? = await check("GET /api/status?full=false", Status.self, api) { s in
            "counts ok, \(s.counts?.items ?? 0) items, \(s.counts?.approvals ?? 0) approvals, "
                + "take over \(s.takeover.map { ($0.active ?? false) ? "active" : "idle" } ?? "MISSING")"
        }
        await check("GET /api/status", Status.self, api) { s in
            "\(s.sources?.count ?? 0) sources, \(s.models?.count ?? 0) models, \(s.permissions?.count ?? 0) permissions"
        }
        await check("GET /api/briefing", BriefingResponse.self, api) { b in
            "briefing \(b.briefing?.body_md?.count ?? 0) chars, prepared \(b.prepared?.cards?.count ?? 0) cards"
        }
        let cards: CardsResponse? = await check("GET /api/cards", CardsResponse.self, api) { "\($0.cards.count) open cards" }
        await check("GET /api/cards?status=all", CardsResponse.self, api) { "\($0.cards.count) cards" }
        await check("GET /api/cards?status=new", CardsResponse.self, api) { "\($0.cards.count) new" }
        if let c = cards?.cards.first {
            await check("GET /api/cards/\(c.id)", Card.self, api) { "\($0.kind): \($0.actions?.count ?? 0) actions" }
            if let src = c.sources?.first {
                await check("GET /api/items/\(src)", Item.self, api) { "\($0.kind ?? "?"): \($0.title ?? "")" }
            }
        }
        let tasks: TasksResponse? = await check("GET /api/tasks?limit=60", TasksResponse.self, api) { r in
            "\(r.tasks.count) tasks (\(r.tasks.filter { $0.status == "awaiting_approval" }.count) awaiting approval)"
        }
        await check("GET /api/tasks?status=awaiting_approval", TasksResponse.self, api) { "\($0.tasks.count) waiting" }
        for t in (tasks?.tasks ?? []).prefix(10) {
            await check("GET /api/tasks/\(t.id)", TaskInfo.self, api) { d in
                "\(d.status), \(d.steps?.count ?? 0) steps, pending \(d.pending?.type ?? "none")"
            }
        }
        await check("GET /api/workflows", WorkflowsResponse.self, api) { "\($0.workflows.map(\.kind).joined(separator: ", "))" }
        await check("GET /api/profile", ProfileResponse.self, api) { "\($0.facts.count) facts" }
        await check("GET /api/settings", SettingsResponse.self, api) { r in
            "port \(r.settings.server?.port ?? 0), cloud \(r.settings.allow_cloud ?? false)"
        }
        await check("GET /api/runs/current", RunCurrent.self, api) { "running \($0.running)" }
        await check("GET /api/overnight/pause", PauseState.self, api) { "paused \($0.paused)" }
        await check("GET /api/activity", ActivityResponse.self, api) { "\($0.activity.count) entries" }
        await check("GET /api/voice", VoiceResponse.self, api, timeout: 60) { v in
            "built \(v.profile?["built_at"]?.double != nil), guide \(v.profile?["guide"]?.string?.count ?? 0) chars"
        }
        await check("GET /api/doubletap/status", DoubleTapStatus.self, api) { d in
            "enabled \(d.enabled ?? false), listener \(d.listener_running ?? false)"
        }

        // Errors come back as {"error": ...} and surface as APIError messages.
        await expectError("GET /api/nope → 404", status: 404, api) { try await api.get("/api/nope", as: Ignored.self) }
        await expectError("POST /api/cards/999999/status → 404", status: 404, api) {
            try await api.post("/api/cards/999999/status", ["status": "seen"], as: Ignored.self)
        }
        await expectError("PATCH /api/settings (invalid) → 400", status: 400, api) {
            try await api.patch("/api/settings", ["nope": true], as: Ignored.self)
        }
        await check("GET /api/takeover", TakeoverState.self, api) { t in
            (t.active ?? false) ? "in control (task #\(t.task_id ?? 0))" : "idle"
        }
        // Only the refusal paths: never starts (or, while one is running, stops) a takeover.
        await expectError("POST /api/takeover (no goal) → 400", status: 400, api) {
            try await api.post("/api/takeover", ["goal": ""], as: Ignored.self)
        }
        if quick?.takeover?.active != true {
            await expectError("POST /api/takeover/stop (none running) → 409", status: 409, api) {
                try await api.post("/api/takeover/stop", as: Ignored.self)
            }
        }
        await guardCheck(api)

        if full {
            await check("POST /api/ask", AskResult.self, api, method: "POST", body: ["question": "What do I have tomorrow?"], timeout: 300) { r in
                "\(r.answer.count) chars, \(r.citations?.count ?? 0) citations"
            }
            await check("POST /api/draft", DraftResult.self, api, method: "POST",
                        body: ["thread": "Are you free for a call tomorrow?", "kind": "message"], timeout: 300) { r in
                "\(r.text.count) chars"
            }
        } else {
            print("skip  POST /api/ask, POST /api/draft (slow; run with --full)")
        }

        print("\(passed) passed, \(failed) failed")
        return failed == 0
    }

    @discardableResult
    private static func check<T: Decodable>(_ name: String, _ type: T.Type, _ api: API, method: String = "GET",
                                            body: [String: Any]? = nil, timeout: TimeInterval = 30,
                                            describe: (T) -> String) async -> T? {
        let path = String(name.split(separator: " ", maxSplits: 1).last ?? "")
        do {
            let v: T = try await api.request(method, path, body: body, timeout: timeout)
            passed += 1
            print("ok    \(name): \(describe(v))")
            return v
        } catch {
            failed += 1
            print("FAIL  \(name): \((error as? APIError)?.message ?? API.describe(error))")
            return nil
        }
    }

    private static func expectError(_ name: String, status: Int, _ api: API, _ op: () async throws -> Ignored) async {
        do {
            _ = try await op()
            failed += 1
            print("FAIL  \(name): expected an error")
        } catch let e as APIError where e.status == status && !e.message.isEmpty {
            passed += 1
            print("ok    \(name): “\(e.message)”")
        } catch {
            failed += 1
            print("FAIL  \(name): \(error)")
        }
    }

    /// The server rejects state-changing requests without X-Jarvis (our client always sends it).
    private static func guardCheck(_ api: API) async {
        var req = URLRequest(url: api.baseURL.appendingPathComponent("api/overnight/stop"))
        req.httpMethod = "POST"
        do {
            let (data, resp) = try await URLSession(configuration: .ephemeral).data(for: req)
            let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
            let msg = (try? API.decode(ErrorBody.self, from: data))?.error ?? ""
            if code == 403 {
                passed += 1
                print("ok    POST without X-Jarvis → 403: “\(msg)”")
            } else {
                failed += 1
                print("FAIL  POST without X-Jarvis returned \(code)")
            }
        } catch {
            failed += 1
            print("FAIL  guard check: \(error)")
        }
    }

    private static func sampleChecks() async {
        let samples: [(String, (Data) throws -> Void)] = [
            ("status", { _ = try API.decode(Status.self, from: $0) }),
            ("briefing", { _ = try API.decode(BriefingResponse.self, from: $0) }),
            ("cards", { _ = try API.decode(CardsResponse.self, from: $0) }),
            ("tasks", { _ = try API.decode(TasksResponse.self, from: $0) }),
            ("tasks_states", { _ = try API.decode(TasksResponse.self, from: $0) }),
            ("task_1", { _ = try API.decode(TaskInfo.self, from: $0) }),
            ("task_2", { _ = try API.decode(TaskInfo.self, from: $0) }),
            ("workflows", { _ = try API.decode(WorkflowsResponse.self, from: $0) }),
            ("profile", { _ = try API.decode(ProfileResponse.self, from: $0) }),
            ("settings", { _ = try API.decode(SettingsResponse.self, from: $0) }),
            ("runs_current", { _ = try API.decode(RunCurrent.self, from: $0) }),
            ("doubletap_status", { _ = try API.decode(DoubleTapStatus.self, from: $0) }),
            ("voice", { _ = try API.decode(VoiceResponse.self, from: $0) }),
            ("ask", { _ = try API.decode(AskResult.self, from: $0) }),
            ("item_152", { _ = try API.decode(Item.self, from: $0) }),
            ("draft", { _ = try API.decode(DraftResult.self, from: $0) }),
            ("activity", { _ = try API.decode(ActivityResponse.self, from: $0) }),
        ]
        var bad: [String] = []
        for (name, f) in samples {
            guard let d = Samples.data(name) else { bad.append("\(name) (missing)"); continue }
            do { try f(d) } catch { bad.append("\(name): \(API.describe(error))") }
        }
        if bad.isEmpty {
            passed += 1
            print("ok    bundled samples: \(samples.count) files decode")
        } else {
            failed += 1
            print("FAIL  bundled samples: " + bad.joined(separator: "; "))
        }
    }

    /// Untrusted links (from mail, messages, model output) must never launch apps or files.
    private static func linkPolicyChecks() {
        let ok = ["https://zoom.us/j/1", "http://example.com", "mailto:a@b.c", "message://%3Cid%40x%3E"]
        let no = ["file:///Applications/Calculator.app", "file:///tmp/x.command", "javascript:alert(1)",
                  "x-apple.systempreferences:com.apple.preference", "vnc://10.0.0.1", "ssh://host", "smb://srv/share",
                  "jarvis://tasks", "tel:123", "facetime://x", "data:text/html,hi"]
        // conversation links that only open Messages are allowed
        let okMessages = ["sms:+15551234567", "imessage:friend@example.com"]
        let wrong = (ok + okMessages).filter { !SafeOpen.allows(URL(string: $0)!) }
            + no.filter { SafeOpen.allows(URL(string: $0)!) }
        if wrong.isEmpty {
            passed += 1
            print("ok    link policy: \(ok.count) allowed, \(no.count) refused")
        } else {
            failed += 1
            print("FAIL  link policy: " + wrong.joined(separator: ", "))
        }
    }

    /// Jarvis.app can write, read back and delete its own Keychain item (throwaway service).
    private static func keychainCheck() {
        let svc = "Jarvis selftest item"
        let ok = Keychain.save(service: svc, account: "selftest", secret: "s3cret")
            && Keychain.read(service: svc, account: "selftest") == "s3cret"
        Keychain.delete(service: svc)
        let gone = Keychain.read(service: svc, account: "selftest") == nil
        if ok && gone { passed += 1; print("ok    keychain round-trip (app-owned item)") }
        else { failed += 1; print("FAIL  keychain round-trip") }
    }
}
