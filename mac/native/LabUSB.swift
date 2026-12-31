import AppKit
import Darwin
import SwiftUI

@main
enum LabUSBMain {
    @MainActor
    static func main() {
        signal(SIGPIPE, SIG_IGN)
        #if LABUSB_PREVIEW
        guard CommandLine.arguments.count == 3, CommandLine.arguments[1] == "--preview" else {
            fputs("Usage: preview --preview PATH.png\n", stderr)
            exit(2)
        }
        do {
            try renderPreview(to: URL(fileURLWithPath: CommandLine.arguments[2]))
        } catch {
            fputs("Preview failed: \(error.localizedDescription)\n", stderr)
            exit(1)
        }
        #else
        if CommandLine.arguments.contains("--self-test") {
            DispatchQueue.global().asyncAfter(deadline: .now() + 60) {
                fputs("Native helper self-test timed out\n", stderr)
                exit(2)
            }
            do {
                try Host.selfTest()
            } catch {
                fputs("LabUSB self-test failed: \(error.localizedDescription)\n", stderr)
                exit(1)
            }
            return
        }
        let application = NSApplication.shared
        let delegate = AppDelegate()
        application.setActivationPolicy(.regular)
        application.delegate = delegate
        withExtendedLifetime(delegate) { application.run() }
        #endif
    }
}

#if LABUSB_PREVIEW
// CI-only rendering of this view's pixels. The window is never ordered on screen
// and the app delegate, USB helper, discovery sockets and timers are never started.
@MainActor
private func renderPreview(to path: URL) throws {
    let app = NSApplication.shared
    app.setActivationPolicy(.accessory)
    app.appearance = NSAppearance(named: .aqua)
    let frame = NSRect(x: 0, y: 0, width: 1024, height: 672)
    let window = NSWindow(contentRect: frame, styleMask: .borderless, backing: .buffered, defer: false)
    let content = Dashboard(model: ShareModel.preview())
        .environment(\.colorScheme, .light)
        .environment(\.locale, Locale(identifier: "zh-Hans"))
        .frame(width: frame.width, height: frame.height)
    let view = NSHostingView(rootView: content)
    window.contentView = view
    view.frame = frame
    window.makeFirstResponder(nil)
    view.layoutSubtreeIfNeeded()
    RunLoop.main.run(until: Date(timeIntervalSinceNow: 0.25))
    view.layoutSubtreeIfNeeded()
    guard let bitmap = view.bitmapImageRepForCachingDisplay(in: view.bounds) else {
        throw HostError(message: "Cannot allocate preview bitmap")
    }
    view.cacheDisplay(in: view.bounds, to: bitmap)
    guard let png = bitmap.representation(using: .png, properties: [:]) else {
        throw HostError(message: "Cannot encode preview")
    }
    try png.write(to: path, options: .atomic)
    window.contentView = nil
}
#endif

@MainActor
private final class AppDelegate: NSObject, NSApplicationDelegate, NSMenuDelegate {
    private let model = ShareModel()
    private var window: NSWindow?
    private var status: NSStatusItem?
    private var quitting = false

    func applicationDidFinishLaunching(_ notification: Notification) {
        configureMenu()
        let view = NSHostingView(rootView: Dashboard(model: model))
        let main = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 964, height: 622),
                            styleMask: [.titled, .closable, .miniaturizable, .resizable],
                            backing: .buffered, defer: false)
        main.title = "LabUSB"
        main.isReleasedWhenClosed = false
        main.contentView = view
        main.contentMinSize = NSSize(width: 846, height: 532)
        main.center()
        main.setFrameAutosaveName("LabUSBMain")
        window = main
        showWindow()
        model.start()
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        showWindow()
        return true
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        false
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard !quitting else { return .terminateLater }
        if model.sharing && !confirm("停止共享并退出 LabUSB？",
                                     detail: "所有 Windows 连接都会中断，请先完成读写。",
                                     action: "停止并退出") {
            return .terminateCancel
        }
        quitting = true
        window?.orderOut(nil)
        model.shutdown {
            DispatchQueue.main.async { NSApp.reply(toApplicationShouldTerminate: true) }
        }
        return .terminateLater
    }

    @objc private func showWindow() {
        NSApp.activate(ignoringOtherApps: true)
        window?.makeKeyAndOrderFront(nil)
    }

    @objc private func stopSharing() {
        showWindow()
        model.stop()
    }

    private func configureMenu() {
        let main = NSMenu()
        func addSection(_ submenu: NSMenu) {
            let item = NSMenuItem(title: submenu.title, action: nil, keyEquivalent: "")
            main.addItem(item)
            item.submenu = submenu
        }
        let app = NSMenu()
        app.addItem(withTitle: "关于 LabUSB", action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
        app.addItem(withTitle: "隐藏 LabUSB", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        app.addItem(.separator())
        app.addItem(withTitle: "退出 LabUSB", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        addSection(app)
        let edit = NSMenu(title: "编辑")
        edit.addItem(withTitle: "剪切", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        edit.addItem(withTitle: "拷贝", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        edit.addItem(withTitle: "粘贴", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        edit.addItem(withTitle: "全选", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        addSection(edit)
        let windows = NSMenu(title: "窗口")
        windows.addItem(withTitle: "打开 LabUSB", action: #selector(showWindow), keyEquivalent: "1").target = self
        windows.addItem(withTitle: "关闭窗口", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        addSection(windows)
        NSApp.mainMenu = main

        let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        item.button?.image = NSImage(systemSymbolName: "waveform.path.ecg", accessibilityDescription: "LabUSB")
        item.button?.toolTip = "LabUSB"
        let menu = NSMenu()
        menu.delegate = self
        item.menu = menu
        status = item
    }

    func menuNeedsUpdate(_ menu: NSMenu) {
        menu.removeAllItems()
        let text = model.sharing ? "已连接 \(model.connected) 台 · \(model.address)" : "未开启共享"
        menu.addItem(withTitle: text, action: nil, keyEquivalent: "")
        menu.addItem(.separator())
        menu.addItem(withTitle: "打开 LabUSB", action: #selector(showWindow), keyEquivalent: "").target = self
        if model.sharing && !model.busy {
            menu.addItem(withTitle: "停止全部共享…", action: #selector(stopSharing), keyEquivalent: "").target = self
        }
        menu.addItem(withTitle: "退出 LabUSB", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "")
    }
}
