import AppKit

final class Launcher: NSObject, NSApplicationDelegate {
    private var primary: Process?
    private var reopening: Process?

    func applicationDidFinishLaunching(_ notification: Notification) {
        let appMenu = NSMenu()
        appMenu.addItem(withTitle: "開啟配音工具", action: #selector(openTool), keyEquivalent: "o").target = self
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "結束啟動器", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        let item = NSMenuItem()
        item.submenu = appMenu
        let menu = NSMenu()
        menu.addItem(item)
        NSApp.mainMenu = menu
        launch(reopen: false)
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        openTool()
        return false
    }

    @objc private func openTool() {
        launch(reopen: primary != nil)
    }

    private func launch(reopen: Bool) {
        if reopen && reopening != nil { return }
        let resources = Bundle.main.resourceURL!
        let child = Process()
        child.executableURL = resources.appendingPathComponent("python/bin/python3")
        child.arguments = ["-B", "-E", "-s", "-X", "utf8",
                           resources.appendingPathComponent("app.py").path]
        child.terminationHandler = { [weak self] process in
            DispatchQueue.main.async {
                guard let self else { return }
                if reopen { self.reopening = nil } else { self.primary = nil }
                if process.terminationStatus != 0 { self.showLaunchError() }
                if !reopen { NSApp.terminate(nil) }
            }
        }
        do {
            try child.run()
            if reopen { reopening = child } else { primary = child }
        } catch {
            showLaunchError()
            if !reopen { NSApp.terminate(nil) }
        }
    }

    private func showLaunchError() {
        let alert = NSAlert()
        alert.messageText = "無法開啟配音工具"
        alert.informativeText = "請確認已完整解壓縮、預設瀏覽器可以開啟，並稍後再試。"
        NSApp.activate(ignoringOtherApps: true)
        alert.runModal()
    }
}

let app = NSApplication.shared
let launcher = Launcher()
app.delegate = launcher
app.setActivationPolicy(.regular)
app.run()
