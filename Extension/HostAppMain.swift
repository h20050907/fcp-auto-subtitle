import Cocoa

@main
final class HostAppDelegate: NSObject, NSApplicationDelegate {
    var window: NSWindow?

    func applicationDidFinishLaunching(_ notification: Notification) {
        let win = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 420, height: 180),
            styleMask: [.titled, .closable],
            backing: .buffered,
            defer: false
        )
        win.center()
        win.title = "FCP Auto Subtitle"

        let label = NSTextField(wrappingLabelWithString: "FCP Auto Subtitle 延伸功能已安裝。\n\n請打開 Final Cut Pro，點擊視窗左上角的「工作流程延伸功能 (Workflow Extensions)」按鈕即可使用。")
        label.alignment = .center
        label.frame = NSRect(x: 24, y: 40, width: 372, height: 100)
        win.contentView?.addSubview(label)
        win.makeKeyAndOrderFront(nil)
        self.window = win
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        return true
    }
}
