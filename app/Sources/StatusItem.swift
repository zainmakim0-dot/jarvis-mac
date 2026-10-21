import AppKit
import ServiceManagement

/// The sun-on-the-horizon glyph, drawn in code as a template image.
enum Glyph {
    /// - Parameters:
    ///   - rays: 0…1, how far the rays reach (animated while Sentient is working).
    ///   - dot: a small badge dot (something needs you, used with no count).
    static func image(rays: CGFloat = 1, size: CGFloat = 18) -> NSImage {
        let img = NSImage(size: NSSize(width: size, height: size), flipped: false) { rect in
            let s = rect.width / 18
            NSColor.black.setStroke()
            NSColor.black.setFill()
            let cx = 9 * s, horizon = 4.6 * s
            // Horizon
            let line = NSBezierPath()
            line.move(to: NSPoint(x: 1.6 * s, y: horizon))
            line.line(to: NSPoint(x: 16.4 * s, y: horizon))
            line.lineWidth = 1.5 * s
            line.lineCapStyle = .round
            line.stroke()
            // Half sun, lifted a hair off the horizon
            let base = horizon + 1.7 * s
            let sun = NSBezierPath()
            sun.appendArc(withCenter: NSPoint(x: cx, y: base), radius: 4.1 * s, startAngle: 0, endAngle: 180)
            sun.close()
            sun.fill()
            // Rays
            let inner = 5.9 * s
            let outer = inner + (1.3 + 1.2 * rays) * s
            for deg in [18.0, 54.0, 90.0, 126.0, 162.0] {
                let a = deg * .pi / 180
                let p = NSBezierPath()
                p.move(to: NSPoint(x: cx + inner * cos(a), y: base + inner * sin(a)))
                p.line(to: NSPoint(x: cx + outer * cos(a), y: base + outer * sin(a)))
                p.lineWidth = 1.45 * s
                p.lineCapStyle = .round
                p.stroke()
            }
            return true
        }
        img.isTemplate = true
        img.accessibilityDescription = "Sentient"
        return img
    }
}

/// Menu bar item: glyph + a compact count; left click toggles the panel, right/ctrl click shows a menu.
@MainActor
final class StatusItemController: NSObject, NSMenuDelegate {
    let item: NSStatusItem
    private let model: AppModel
    var onToggle: (() -> Void)?
    var onOpen: (() -> Void)?
    private var animTimer: Timer?
    private var phase: CGFloat = 0
    private let restImage = Glyph.image()
    private lazy var frames: [NSImage] = (0..<12).map { i in
        Glyph.image(rays: 0.5 + 0.5 * cos(CGFloat(i) / 12 * 2 * .pi))
    }
    private var frameIndex = 0

    init(model: AppModel) {
        self.model = model
        item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        super.init()
        item.autosaveName = "SentientStatusItem"
        if let b = item.button {
            b.image = restImage
            b.imagePosition = .imageLeading
            b.target = self
            b.action = #selector(clicked(_:))
            b.sendAction(on: [.leftMouseUp, .rightMouseUp])
            b.toolTip = "Sentient"
            b.setAccessibilityTitle("Sentient")
        }
        update()
    }

    @objc private func clicked(_ sender: Any?) {
        let ev = NSApp.currentEvent
        if ev?.type == .rightMouseUp || ev?.modifierFlags.contains(.control) == true {
            showMenu()
        } else {
            onToggle?()
        }
    }

    // MARK: Appearance

    func update() {
        guard let b = item.button else { return }
        let approvals = model.approvalsCount
        let cards = model.newCardCount
        let count = approvals > 0 ? approvals : cards
        if count > 0 {
            let font = NSFont.monospacedDigitSystemFont(ofSize: 12, weight: approvals > 0 ? .semibold : .medium)
            b.attributedTitle = NSAttributedString(string: " \(count)", attributes: [.font: font, .baselineOffset: 0.5])
        } else {
            b.title = ""
        }
        b.toolTip = tooltip(approvals: approvals, cards: cards)
        let busy = model.runActive || model.agentActive
        if busy { startAnimating() } else { stopAnimating() }
        b.appearsDisabled = !model.isReady && model.status == nil
    }

