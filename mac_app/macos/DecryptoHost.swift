import Cocoa
import WebKit
import Darwin

class AppDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate, WKUIDelegate {
    var window: NSWindow!
    var webView: WKWebView!
    var serverProcess: Process?
    var mdnsProcess: Process?
    var stayAwakeActivity: NSObjectProtocol?
    let port = "8765"

    func applicationDidFinishLaunching(_ notification: Notification) {
        stayAwakeActivity = ProcessInfo.processInfo.beginActivity(
            options: [.userInitiated, .idleDisplaySleepDisabled, .idleSystemSleepDisabled],
            reason: "Hosting a Decrypto game"
        )
        startServer()
        startMDNS()
        setupMenu()
        setupWindow()
        waitForServerAndLoad()
    }

    func windowWillClose(_ notification: Notification) {
        stopServer()
    }

    func applicationWillTerminate(_ notification: Notification) {
        if let activity = stayAwakeActivity {
            ProcessInfo.processInfo.endActivity(activity)
        }
        stopServer()
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        return true
    }

    private func setupMenu() {
        let mainMenu = NSMenu()
        let appMenuItem = NSMenuItem()
        mainMenu.addItem(appMenuItem)
        let appMenu = NSMenu()
        appMenu.addItem(withTitle: "Reload Host View", action: #selector(reloadPage), keyEquivalent: "r")
        appMenu.addItem(NSMenuItem.separator())
        appMenu.addItem(withTitle: "Quit Decrypto Host", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appMenuItem.submenu = appMenu
        NSApp.mainMenu = mainMenu
    }

    @objc private func reloadPage() {
        webView?.reloadFromOrigin()
    }

    private func setupWindow() {
        let rect = NSRect(x: 0, y: 0, width: 1180, height: 840)
        window = NSWindow(
            contentRect: rect,
            styleMask: [.titled, .closable, .miniaturizable, .resizable],
            backing: .buffered,
            defer: false
        )
        window.title = "Decrypto Host"
        window.center()
        window.delegate = self

        let config = WKWebViewConfiguration()
        config.websiteDataStore = .nonPersistent()
        webView = WKWebView(frame: rect, configuration: config)
        webView.uiDelegate = self
        webView.autoresizingMask = [.width, .height]
        window.contentView = webView
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    // MARK: - WKUIDelegate for JS alert/confirm
    func webView(
        _ webView: WKWebView,
        runJavaScriptAlertPanelWithMessage message: String,
        initiatedByFrame frame: WKFrameInfo,
        completionHandler: @escaping () -> Void
    ) {
        let alert = NSAlert()
        alert.messageText = message
        alert.addButton(withTitle: "OK")
        alert.runModal()
        completionHandler()
    }

    func webView(
        _ webView: WKWebView,
        runJavaScriptConfirmPanelWithMessage message: String,
        initiatedByFrame frame: WKFrameInfo,
        completionHandler: @escaping (Bool) -> Void
    ) {
        let alert = NSAlert()
        alert.messageText = message
        alert.addButton(withTitle: "Confirm")
        alert.addButton(withTitle: "Cancel")
        let response = alert.runModal()
        completionHandler(response == .alertFirstButtonReturn)
    }

    private func getLanIP() -> String {
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        proc.arguments = [
            "-c",
            "import socket; s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM); s.connect(('8.8.8.8',80)); print(s.getsockname()[0])"
        ]
        let pipe = Pipe()
        proc.standardOutput = pipe
        do {
            try proc.run()
            proc.waitUntilExit()
            let data = pipe.fileHandleForReading.readDataToEndOfFile()
            let ip = String(data: data, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            if !ip.isEmpty && !ip.hasPrefix("127.") {
                return ip
            }
        } catch {}
        return "127.0.0.1"
    }

    private func startMDNS() {
        let lanIP = getLanIP()
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/usr/bin/dns-sd")
        proc.arguments = ["-P", "Decrypto Host", "_http._tcp", "local", port, "decrypto.local", lanIP]
        proc.standardOutput = FileHandle.nullDevice
        proc.standardError = FileHandle.nullDevice
        try? proc.run()
        mdnsProcess = proc
    }

    private func startServer() {
        guard let resourcePath = Bundle.main.resourcePath else { return }
        let appRoot = (resourcePath as NSString).appendingPathComponent("app")
        let venvPython = (appRoot as NSString).appendingPathComponent("mac_app/.venv/bin/python")
        let fallbackPython = "/Users/gavinwhitaker/Downloads/Decrypto/mac_app/.venv/bin/python"
        let pythonPath = FileManager.default.fileExists(atPath: venvPython) ? venvPython : fallbackPython

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: pythonPath)
        proc.arguments = ["-m", "uvicorn", "mac_app.server:app", "--host", "0.0.0.0", "--port", port]
        proc.currentDirectoryURL = URL(fileURLWithPath: appRoot)
        var env = ProcessInfo.processInfo.environment
        env["PYTHONPATH"] = appRoot
        env["DECRYPTO_PORT"] = port
        env["DECRYPTO_PARENT_PID"] = String(getpid())
        proc.environment = env

        do {
            try proc.run()
            serverProcess = proc
        } catch {
            let alert = NSAlert()
            alert.messageText = "Failed to start Decrypto server"
            alert.informativeText = error.localizedDescription
            alert.runModal()
            NSApp.terminate(nil)
        }
    }

    private func killProcessTree(_ proc: Process?) {
        guard let p = proc else { return }
        let pid = p.processIdentifier
        guard pid > 0 else { return }

        if p.isRunning {
            // Send SIGTERM to process and any child processes
            _ = kill(pid, SIGTERM)
            let pkillTerm = Process()
            pkillTerm.executableURL = URL(fileURLWithPath: "/usr/bin/pkill")
            pkillTerm.arguments = ["-TERM", "-P", String(pid)]
            try? pkillTerm.run()
            pkillTerm.waitUntilExit()

            let deadline = Date().addingTimeInterval(0.8)
            while p.isRunning && Date() < deadline {
                Thread.sleep(forTimeInterval: 0.05)
            }

            if p.isRunning {
                let pkillKill = Process()
                pkillKill.executableURL = URL(fileURLWithPath: "/usr/bin/pkill")
                pkillKill.arguments = ["-KILL", "-P", String(pid)]
                try? pkillKill.run()
                pkillKill.waitUntilExit()
                _ = kill(pid, SIGKILL)
            }
            p.waitUntilExit()
        }
    }

    func stopServer() {
        killProcessTree(serverProcess)
        killProcessTree(mdnsProcess)
        serverProcess = nil
        mdnsProcess = nil
    }

    private func waitForServerAndLoad() {
        let healthURL = URL(string: "http://127.0.0.1:\(port)/health")!
        let hostURL = URL(string: "http://127.0.0.1:\(port)/host")!

        DispatchQueue.global(qos: .userInitiated).async {
            for _ in 0..<40 {
                if let data = try? Data(contentsOf: healthURL), !data.isEmpty {
                    DispatchQueue.main.async {
                        var req = URLRequest(url: hostURL)
                        req.cachePolicy = .reloadIgnoringLocalAndRemoteCacheData
                        self.webView.load(req)
                    }
                    return
                }
                Thread.sleep(forTimeInterval: 0.15)
            }
            DispatchQueue.main.async {
                self.webView.loadHTMLString("<html><body style='background:#06070d;color:#e6ecff;font-family:sans-serif;padding:40px'><h2>Server failed to start on port \(self.port).</h2><p>Check if another process is already using port \(self.port).</p></body></html>", baseURL: nil)
            }
        }
    }
}

let app = NSApplication.shared
app.setActivationPolicy(.regular)
let delegate = AppDelegate()
app.delegate = delegate

// Ensure signals (SIGTERM/SIGINT) also clean up child processes
signal(SIGTERM, SIG_IGN)
signal(SIGINT, SIG_IGN)
let sigTermSource = DispatchSource.makeSignalSource(signal: SIGTERM, queue: .main)
sigTermSource.setEventHandler {
    delegate.stopServer()
    exit(0)
}
sigTermSource.resume()
let sigIntSource = DispatchSource.makeSignalSource(signal: SIGINT, queue: .main)
sigIntSource.setEventHandler {
    delegate.stopServer()
    exit(0)
}
sigIntSource.resume()

app.run()
