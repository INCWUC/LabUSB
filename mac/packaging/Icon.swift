// Generate every icon size at its own resolution, including the 16 pt glyph.
import AppKit

func render(_ pixels: Int) -> Data {
    let bitmap = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: pixels, pixelsHigh: pixels,
                                  bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true,
                                  isPlanar: false, colorSpaceName: .deviceRGB,
                                  bytesPerRow: 0, bitsPerPixel: 0)!
    NSGraphicsContext.saveGraphicsState()
    defer { NSGraphicsContext.restoreGraphicsState() }
    let graphics = NSGraphicsContext(bitmapImageRep: bitmap)!
    NSGraphicsContext.current = graphics
    let scale = CGFloat(pixels) / 1024
    let ctx = graphics.cgContext
    ctx.scaleBy(x: scale, y: scale)
    let tile = NSBezierPath(roundedRect: NSRect(x: 100, y: 100, width: 824, height: 824),
                            xRadius: 188, yRadius: 188)
    ctx.saveGState()
    ctx.setShadow(offset: CGSize(width: 0, height: -21 * scale), blur: 29 * scale,
                  color: NSColor.black.withAlphaComponent(0.23).cgColor)
    NSColor.black.setFill()
    tile.fill()
    ctx.restoreGState()
    NSGradient(starting: NSColor(srgbRed: 0.075, green: 0.66, blue: 0.56, alpha: 1),
               ending: NSColor(srgbRed: 0.012, green: 0.245, blue: 0.28, alpha: 1))!
        .draw(in: tile, angle: -77)
    NSColor.white.withAlphaComponent(0.24).setStroke()
    tile.lineWidth = 5
    tile.stroke()
    let wave = NSBezierPath()
    wave.move(to: NSPoint(x: 223, y: 512))
    for point in [NSPoint(x: 337, y: 512), NSPoint(x: 429, y: 721), NSPoint(x: 582, y: 302),
                  NSPoint(x: 679, y: 512), NSPoint(x: 801, y: 512)] {
        wave.line(to: point)
    }
    wave.lineWidth = pixels <= 32 ? 70 : 53
    wave.lineCapStyle = .round
    wave.lineJoinStyle = .round
    NSColor(srgbRed: 0.925, green: 1, blue: 0.975, alpha: 1).setStroke()
    wave.stroke()
    return bitmap.representation(using: .png, properties: [:])!
}

let folder = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
for size in [16, 32, 128, 256, 512] {
    for density in 1...2 {
        let name = "icon_\(size)x\(size)" + (density == 2 ? "@2x.png" : ".png")
        try render(size * density).write(to: folder.appendingPathComponent(name))
    }
}
