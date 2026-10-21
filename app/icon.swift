// Renders the app icon into an .iconset folder: icon <out.iconset>
// A night-to-dawn tile with a warm sun rising over the horizon.
import AppKit

let out = CommandLine.arguments[1]
try? FileManager.default.createDirectory(atPath: out, withIntermediateDirectories: true)
for (px, name) in [(16, "16x16"), (32, "16x16@2x"), (32, "32x32"), (64, "32x32@2x"), (128, "128x128"),
                   (256, "128x128@2x"), (256, "256x256"), (512, "256x256@2x"), (512, "512x512"), (1024, "512x512@2x")] {
    let s = CGFloat(px)
    let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: px, pixelsHigh: px, bitsPerSample: 8,
                               samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB,
                               bytesPerRow: 0, bitsPerPixel: 0)!
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
    let inset = s * 0.1
    let rect = NSRect(x: inset, y: inset, width: s - 2 * inset, height: s - 2 * inset)
    let tile = NSBezierPath(roundedRect: rect, xRadius: rect.width * 0.225, yRadius: rect.width * 0.225)
    NSGraphicsContext.saveGraphicsState()
    tile.addClip()
    // Sky: deep night at the top, a warm glow at the horizon.
    NSGradient(colors: [NSColor(red: 0.98, green: 0.55, blue: 0.36, alpha: 1),
                        NSColor(red: 0.55, green: 0.27, blue: 0.52, alpha: 1),
                        NSColor(red: 0.13, green: 0.12, blue: 0.30, alpha: 1)],
               atLocations: [0, 0.42, 1], colorSpace: .deviceRGB)!.draw(in: rect, angle: 90)
    let horizon = rect.minY + rect.height * 0.34
    // Ground below the horizon.
    NSColor(red: 0.10, green: 0.09, blue: 0.20, alpha: 1).setFill()
    NSRect(x: rect.minX, y: rect.minY, width: rect.width, height: horizon - rect.minY).fill()
    // Sun.
    let cx = rect.midX, r = rect.width * 0.2
    let sun = NSBezierPath()
    sun.appendArc(withCenter: NSPoint(x: cx, y: horizon + rect.width * 0.03), radius: r, startAngle: 0, endAngle: 180)
    sun.close()
    NSGradient(starting: NSColor(red: 1.0, green: 0.86, blue: 0.55, alpha: 1),
               ending: NSColor(red: 1.0, green: 0.55, blue: 0.30, alpha: 1))!.draw(in: sun, angle: -90)
    // Rays.
    NSColor(red: 1.0, green: 0.84, blue: 0.6, alpha: 0.95).setStroke()
    for deg in [18.0, 54.0, 90.0, 126.0, 162.0] {
        let a = deg * .pi / 180
        let p = NSBezierPath()
        let base = NSPoint(x: cx, y: horizon + rect.width * 0.03)
        p.move(to: NSPoint(x: base.x + (r * 1.35) * cos(a), y: base.y + (r * 1.35) * sin(a)))
        p.line(to: NSPoint(x: base.x + (r * 1.72) * cos(a), y: base.y + (r * 1.72) * sin(a)))
        p.lineWidth = rect.width * 0.035
        p.lineCapStyle = .round
        p.stroke()
    }
    // Horizon line.
    let line = NSBezierPath()
    line.move(to: NSPoint(x: rect.minX + rect.width * 0.14, y: horizon))
    line.line(to: NSPoint(x: rect.maxX - rect.width * 0.14, y: horizon))
    line.lineWidth = rect.width * 0.03
    line.lineCapStyle = .round
    NSColor(red: 1.0, green: 0.8, blue: 0.62, alpha: 1).setStroke()
    line.stroke()
    NSGraphicsContext.restoreGraphicsState()
    NSColor.white.withAlphaComponent(0.12).setStroke()
    tile.lineWidth = max(1, s / 256)
    tile.stroke()
    NSGraphicsContext.restoreGraphicsState()
    try! rep.representation(using: .png, properties: [:])!.write(to: URL(fileURLWithPath: "\(out)/icon_\(name).png"))
}