    private func tooltip(approvals: Int, cards: Int) -> String {
        var parts: [String] = []
        if approvals > 0 { parts.append(Format.plural(approvals, "step", "steps") + " waiting for your approval") }
        if cards > 0 { parts.append(Format.plural(cards, "new Sidekick card")) }
        if model.runActive { parts.append("overnight run in progress") }
        if model.agentActive { parts.append("agent working") }
        if case .failed(let title, _, _) = model.backendState { parts = [title] }
        return parts.isEmpty ? "Sentient" : "Sentient: " + parts.joined(separator: ", ")
    }

    private func startAnimating() {
        guard animTimer == nil else { return }
        let t = Timer(timeInterval: 0.16, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated {
                guard let self else { return }
                self.frameIndex = (self.frameIndex + 1) % self.frames.count
                self.item.button?.image = self.frames[self.frameIndex]
            }
        }
        RunLoop.main.add(t, forMode: .common)
        animTimer = t
    }

    private func stopAnimating() {
        animTimer?.invalidate()
        animTimer = nil
        item.button?.image = restImage
    }

    // MARK: Menu

    func showMenu() {
        let menu = NSMenu()
        menu.delegate = self
        build(menu)
        // For automated checks only: close the menu by itself after N seconds.
        if let s = ProcessInfo.processInfo.environment["SENTIENT_MENU_AUTOCLOSE"], let secs = Double(s) {
            let t = Timer(timeInterval: secs, repeats: false) { _ in menu.cancelTracking() }
            RunLoop.main.add(t, forMode: .eventTracking)
        }
        item.menu = menu
        item.button?.performClick(nil)
        item.menu = nil
    }

    private func build(_ menu: NSMenu) {
        let summary = NSMenuItem(title: summaryText(), action: nil, keyEquivalent: "")
        summary.isEnabled = false
        menu.addItem(summary)
        menu.addItem(entry("Open Sentient", #selector(openPanel), key: ""))
        menu.addItem(.separator())

        let running = model.runActive
        let run = entry(running ? "Overnight Run in Progress…" : "Run Overnight Now", #selector(runNow))
        run.isEnabled = model.isReady && !running
        menu.addItem(run)
        let paused = model.status?.paused ?? false
        let pause = entry("Pause Overnight", #selector(togglePause), checked: paused)
        pause.isEnabled = model.isReady
        menu.addItem(pause)
        let dtOn = model.settings?.settings.doubletap?.enabled ?? model.doubletap?.enabled ?? false
        let dt = entry("Double Tap", #selector(toggleDoubleTap), checked: dtOn)
        dt.isEnabled = model.isReady
        menu.addItem(dt)
        menu.addItem(.separator())
        model.refreshLoginItem()
        menu.addItem(entry("Open at Login", #selector(toggleLogin), checked: model.loginItemEnabled))
        menu.addItem(.separator())
        menu.addItem(entry("Quit Sentient", #selector(NSApplication.terminate(_:)), key: "q", target: NSApp))
    }

    private func summaryText() -> String {
        switch model.backendState {
        case .starting(let s): return s
        case .failed(let t, _, _): return t
        case .ready:
            let c = model.status?.counts
            var parts: [String] = []
            if let a = c?.approvals, a > 0 { parts.append(Format.plural(a, "approval") + " waiting") }
            if let n = c?.cards_open, n > 0 { parts.append(Format.plural(n, "Sidekick card")) }
            if let t = c?.tasks_active, t > 0 { parts.append(Format.plural(t, "task") + " running") }
            if model.runActive { parts.append("overnight run in progress") }
            return parts.isEmpty ? "Nothing needs you right now" : parts.joined(separator: " · ")
        }
    }

    private func entry(_ title: String, _ action: Selector, key: String = "", checked: Bool = false,
                       target: AnyObject? = nil) -> NSMenuItem {
        let i = NSMenuItem(title: title, action: action, keyEquivalent: key)
        i.target = target ?? self
        i.state = checked ? .on : .off
        return i
    }

    @objc private func openPanel() { onOpen?() }
    @objc private func runNow() { model.runOvernight() }
    @objc private func togglePause() { model.setPaused(!(model.status?.paused ?? false)) }
    @objc private func toggleDoubleTap() {
        let on = model.settings?.settings.doubletap?.enabled ?? model.doubletap?.enabled ?? false
        model.setDoubleTap(!on)
        if var s = model.settings { s.settings.doubletap?.enabled = !on; model.settings = s }
    }
    @objc private func toggleLogin() { model.setLoginItem(!model.loginItemEnabled) }
}
