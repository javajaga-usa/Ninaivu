import AppKit
import WebKit

final class AppDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate,
                         WKNavigationDelegate, WKUIDelegate, WKDownloadDelegate {
    private var proxy: Proxy?
    private var window: NSWindow!
    private var webView: WKWebView!
    private var extraWindows: [NSWindow] = []
    private let storeStatus = NSMenuItem(title: "Photo store: starting", action: nil, keyEquivalent: "")
    private let pauseItem = NSMenuItem(title: "Pause Photo Store", action: #selector(togglePause), keyEquivalent: "")

    func applicationDidFinishLaunching(_ notification: Notification) {
        buildMenus()
        ThumbStore.onStatus = { [weak self] text in self?.storeStatus.title = text }
        guard let server = Settings.serverURL ?? askForServer(first: true) else {
            NSApp.terminate(nil)
            return
        }
        Settings.serverURL = server
        let proxy = Proxy(upstream: server)
        self.proxy = proxy
        proxy.start(preferred: Settings.proxyPort == 0 ? 47610 : Settings.proxyPort) { [weak self] ok in
            guard let self else { return }
            guard ok else {
                self.fail("Ninaivu Viewer could not open its helper on this Mac (no free port near \(Settings.proxyPort)).")
                return
            }
            Settings.proxyPort = proxy.port
            self.openWindow()
        }
        pauseItem.title = Settings.storeEnabled ? "Pause Photo Store" : "Resume Photo Store"
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        if !flag { window?.makeKeyAndOrderFront(nil) }
        return true
    }

    // MARK: - The window

    private func configuration() -> WKWebViewConfiguration {
        let config = WKWebViewConfiguration()
        config.websiteDataStore = .default()
        config.preferences.isElementFullscreenEnabled = true
        config.mediaTypesRequiringUserActionForPlayback = []
        config.applicationNameForUserAgent = "NinaivuViewer/1"
        // Links to send (share, "Who is this?") name the server, not this
        // Mac's helper: static/js/pages/family/sharing.js reads this.
        if let server = Settings.serverURL {
            let origin = server.absoluteString.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
            let script = "window.ninaivuLinkOrigin = \(jsString(origin));"
            config.userContentController.addUserScript(
                WKUserScript(source: script, injectionTime: .atDocumentStart, forMainFrameOnly: false))
        }
        return config
    }

    private func openWindow() {
        let view = WKWebView(frame: .zero, configuration: configuration())
        view.navigationDelegate = self
        view.uiDelegate = self
        view.allowsBackForwardNavigationGestures = true
        view.allowsMagnification = true
        webView = view

        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1320, height: 880),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView],
                          backing: .buffered, defer: false)
        window.title = "Ninaivu"
        window.titlebarAppearsTransparent = true
        window.contentView = view
        window.delegate = self
        window.center()
        window.setFrameAutosaveName("NinaivuViewerMain")
        window.tabbingMode = .disallowed
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        goHome()
    }

    private func goHome() {
        guard let proxy, let url = URL(string: proxy.localOrigin + "/") else { return }
        webView.load(URLRequest(url: url))
    }

    // MARK: - Menus

    private func buildMenus() {
        let main = NSMenu()

        let appMenu = NSMenu()
        appMenu.addItem(withTitle: "About Ninaivu Viewer", action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "Change Server…", action: #selector(changeServer), keyEquivalent: ",")
        appMenu.addItem(.separator())
        storeStatus.isEnabled = false
        appMenu.addItem(storeStatus)
        appMenu.addItem(pauseItem)
        appMenu.addItem(withTitle: "Photo Store Size Limit…", action: #selector(setLimit), keyEquivalent: "")
        appMenu.addItem(withTitle: "Empty Photo Store", action: #selector(emptyStore), keyEquivalent: "")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "Hide Ninaivu Viewer", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        let others = appMenu.addItem(withTitle: "Hide Others", action: #selector(NSApplication.hideOtherApplications(_:)), keyEquivalent: "h")
        others.keyEquivalentModifierMask = [.command, .option]
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "Quit Ninaivu Viewer", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        main.addItem(submenu: appMenu, title: "Ninaivu Viewer")

        let edit = NSMenu(title: "Edit")
        edit.addItem(withTitle: "Undo", action: Selector(("undo:")), keyEquivalent: "z")
        let redo = edit.addItem(withTitle: "Redo", action: Selector(("redo:")), keyEquivalent: "z")
        redo.keyEquivalentModifierMask = [.command, .shift]
        edit.addItem(.separator())
        edit.addItem(withTitle: "Cut", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        edit.addItem(withTitle: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        edit.addItem(withTitle: "Paste", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        edit.addItem(withTitle: "Select All", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        main.addItem(submenu: edit, title: "Edit")

        let view = NSMenu(title: "View")
        view.addItem(withTitle: "Back", action: #selector(goBack), keyEquivalent: "[")
        view.addItem(withTitle: "Forward", action: #selector(goForward), keyEquivalent: "]")
        view.addItem(withTitle: "Reload", action: #selector(reload), keyEquivalent: "r")
        view.addItem(.separator())
        view.addItem(withTitle: "Actual Size", action: #selector(actualSize), keyEquivalent: "0")
        view.addItem(withTitle: "Zoom In", action: #selector(zoomIn), keyEquivalent: "+")
        view.addItem(withTitle: "Zoom Out", action: #selector(zoomOut), keyEquivalent: "-")
        view.addItem(.separator())
        let full = view.addItem(withTitle: "Enter Full Screen", action: #selector(NSWindow.toggleFullScreen(_:)), keyEquivalent: "f")
        full.keyEquivalentModifierMask = [.command, .control]
        main.addItem(submenu: view, title: "View")

        let windowMenu = NSMenu(title: "Window")
        windowMenu.addItem(withTitle: "Minimize", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        windowMenu.addItem(withTitle: "Zoom", action: #selector(NSWindow.performZoom(_:)), keyEquivalent: "")
        main.addItem(submenu: windowMenu, title: "Window")
        NSApp.windowsMenu = windowMenu

        NSApp.mainMenu = main
    }

    @objc private func goBack() { webView?.goBack() }
    @objc private func goForward() { webView?.goForward() }
    @objc private func reload() { webView?.reload() }
    @objc private func actualSize() { webView?.pageZoom = 1 }
    @objc private func zoomIn() { webView.map { $0.pageZoom = min(3, $0.pageZoom + 0.1) } }
    @objc private func zoomOut() { webView.map { $0.pageZoom = max(0.5, $0.pageZoom - 0.1) } }

    @objc private func changeServer() {
        guard let server = askForServer(first: false), server != Settings.serverURL else { return }
        Settings.serverURL = server
        // The sign-in and the page's kept copy were the old server's: they
        // belong to the helper's address, which stays the same.
        WKWebsiteDataStore.default().removeData(ofTypes: WKWebsiteDataStore.allWebsiteDataTypes(),
                                                modifiedSince: .distantPast) { [weak self] in
            guard let self else { return }
            self.proxy?.retarget(server)
            // The link address script names the server; a new page takes the new one.
            if let window = self.window {
                let view = WKWebView(frame: .zero, configuration: self.configuration())
                view.navigationDelegate = self
                view.uiDelegate = self
                view.allowsBackForwardNavigationGestures = true
                view.allowsMagnification = true
                self.webView = view
                window.contentView = view
            }
            self.goHome()
        }
    }

    @objc private func togglePause() {
        Settings.storeEnabled.toggle()
        pauseItem.title = Settings.storeEnabled ? "Pause Photo Store" : "Resume Photo Store"
        proxy?.store?.setFilling(Settings.storeEnabled)
    }

    @objc private func setLimit() {
        let alert = NSAlert()
        alert.messageText = "Photo store size limit"
        alert.informativeText = "The most disk space, in gigabytes, the pictures kept on this Mac may take. Small pictures for a whole library of 200,000 take about 2 to 3 GB; the sharper ones about 10 GB more."
        let field = NSTextField(frame: NSRect(x: 0, y: 0, width: 120, height: 24))
        field.stringValue = String(Settings.storeLimitGB)
        alert.accessoryView = field
        alert.addButton(withTitle: "Save")
        alert.addButton(withTitle: "Cancel")
        alert.window.initialFirstResponder = field
        if alert.runModal() == .alertFirstButtonReturn, let gb = Int(field.stringValue.trimmingCharacters(in: .whitespaces)), gb > 0 {
            Settings.storeLimitGB = min(gb, Int.max >> 30)
            ThumbStore.enforceLimit()
        }
    }

    @objc private func emptyStore() {
        let alert = NSAlert()
        alert.messageText = "Empty the photo store?"
        alert.informativeText = "The pictures kept on this Mac are removed. Nothing on the Ninaivu server changes; the store fills again in the background."
        alert.addButton(withTitle: "Empty")
        alert.addButton(withTitle: "Cancel")
        guard alert.runModal() == .alertFirstButtonReturn, let server = Settings.serverURL else { return }
        proxy?.store?.stop()
        do { try ThumbStore.emptyAll() }
        catch {
            proxy?.retarget(server)
            storeStatus.title = "Could not empty the photo store: " + error.localizedDescription
            return
        }
        proxy?.retarget(server)
        storeStatus.title = "Photo store: emptied, fills again as you browse"
    }

    // MARK: - Asking

    private func askForServer(first: Bool) -> URL? {
        let alert = NSAlert()
        alert.messageText = first ? "Where is your Ninaivu?" : "Change server"
        alert.informativeText = "The family app's address, as you would type it in a browser: for example 192.168.1.20, https://studio.local or https://studio.tail1234.ts.net. Typed without http:// or https://, the Viewer tries both."
        let field = NSTextField(frame: NSRect(x: 0, y: 0, width: 320, height: 24))
        field.placeholderString = "http://192.168.1.20"
        field.stringValue = Settings.serverURL?.absoluteString ?? ""
        alert.accessoryView = field
        alert.addButton(withTitle: first ? "Open" : "Change")
        alert.addButton(withTitle: first ? "Quit" : "Cancel")
        alert.window.initialFirstResponder = field
        NSApp.activate(ignoringOtherApps: true)
        while alert.runModal() == .alertFirstButtonReturn {
            if let url = Settings.normalised(field.stringValue) { return reachable(url, typed: field.stringValue) }
            alert.informativeText = "That is not an address Ninaivu Viewer can open. Type it as http://… or https://…"
        }
        return nil
    }

    /// The address as typed, or its HTTPS twin when only that answers: a
    /// server with HTTPS on answers plain HTTP on the same port with nothing
    /// at all, and "studio.local:3000" typed bare reads as http://.
    private func reachable(_ url: URL, typed: String) -> URL {
        guard url.scheme == "http", !typed.lowercased().hasPrefix("http://"),
              var parts = URLComponents(url: url, resolvingAgainstBaseURL: false) else { return url }
        parts.scheme = "https"
        guard let secure = parts.url else { return url }
        if answers(url) { return url }
        return answers(secure) ? secure : url
    }

    private func answers(_ url: URL) -> Bool {
        guard let probe = URL(string: url.absoluteString.trimmingCharacters(in: CharacterSet(charactersIn: "/")) + "/api/auth/state") else {
            return false
        }
        var request = URLRequest(url: probe, timeoutInterval: 5)
        request.httpShouldHandleCookies = false
        let done = DispatchSemaphore(value: 0)
        var ok = false
        URLSession.shared.dataTask(with: request) { _, response, _ in
            ok = response is HTTPURLResponse
            done.signal()
        }.resume()
        _ = done.wait(timeout: .now() + 6)
        return ok
    }

    private func fail(_ text: String) {
        let alert = NSAlert()
        alert.messageText = text
        alert.runModal()
        NSApp.terminate(nil)
    }

    // MARK: - Navigation

    private func isOurs(_ url: URL?) -> Bool {
        guard let url, let proxy else { return false }
        return url.scheme == "about" || url.scheme == "blob" || url.scheme == "data"
            || (url.host == "127.0.0.1" || url.host == "localhost") && url.port.map(UInt16.init) == proxy.port
    }

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        if action.shouldPerformDownload { decisionHandler(.download); return }
        if isOurs(action.request.url) || action.targetFrame?.isMainFrame == false {
            decisionHandler(.allow)
            return
        }
        // Anywhere else (a map, a help page) opens in the browser.
        if let url = action.request.url { NSWorkspace.shared.open(url) }
        decisionHandler(.cancel)
    }

    func webView(_ webView: WKWebView, decidePolicyFor response: WKNavigationResponse,
                 decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
        let attachment = ((response.response as? HTTPURLResponse)?.value(forHTTPHeaderField: "Content-Disposition") ?? "")
            .lowercased().hasPrefix("attachment")
        decisionHandler(attachment || !response.canShowMIMEType ? .download : .allow)
    }

    func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) {
        download.delegate = self
    }

    func webView(_ webView: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload) {
        download.delegate = self
    }

    func download(_ download: WKDownload, decideDestinationUsing response: URLResponse, suggestedFilename: String,
                  completionHandler: @escaping (URL?) -> Void) {
        let folder = FileManager.default.urls(for: .downloadsDirectory, in: .userDomainMask)[0]
        let name = suggestedFilename.isEmpty ? "Ninaivu download" : suggestedFilename
        var target = folder.appendingPathComponent(name)
        let stem = target.deletingPathExtension().lastPathComponent, ext = target.pathExtension
        var n = 2
        while FileManager.default.fileExists(atPath: target.path) {
            target = folder.appendingPathComponent(ext.isEmpty ? "\(stem) \(n)" : "\(stem) \(n).\(ext)")
            n += 1
        }
        completionHandler(target)
    }

    func downloadDidFinish(_ download: WKDownload) {
        NSWorkspace.shared.activateFileViewerSelecting([FileManager.default.urls(for: .downloadsDirectory, in: .userDomainMask)[0]])
    }

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        webView.reload()
    }

    // MARK: - Page dialogs, file choosers and new windows

    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration,
                 for action: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        guard isOurs(action.request.url) else {
            if let url = action.request.url { NSWorkspace.shared.open(url) }
            return nil
        }
        let view = WKWebView(frame: .zero, configuration: configuration)
        view.navigationDelegate = self
        view.uiDelegate = self
        let extra = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1100, height: 760),
                             styleMask: [.titled, .closable, .miniaturizable, .resizable], backing: .buffered, defer: false)
        extra.contentView = view
        extra.isReleasedWhenClosed = false
        extra.title = "Ninaivu"
        extra.center()
        extra.makeKeyAndOrderFront(nil)
        extraWindows.append(extra)
        return view
    }

    func webViewDidClose(_ webView: WKWebView) {
        extraWindows.removeAll { window in
            guard window.contentView === webView else { return false }
            window.close()
            return true
        }
    }

    func webView(_ webView: WKWebView, runJavaScriptAlertPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping () -> Void) {
        let alert = NSAlert()
        alert.messageText = message
        alert.runModal()
        completionHandler()
    }

    func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (Bool) -> Void) {
        let alert = NSAlert()
        alert.messageText = message
        alert.addButton(withTitle: "OK")
        alert.addButton(withTitle: "Cancel")
        completionHandler(alert.runModal() == .alertFirstButtonReturn)
    }

    func webView(_ webView: WKWebView, runJavaScriptTextInputPanelWithPrompt prompt: String, defaultText: String?,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (String?) -> Void) {
        let alert = NSAlert()
        alert.messageText = prompt
        let field = NSTextField(frame: NSRect(x: 0, y: 0, width: 300, height: 24))
        field.stringValue = defaultText ?? ""
        alert.accessoryView = field
        alert.addButton(withTitle: "OK")
        alert.addButton(withTitle: "Cancel")
        completionHandler(alert.runModal() == .alertFirstButtonReturn ? field.stringValue : nil)
    }

    func webView(_ webView: WKWebView, runOpenPanelWith parameters: WKOpenPanelParameters,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping ([URL]?) -> Void) {
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = parameters.allowsMultipleSelection
        panel.canChooseDirectories = parameters.allowsDirectories
        panel.canChooseFiles = true
        panel.begin { completionHandler($0 == .OK ? panel.urls : nil) }
    }

    @available(macOS 12.0, *)
    func webView(_ webView: WKWebView, requestMediaCapturePermissionFor origin: WKSecurityOrigin,
                 initiatedByFrame frame: WKFrameInfo, type: WKMediaCaptureType,
                 decisionHandler: @escaping (WKPermissionDecision) -> Void) {
        // Voice stories record from the microphone (static/js/stories.js);
        // macOS asks the person itself the first time.
        decisionHandler(type == .microphone ? .grant : .prompt)
    }
}

private extension NSMenu {
    func addItem(submenu: NSMenu, title: String) {
        let item = NSMenuItem(title: title, action: nil, keyEquivalent: "")
        item.submenu = submenu
        addItem(item)
    }
}

private func jsString(_ text: String) -> String {
    let data = (try? JSONSerialization.data(withJSONObject: [text])) ?? Data("[\"\"]".utf8)
    let array = String(decoding: data, as: UTF8.self)
    return String(array.dropFirst().dropLast())
}
