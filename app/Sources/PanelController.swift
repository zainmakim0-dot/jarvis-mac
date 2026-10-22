import AppKit
import SwiftUI

/// The drop-down panel: an NSPopover anchored to the status item, hosting the SwiftUI panel.
///
/// NSPopover (rather than MenuBarExtra(.window)) because it can be opened programmatically (from a
/// notification, ⌘K-style shortcuts, the right-click menu), coexists with a right-click NSMenu on the
/// same status item, sizes exactly to a fixed content size, and gives its text fields real key focus.
@MainActor
final class PanelController: NSObject, NSPopoverDelegate {
    private let popover = NSPopover()
    private let model: AppModel
    private weak var statusItem: NSStatusItem?
    private var keyMonitor: Any?
    private var clickMonitor: Any?
    private var resignObserver: Any?

    init(model: AppModel, statusItem: NSStatusItem) {
        self.model = model
        self.statusItem = statusItem
        super.init()
        // every link anywhere in the panel goes through the SafeOpen allowlist (views may refine it)
        let host = NSHostingController(rootView: PanelView().environment(model)
            .environment(\.openURL, OpenURLAction { [weak model] url in
                model?.handleLink(url, citations: []) ?? .discarded
            }))
        host.sizingOptions = []
        host.view.frame = NSRect(x: 0, y: 0, width: Theme.panelWidth, height: Theme.panelHeight)
        popover.contentViewController = host
        popover.contentSize = NSSize(width: Theme.panelWidth, height: Theme.panelHeight)
        // Closed by our own monitors (outside clicks, app deactivation, Esc) so the screenshot viewer,
        // a window of this app, can be used without closing the panel.
        popover.behavior = .applicationDefined
        popover.animates = true
        popover.delegate = self
    }

    var isShown: Bool { popover.isShown }

    func toggle() {
        if popover.isShown { close() } else { show() }
    }

    func show(section: PanelSection? = nil) {
        if let section { model.show(section) }
        guard !popover.isShown, let button = statusItem?.button else {
            activate()
            return
        }
        popover.show(relativeTo: button.bounds, of: button, preferredEdge: .minY)
        activate()
        model.panelOpen = true
        installMonitors()
    }

    func close() {
        guard popover.isShown else { return }
        popover.performClose(nil)
    }

    private func activate() {
        NSApp.activate(ignoringOtherApps: true)
        popover.contentViewController?.view.window?.makeKey()
    }

    func popoverDidClose(_ notification: Notification) {
        model.panelOpen = false
        removeMonitors()
    }

    // MARK: Monitors

    private func installMonitors() {
        removeMonitors()
        keyMonitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { [weak self] ev in
            guard let self, self.popover.isShown else { return ev }
            return self.handleKey(ev) ? nil : ev
        }
        clickMonitor = NSEvent.addGlobalMonitorForEvents(matching: [.leftMouseDown, .rightMouseDown]) { [weak self] _ in
            MainActor.assumeIsolated { self?.close() }
        }
        resignObserver = NotificationCenter.default.addObserver(forName: NSApplication.didResignActiveNotification,
                                                                object: nil, queue: .main) { [weak self] _ in
            MainActor.assumeIsolated { self?.close() }
        }
    }

    private func removeMonitors() {
        if let m = keyMonitor { NSEvent.removeMonitor(m) }
        if let m = clickMonitor { NSEvent.removeMonitor(m) }
        if let o = resignObserver { NotificationCenter.default.removeObserver(o) }
        keyMonitor = nil; clickMonitor = nil; resignObserver = nil
    }

    /// ⌘1…⌘4 switch sections, ⌘K focuses Ask, ⌘N starts a new task, Esc goes back or closes.
    private func handleKey(_ ev: NSEvent) -> Bool {
        // Only for the panel's own window (the screenshot viewer handles its own keys).
        guard ev.window === popover.contentViewController?.view.window else { return false }
        let flags = ev.modifierFlags.intersection(.deviceIndependentFlagsMask)
        if ev.keyCode == 53 && flags.subtracting([.function, .numericPad]).isEmpty {   // Esc
            if model.asking && model.section == .ask && model.routes.isEmpty { model.cancelAsk(); return true }
            if !model.routes.isEmpty { model.pop() } else { close() }
            return true
        }
        guard flags == .command, let ch = ev.charactersIgnoringModifiers?.lowercased() else { return false }
        switch ch {
        case "1": model.show(.today); return true
        case "2": model.show(.ask); return true
        case "3": model.show(.tasks); return true
        case "4", ",": model.show(.settings); return true
        case "k": model.focusAsk(); return true
        case "n": model.show(.tasks); model.push(.newTask); return true
        case "r": model.invalidate("status", "today", "tasks", "settings"); return true
        case "w": close(); return true
        default: return false
        }
    }
}
