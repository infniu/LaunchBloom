import Cocoa
import WebKit
import CoreServices
import Carbon
import Darwin

// MARK: - Paths and data migration
//
// Resources are read-only inside the app bundle. User data always lives in
// ~/Library/Application Support/LaunchBloom. Legacy LaunchDeck/LaunchPanel
// directories are migrated conservatively: move when possible, otherwise
// copy only missing files and leave the legacy directory untouched.
enum Paths {
    static let resources: String =
        Bundle.main.resourcePath ?? FileManager.default.currentDirectoryPath

    private static let preparedData: (path: String, warning: String?) =
        prepareDataDirectory()

    static var data: String { preparedData.path }
    static var migrationWarning: String? { preparedData.warning }

    private static func isEffectivelyEmptyDirectory(_ path: String) -> Bool {
        guard let names = try? FileManager.default.contentsOfDirectory(atPath: path) else {
            return false
        }
        return names.allSatisfy { $0 == ".DS_Store" }
    }

    private static func copyMissingFiles(from source: String, to destination: String) throws {
        let fm = FileManager.default
        try fm.createDirectory(atPath: destination, withIntermediateDirectories: true)
        for name in try fm.contentsOfDirectory(atPath: source) {
            if name == ".DS_Store" { continue }
            let src = (source as NSString).appendingPathComponent(name)
            let dst = (destination as NSString).appendingPathComponent(name)
            var isDirectory: ObjCBool = false
            guard fm.fileExists(atPath: src, isDirectory: &isDirectory) else { continue }
            if isDirectory.boolValue {
                var dstIsDirectory: ObjCBool = false
                if fm.fileExists(atPath: dst, isDirectory: &dstIsDirectory),
                   !dstIsDirectory.boolValue {
                    continue
                }
                try copyMissingFiles(from: src, to: dst)
            } else if !fm.fileExists(atPath: dst) {
                try fm.copyItem(atPath: src, toPath: dst)
            }
        }
    }

    private static func prepareDataDirectory() -> (path: String, warning: String?) {
        let fm = FileManager.default
        let appSupport = NSHomeDirectory() + "/Library/Application Support"
        let base = appSupport + "/LaunchBloom"
        let legacyDirectories = [
            appSupport + "/LaunchDeck",
            appSupport + "/LaunchPanel"
        ]
        var warnings: [String] = []

        do {
            try fm.createDirectory(atPath: appSupport, withIntermediateDirectories: true)
        } catch {
            warnings.append("无法创建 Application Support 目录：\(error.localizedDescription)")
        }

        var remainingLegacy: [String] = []
        for legacy in legacyDirectories where fm.fileExists(atPath: legacy) {
            var baseIsDirectory: ObjCBool = false
            let baseExists = fm.fileExists(atPath: base, isDirectory: &baseIsDirectory)

            if !baseExists {
                do {
                    try fm.moveItem(atPath: legacy, toPath: base)
                    continue
                } catch {
                    warnings.append("无法移动旧数据目录 \(legacy)：\(error.localizedDescription)")
                    remainingLegacy.append(legacy)
                    continue
                }
            }

            if baseIsDirectory.boolValue && isEffectivelyEmptyDirectory(base) {
                do {
                    try fm.removeItem(atPath: base)
                    try fm.moveItem(atPath: legacy, toPath: base)
                    continue
                } catch {
                    warnings.append("无法用旧数据目录替换空的 LaunchBloom 目录：\(error.localizedDescription)")
                    remainingLegacy.append(legacy)
                    continue
                }
            }

            remainingLegacy.append(legacy)
        }

        do {
            try fm.createDirectory(atPath: base, withIntermediateDirectories: true)
        } catch {
            warnings.append("无法创建 LaunchBloom 数据目录：\(error.localizedDescription)")
        }

        // If both new and legacy data exist, only fill in missing files.
        // Never overwrite new data and never delete a legacy directory here.
        for legacy in remainingLegacy {
            do {
                try copyMissingFiles(from: legacy, to: base)
            } catch {
                warnings.append("合并旧数据目录 \(legacy) 时出错：\(error.localizedDescription)")
            }
        }

        return (base, warnings.isEmpty ? nil : warnings.joined(separator: "\n"))
    }
}

// MARK: - Panel window

class PanelWindow: NSWindow {
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { true }
}

// The web header reports whether the pointer is over a non-control area.
// Native code additionally verifies that the click is physically in the
// top header region, so a stale drag:1 cannot turn arbitrary clicks into
// window drags.
class DeckWebView: WKWebView {
    var dragZone = false
    // 最近一次 drag:0（可点击区）上报时间：刚离开控件/进入 logo 的极短窗口内不做窗口拖拽，
    // 避免消息在途的竞态吞掉 logo 四击手势
    var lastDragZero: TimeInterval = 0
    private let headerHeight: CGFloat = 72

    // 只管理自己的 tracking area，绝不能清掉 WebKit 内部的 tracking area——
    // 否则页面收不到 mousemove/悬停事件（走马灯悬停触发、自绘提示全部失效）。
    private var hoverArea: NSTrackingArea?

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        if let a = hoverArea { removeTrackingArea(a) }
        let a = NSTrackingArea(
            rect: bounds,
            options: [.mouseEnteredAndExited, .mouseMoved, .activeAlways, .inVisibleRect],
            owner: self,
            userInfo: nil
        )
        addTrackingArea(a)
        hoverArea = a
    }

    override func mouseExited(with event: NSEvent) {
        dragZone = false
        super.mouseExited(with: event)
    }

    override func mouseDown(with event: NSEvent) {
        let point = convert(event.locationInWindow, from: nil)
        let inHeader = isFlipped
            ? point.y >= 0 && point.y <= headerHeight
            : point.y >= bounds.height - headerHeight && point.y <= bounds.height
        if dragZone && inHeader, let window = window {
            if ProcessInfo.processInfo.systemUptime - lastDragZero < 0.12 {
                super.mouseDown(with: event)   // 刚从可点击区移过来，放行为点击
                return
            }
            window.performDrag(with: event)
            return
        }
        super.mouseDown(with: event)
    }
}

// MARK: - Application folder watcher (FSEvents)

final class AppFolderWatcher {
    private var stream: FSEventStreamRef?
    private var pending: DispatchWorkItem?
    private let onChange: () -> Void

    init(onChange: @escaping () -> Void) { self.onChange = onChange }

    func start() {
        stop()
        let dirs = ["/Applications", "/Applications/Utilities",
                    NSHomeDirectory() + "/Applications"]
            .filter { FileManager.default.fileExists(atPath: $0) }
        guard !dirs.isEmpty else { return }

        var ctx = FSEventStreamContext(version: 0,
                                       info: Unmanaged.passUnretained(self).toOpaque(),
                                       retain: nil, release: nil, copyDescription: nil)
        let flags = FSEventStreamCreateFlags(
            kFSEventStreamCreateFlagUseCFTypes | kFSEventStreamCreateFlagWatchRoot)
        let callback: FSEventStreamCallback = { _, info, _, _, _, _ in
            guard let info else { return }
            Unmanaged<AppFolderWatcher>.fromOpaque(info).takeUnretainedValue().schedule()
        }
        guard let s = FSEventStreamCreate(
                kCFAllocatorDefault, callback, &ctx, dirs as CFArray,
                FSEventStreamEventId(kFSEventStreamEventIdSinceNow),
                1.0, flags) else { return }
        FSEventStreamSetDispatchQueue(s, .main)
        guard FSEventStreamStart(s) else {
            FSEventStreamInvalidate(s)
            FSEventStreamRelease(s)
            return
        }
        stream = s
    }

    private func schedule() {
        pending?.cancel()
        let work = DispatchWorkItem { [weak self] in self?.onChange() }
        pending = work
        DispatchQueue.main.asyncAfter(deadline: .now() + 1.5, execute: work)
    }

    func stop() {
        pending?.cancel()
        pending = nil
        if let s = stream {
            FSEventStreamStop(s)
            FSEventStreamInvalidate(s)
            FSEventStreamRelease(s)
        }
        stream = nil
    }

    deinit { stop() }
}

// MARK: - App delegate

class AppDelegate: NSObject, NSApplicationDelegate, WKScriptMessageHandler,
                   WKNavigationDelegate, NSWindowDelegate {
    var window: PanelWindow!
    var webView: DeckWebView!
    var watcher: AppFolderWatcher!

    private var lastHot: TimeInterval = 0
    private var hotMonitor: Any?          // 其他 App 前台时的鼠标移动
    private var hotLocalMonitor: Any?     // 本 App 前台时的鼠标移动（面板显示后仍需响应热区）
    private var hotInside = false
    private var hotFlags: NSEvent.ModifierFlags = .shift
    private var hotCorner = "top-left"
    private var hotEnabled = true

    // Local server state. The token is generated per app launch and is only
    // passed to our own child process and native API requests.
    private let serverToken = UUID().uuidString
    private var serverProcess: Process?
    private var serverLogHandle: FileHandle?
    private var selectedPort: Int?
    private var serverReady = false
    private var isStartingServer = false
    private var serverGeneration = 0
    private var restartAttempts = 0
    private let maxRestartAttempts = 3
    private var restartWork: DispatchWorkItem?
    private var intentionalServerStop = false
    private var isTerminating = false

    private var isRescanning = false
    private var pageRetryCount = 0
    private var pageRetryScheduled = false
    private var shownAlertKeys = Set<String>()
    private var toggleMenuItem: NSMenuItem?

    func applicationDidFinishLaunching(_ notification: Notification) {
        buildMainMenu()
        buildPanel()
        applySettings(loadSettings())

        watcher = AppFolderWatcher { [weak self] in self?.lightRescan() }
        watcher.start()

        showPanel()
        startServer()

        NotificationCenter.default.addObserver(
            self, selector: #selector(appResigned),
            name: NSApplication.didResignActiveNotification, object: nil)

        DistributedNotificationCenter.default().addObserver(
            forName: NSNotification.Name("AppleInterfaceThemeChangedNotification"),
            object: nil, queue: .main) { [weak self] _ in
                self?.handleThemeChanged()
            }

        if let warning = Paths.migrationWarning {
            showAlert(title: "旧数据迁移未完全成功",
                      message: warning + "\n\n旧目录没有被删除，请检查 Application Support 中的 LaunchBloom、LaunchDeck 和 LaunchPanel。",
                      onceKey: "migration-warning")
        }
    }

    func applicationWillTerminate(_ notification: Notification) {
        isTerminating = true
        intentionalServerStop = true
        restartWork?.cancel()
        watcher?.stop()
        if let monitor = hotMonitor {
            NSEvent.removeMonitor(monitor)
            hotMonitor = nil
        }
        if let monitor = hotLocalMonitor {
            NSEvent.removeMonitor(monitor)
            hotLocalMonitor = nil
        }
        if let ref = hotKeyRef {
            UnregisterEventHotKey(ref)
            hotKeyRef = nil
        }
        webView?.dragZone = false
        lockSecretGroup()
        stopServerProcess(waitBriefly: true)
    }

    // MARK: Panel visibility

    @objc func showPanel() {
        guard let window = window else { return }
        repositionToMouseScreen(window)
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    /// 多屏：把面板居中到鼠标所在屏幕（找不到则用当前屏）
    private func repositionToMouseScreen(_ window: NSWindow) {
        let mouse = NSEvent.mouseLocation
        let screen = NSScreen.screens.first(where: { NSMouseInRect(mouse, $0.frame, false) })
            ?? window.screen ?? NSScreen.main
        guard let s = screen else { return }
        let vf = s.visibleFrame
        let f = window.frame
        let w = min(f.width, vf.width * 0.94)
        let h = min(f.height, vf.height * 0.94)
        let origin = NSPoint(x: vf.midX - w / 2, y: vf.midY - h / 2)
        window.setFrame(NSRect(origin: origin, size: NSSize(width: w, height: h)), display: false)
    }

    @objc func hidePanel() {
        webView?.dragZone = false
        lockSecretGroup()
        window?.orderOut(nil)
    }

    @objc func togglePanel() {
        if window?.isVisible == true {
            hidePanel()
        } else {
            showPanel()
        }
    }

    @objc private func appResigned() {
        hidePanel()
    }

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        hidePanel()
        return false
    }

    func applicationShouldHandleReopen(_ sender: NSApplication,
                                       hasVisibleWindows flag: Bool) -> Bool {
        showPanel()
        return true
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        false
    }

    private func lockSecretGroup() {
        webView?.evaluateJavaScript(
            "if(window.launchpadLockSecret){window.launchpadLockSecret();}" +
            "else if(window.launchpadHideSecret){window.launchpadHideSecret();}",
            completionHandler: nil)
    }

    private func handleThemeChanged() {
        webView?.dragZone = false
        lockSecretGroup()
        webView?.evaluateJavaScript(
            "if(window.launchpadThemeChanged){window.launchpadThemeChanged();}",
            completionHandler: nil)
    }

    // MARK: Global hotkey

    private var hotKeyRef: EventHotKeyRef?
    private var hotkeyHandlerInstalled = false

    private func installHotkeyHandler() -> Bool {
        if hotkeyHandlerInstalled { return true }
        let callback: EventHandlerUPP = { _, _, _ in
            DispatchQueue.main.async {
                (NSApp.delegate as? AppDelegate)?.togglePanel()
            }
            return noErr
        }
        var spec = EventTypeSpec(eventClass: OSType(kEventClassKeyboard),
                                 eventKind: UInt32(kEventHotKeyPressed))
        let status = InstallEventHandler(
            GetApplicationEventTarget(), callback, 1, &spec, nil, nil)
        hotkeyHandlerInstalled = status == noErr
        return hotkeyHandlerInstalled
    }

    private func applyGlobalHotkey(_ settings: [String: Any]) {
        if let ref = hotKeyRef {
            UnregisterEventHotKey(ref)
            hotKeyRef = nil
        }

        let enabled = settings["globalHotkeyEnabled"] as? Bool ?? true
        let keyName = (settings["globalKey"] as? String)?.lowercased() ?? "l"
        let modifierNames = settings["globalModifiers"] as? [String]
            ?? ["command", "option"]
        updateToggleMenuTitle(enabled: enabled,
                              keyName: keyName,
                              modifierNames: modifierNames)
        guard enabled else { return }

        guard installHotkeyHandler() else {
            showAlert(title: "全局快捷键不可用",
                      message: "无法安装全局快捷键处理器。你仍可用热区或 Dock 图标唤出面板。",
                      onceKey: "hotkey-handler")
            return
        }

        guard let key = carbonKeyCode(keyName) else {
            showAlert(title: "全局快捷键设置无效",
                      message: "主键“\(keyName)”不受支持，请在设置中重新选择。",
                      onceKey: "hotkey-invalid-key-\(keyName)")
            return
        }

        var mask: UInt32 = 0
        for modifier in modifierNames {
            switch modifier {
            case "command": mask |= UInt32(cmdKey)
            case "option": mask |= UInt32(optionKey)
            case "control": mask |= UInt32(controlKey)
            case "shift": mask |= UInt32(shiftKey)
            default: break
            }
        }
        guard mask != 0 else {
            showAlert(title: "全局快捷键设置无效",
                      message: "全局快捷键至少需要一个修饰键，请在设置中重新选择。",
                      onceKey: "hotkey-no-modifier-\(keyName)")
            return
        }

        let hotKeyID = EventHotKeyID(signature: OSType(0x4C42484B), id: 1) // LBHK
        var ref: EventHotKeyRef?
        let status = RegisterEventHotKey(
            key, mask, hotKeyID, GetApplicationEventTarget(), 0, &ref)
        if status == noErr, let ref = ref {
            hotKeyRef = ref
        } else {
            let combo = hotkeyDisplayName(keyName: keyName, modifierNames: modifierNames)
            showAlert(title: "全局快捷键注册失败",
                      message: "\(combo) 可能已被其他应用占用。请在设置中换一个组合；热区和 Dock 图标仍可唤出面板。",
                      onceKey: "hotkey-register-\(combo)-\(status)")
        }
    }

    private func hotkeyDisplayName(keyName: String, modifierNames: [String]) -> String {
        var result = ""
        if modifierNames.contains("control") { result += "⌃" }
        if modifierNames.contains("option") { result += "⌥" }
        if modifierNames.contains("shift") { result += "⇧" }
        if modifierNames.contains("command") { result += "⌘" }
        if keyName == " " {
            result += "Space"
        } else if keyName == "return" {
            result += "↩"
        } else if keyName == "tab" {
            result += "⇥"
        } else if keyName == "escape" {
            result += "⎋"
        } else {
            result += keyName.uppercased()
        }
        return result
    }

    private func updateToggleMenuTitle(enabled: Bool, keyName: String,
                                       modifierNames: [String]) {
        // Deliberately no menu keyEquivalent: Carbon owns the shortcut, so
        // the same key press cannot toggle the panel twice while foregrounded.
        if enabled {
            let combo = hotkeyDisplayName(keyName: keyName, modifierNames: modifierNames)
            toggleMenuItem?.title = "显示 / 隐藏发射台（\(combo)）"
        } else {
            toggleMenuItem?.title = "显示 / 隐藏发射台"
        }
    }

    private func carbonKeyCode(_ name: String?) -> UInt32? {
        let map: [String: UInt32] = [
            "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7,
            "c": 8, "v": 9, "b": 11, "q": 12, "w": 13, "e": 14, "r": 15,
            "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21, "6": 22,
            "5": 23, "9": 25, "7": 26, "8": 28, "0": 29, "o": 31, "u": 32,
            "i": 34, "p": 35, "l": 37, "j": 38, "k": 40, "n": 45, "m": 46,
            " ": 49, "/": 44, ",": 43, ".": 47, ";": 41, "'": 39, "-": 27,
            "=": 24, "return": 36, "tab": 48, "escape": 53,
            "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97,
            "f7": 98, "f8": 100, "f9": 101, "f10": 109, "f11": 103, "f12": 111
        ]
        return name.flatMap { map[$0] }
    }

    // MARK: Settings

    private func loadSettings() -> [String: Any] {
        let path = (Paths.data as NSString).appendingPathComponent("settings.json")
        guard let data = try? Data(contentsOf: URL(fileURLWithPath: path)),
              let object = try? JSONSerialization.jsonObject(with: data),
              let settings = object as? [String: Any] else {
            return [:]
        }
        return settings
    }

    private func applySettings(_ settings: [String: Any]) {
        applyGlobalHotkey(settings)

        if let monitor = hotMonitor {
            NSEvent.removeMonitor(monitor)
            hotMonitor = nil
        }
        if let monitor = hotLocalMonitor {
            NSEvent.removeMonitor(monitor)
            hotLocalMonitor = nil
        }
        hotEnabled = settings["hotkeyEnabled"] as? Bool ?? true
        let modifier = (settings["hotkeyModifiers"] as? [String])?.first ?? "shift"
        hotFlags = hotModifier(modifier)
        hotCorner = settings["hotkeyCorner"] as? String ?? "top-left"
        guard hotEnabled else { return }

        // 全局 monitor：本 App 不在前台时的鼠标移动
        hotMonitor = NSEvent.addGlobalMonitorForEvents(matching: [.mouseMoved]) {
            [weak self] _ in
            self?.handleHotCorner(at: NSEvent.mouseLocation, flags: NSEvent.modifierFlags)
        }
        // 本地 monitor：面板已显示（本 App 前台）时仍响应热区，实现「再次进入热区即隐藏」
        hotLocalMonitor = NSEvent.addLocalMonitorForEvents(matching: [.mouseMoved]) {
            [weak self] event in
            self?.handleHotCorner(at: NSEvent.mouseLocation, flags: event.modifierFlags)
            return event
        }
    }

    /// 热区命中处理：进入角落时 toggle（第一次显示、离开后再次进入隐藏）。
    private func handleHotCorner(at location: NSPoint, flags: NSEvent.ModifierFlags) {
        guard hotEnabled else { return }
        let size: CGFloat = 12
        let screen = NSScreen.screens.first(where: { NSMouseInRect(location, $0.frame, false) })
        let inCorner: Bool
        if let frame = screen?.frame {
            switch hotCorner {
            case "top-right":
                inCorner = location.x >= frame.maxX - size && location.y >= frame.maxY - size
            case "bottom-left":
                inCorner = location.x <= frame.minX + size && location.y <= frame.minY + size
            case "bottom-right":
                inCorner = location.x >= frame.maxX - size && location.y <= frame.minY + size
            default:
                inCorner = location.x <= frame.minX + size && location.y >= frame.maxY - size
            }
        } else {
            inCorner = false
        }

        if inCorner {
            guard !hotInside, !hotFlags.isEmpty, flags.contains(hotFlags) else { return }
            let now = ProcessInfo.processInfo.systemUptime
            guard now - lastHot > 0.8 else { return }
            hotInside = true
            lastHot = now
            DispatchQueue.main.async { self.togglePanel() }
        } else {
            hotInside = false
        }
    }

    private func hotModifier(_ name: String) -> NSEvent.ModifierFlags {
        switch name {
        case "shift": return .shift
        case "control": return .control
        case "option": return .option
        case "command": return .command
        case "function": return .function
        default: return .shift
        }
    }

    // MARK: Local server lifecycle

    private func startServer() {
        guard !isTerminating, !isStartingServer else { return }
        if serverReady, serverProcess?.isRunning == true { return }

        restartWork?.cancel()
        restartWork = nil
        intentionalServerStop = false
        isStartingServer = true
        serverReady = false

        var ports = Array(8778...8787)
        if let selectedPort = selectedPort, ports.contains(selectedPort) {
            ports.removeAll { $0 == selectedPort }
            ports.insert(selectedPort, at: 0)
        }
        tryServerCandidate(ports: ports, index: 0)
    }

    private func tryServerCandidate(ports: [Int], index: Int) {
        guard !isTerminating else {
            isStartingServer = false
            return
        }
        guard index < ports.count else {
            isStartingServer = false
            serverReady = false
            showServerFailure(
                message: "8778–8787 端口均不可用，或本地服务启动后立即退出。请关闭占用端口的程序后重试。")
            return
        }

        let port = ports[index]
        serverGeneration += 1
        let generation = serverGeneration

        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        process.arguments = [
            (Paths.resources as NSString).appendingPathComponent("server.py")
        ]
        process.currentDirectoryURL = URL(fileURLWithPath: Paths.resources)

        var environment = ProcessInfo.processInfo.environment
        environment["LAUNCHPAD_DATA"] = Paths.data
        environment["LAUNCHPAD_PORT"] = String(port)
        environment["LAUNCHBLOOM_TOKEN"] = serverToken
        process.environment = environment

        let logPath = (Paths.data as NSString).appendingPathComponent("server.log")
        if !FileManager.default.fileExists(atPath: logPath) {
            FileManager.default.createFile(atPath: logPath, contents: nil)
        }
        if let handle = try? FileHandle(forWritingTo: URL(fileURLWithPath: logPath)) {
            _ = try? handle.seekToEnd()
            serverLogHandle = handle
            process.standardOutput = handle
            process.standardError = handle
        }

        process.terminationHandler = { [weak self] _ in
            DispatchQueue.main.async {
                self?.handleServerTermination(generation: generation)
            }
        }

        do {
            try process.run()
        } catch {
            isStartingServer = false
            serverReady = false
            showServerFailure(
                message: "无法启动 /usr/bin/python3：\(error.localizedDescription)。请确认已安装 Xcode Command Line Tools。")
            return
        }

        serverProcess = process
        pollServer(port: port, ports: ports, index: index,
                   generation: generation, process: process, attempt: 0)
    }

    private func pollServer(port: Int, ports: [Int], index: Int,
                            generation: Int, process: Process, attempt: Int) {
        guard generation == serverGeneration, isStartingServer, !isTerminating else {
            return
        }
        guard process.isRunning else {
            if serverProcess === process {
                serverProcess = nil
            }
            tryServerCandidate(ports: ports, index: index + 1)
            return
        }

        pingServer(port: port) { [weak self] success in
            guard let self = self else { return }
            guard generation == self.serverGeneration,
                  self.isStartingServer, !self.isTerminating else { return }

            if success {
                self.selectedPort = port
                self.serverReady = true
                self.isStartingServer = false
                self.restartAttempts = 0
                self.pageRetryCount = 0
                // settings.json may have been created by first-run setup.
                self.applySettings(self.loadSettings())
                self.loadPanel()
                return
            }

            if !process.isRunning {
                if self.serverProcess === process {
                    self.serverProcess = nil
                }
                self.tryServerCandidate(ports: ports, index: index + 1)
                return
            }

            // About 20 seconds. A bind failure exits quickly and moves to
            // the next port; a process that stays alive but never answers
            // is a real startup failure, not a reason to try every port.
            if attempt >= 40 {
                self.intentionalServerStop = true
                if process.isRunning {
                    process.terminate()
                }
                self.serverProcess = nil
                self.isStartingServer = false
                self.serverReady = false
                self.showServerFailure(
                    message: "本地服务已启动但长时间没有响应。请查看 \(Paths.data)/server.log 后重试。")
                return
            }

            DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { [weak self] in
                self?.pollServer(port: port, ports: ports, index: index,
                                 generation: generation, process: process,
                                 attempt: attempt + 1)
            }
        }
    }

    private func pingServer(port: Int, completion: @escaping (Bool) -> Void) {
        guard let url = URL(string: "http://127.0.0.1:\(port)/api/ping") else {
            completion(false)
            return
        }
        var request = URLRequest(url: url,
                                 cachePolicy: .reloadIgnoringLocalCacheData,
                                 timeoutInterval: 1)
        request.setValue(serverToken, forHTTPHeaderField: "X-LaunchBloom-Token")
        request.setValue("Bearer \(serverToken)", forHTTPHeaderField: "Authorization")

        URLSession.shared.dataTask(with: request) { data, response, _ in
            var success = false
            if let http = response as? HTTPURLResponse, http.statusCode == 200,
               let data = data,
               let object = try? JSONSerialization.jsonObject(with: data),
               let json = object as? [String: Any] {
                success = json["ok"] as? Bool == true
                    && json["app"] as? String == "LaunchBloom"
            }
            DispatchQueue.main.async { completion(success) }
        }.resume()
    }

    private func handleServerTermination(generation: Int) {
        guard generation == serverGeneration else { return }
        let wasReady = serverReady
        serverReady = false
        serverProcess = nil
        try? serverLogHandle?.close()
        serverLogHandle = nil

        if isTerminating || intentionalServerStop || isStartingServer {
            return
        }
        guard wasReady else { return }

        if restartAttempts < maxRestartAttempts {
            restartAttempts += 1
            let delay = pow(2.0, Double(restartAttempts - 1))
            notifyServerStatus("本地服务已退出，正在自动重试（\(restartAttempts)/\(maxRestartAttempts)）…")
            let work = DispatchWorkItem { [weak self] in
                guard let self = self, !self.isTerminating else { return }
                self.startServer()
            }
            restartWork = work
            DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: work)
        } else {
            showServerFailure(
                message: "本地服务多次异常退出，已停止自动重试。请查看 \(Paths.data)/server.log 后手动重试。")
        }
    }

    private func stopServerProcess(waitBriefly: Bool) {
        guard let process = serverProcess else { return }
        serverReady = false
        serverProcess = nil
        if process.isRunning {
            process.terminate()
            if waitBriefly {
                let deadline = Date().addingTimeInterval(1)
                while process.isRunning && Date() < deadline {
                    Thread.sleep(forTimeInterval: 0.05)
                }
                if process.isRunning {
                    kill(process.processIdentifier, SIGKILL)
                }
            }
        }
        try? serverLogHandle?.close()
        serverLogHandle = nil
    }

    private func notifyServerStatus(_ message: String) {
        let escaped = message
            .replacingOccurrences(of: "\\", with: "\\\\")
            .replacingOccurrences(of: "'", with: "\\'")
        webView?.evaluateJavaScript(
            "if(window.launchpadServerStatus){window.launchpadServerStatus('\(escaped)');}",
            completionHandler: nil)
    }

    private func showServerFailure(message: String) {
        showStatusPage(title: "发射台服务启动失败", message: message, showRetry: true)
        showAlert(title: "发射台服务启动失败", message: message,
                  onceKey: "server-failure-\(message)")
    }

    @objc private func retryServer() {
        restartWork?.cancel()
        restartWork = nil
        restartAttempts = 0
        shownAlertKeys = shownAlertKeys.filter { !$0.hasPrefix("server-failure-") }
        if serverReady, serverProcess?.isRunning == true {
            loadPanel()
        } else {
            showStatusPage(title: "正在启动发射台…",
                           message: "正在启动本地服务，请稍候。",
                           showRetry: false)
            startServer()
        }
    }

    // MARK: Rescan APIs

    private func lightRescan() {
        if loadSettings()["autoRescan"] as? Bool == false { return }
        performRescan(path: "/api/rescan/light", full: false)
    }

    @objc private func fullRescan() {
        performRescan(path: "/api/rescan", full: true)
    }

    private func performRescan(path: String, full: Bool) {
        guard serverReady, let port = selectedPort,
              let url = URL(string: "http://127.0.0.1:\(port)\(path)") else {
            if full {
                showAlert(title: "本地服务尚未就绪",
                          message: "请等发射台服务启动完成后再刷新。",
                          onceKey: nil)
                retryServer()
            }
            return
        }
        guard !isRescanning else {
            if full {
                notifyServerStatus("正在刷新应用，请稍候…")
            }
            return
        }

        isRescanning = true
        var request = URLRequest(url: url,
                                 cachePolicy: .reloadIgnoringLocalCacheData,
                                 timeoutInterval: full ? 180 : 90)
        request.httpMethod = "POST"
        request.httpBody = Data("{}".utf8)
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue(serverToken, forHTTPHeaderField: "X-LaunchBloom-Token")
        request.setValue("Bearer \(serverToken)", forHTTPHeaderField: "Authorization")

        URLSession.shared.dataTask(with: request) { [weak self] data, response, error in
            var success = false
            var errorMessage = error?.localizedDescription
            if let http = response as? HTTPURLResponse, http.statusCode == 200,
               let data = data,
               let object = try? JSONSerialization.jsonObject(with: data),
               let json = object as? [String: Any] {
                success = json["ok"] as? Bool == true
                if !success {
                    errorMessage = json["error"] as? String
                }
            }
            DispatchQueue.main.async {
                guard let self = self else { return }
                self.isRescanning = false
                if success {
                    if full {
                        self.webView?.evaluateJavaScript(
                            "if(window.launchpadFullRefresh){window.launchpadFullRefresh();}" +
                            "else if(window.launchpadLightRefresh){window.launchpadLightRefresh();}" +
                            "else{location.reload();}",
                            completionHandler: nil)
                    } else {
                        self.webView?.evaluateJavaScript(
                            "if(window.launchpadLightRefresh){window.launchpadLightRefresh();}",
                            completionHandler: nil)
                    }
                } else if full {
                    self.showAlert(
                        title: "刷新应用失败",
                        message: errorMessage ?? "本地服务没有返回成功状态。",
                        onceKey: nil)
                } else {
                    self.notifyServerStatus("自动刷新应用失败，稍后会再次尝试。")
                }
            }
        }.resume()
    }

    // MARK: Panel construction and navigation

    private func buildPanel() {
        let visibleFrame = NSScreen.main?.visibleFrame
            ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        let width = visibleFrame.width * 2.0 / 3.0
        let height = visibleFrame.height * 2.0 / 3.0
        let frame = NSRect(x: visibleFrame.midX - width / 2,
                           y: visibleFrame.midY - height / 2,
                           width: width, height: height)

        let panel = PanelWindow(
            contentRect: frame,
            styleMask: [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView],
            backing: .buffered, defer: false)
        panel.title = "发射台"
        panel.titleVisibility = .hidden
        panel.titlebarAppearsTransparent = true
        panel.level = NSWindow.Level(
            rawValue: Int(CGWindowLevelForKey(.floatingWindow)) + 3)
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.isMovable = true
        panel.isMovableByWindowBackground = false
        panel.minSize = NSSize(width: 720, height: 420)
        panel.setFrame(frame, display: false)
        panel.setFrameAutosaveName("LaunchBloomMainWindowV1")
        panel.delegate = self

        let contentFrame = NSRect(origin: .zero, size: frame.size)
        let effect = NSVisualEffectView(frame: contentFrame)
        effect.material = .underWindowBackground
        effect.blendingMode = .behindWindow
        effect.state = .active
        effect.autoresizingMask = [.width, .height]

        let dim = NSView(frame: contentFrame)
        dim.wantsLayer = true
        dim.layer?.backgroundColor = NSColor.black.withAlphaComponent(0.18).cgColor
        dim.autoresizingMask = [.width, .height]

        let config = WKWebViewConfiguration()
        config.userContentController.add(self, name: "launchpad")
        let web = DeckWebView(frame: contentFrame, configuration: config)
        web.autoresizingMask = [.width, .height]
        web.underPageBackgroundColor = .clear
        web.navigationDelegate = self

        effect.addSubview(dim)
        effect.addSubview(web)
        panel.contentView = effect
        window = panel
        webView = web

        showStatusPage(title: "正在启动发射台…",
                       message: "正在启动本地服务，请稍候。",
                       showRetry: false)
    }

    private func loadPanel() {
        guard let port = selectedPort,
              let url = URL(string: "http://127.0.0.1:\(port)/") else { return }
        webView?.dragZone = false
        var request = URLRequest(url: url,
                                 cachePolicy: .reloadIgnoringLocalCacheData,
                                 timeoutInterval: 10)
        request.setValue(serverToken, forHTTPHeaderField: "X-LaunchBloom-Token")
        webView?.load(request)
    }

    private func escapedHTML(_ value: String) -> String {
        value
            .replacingOccurrences(of: "&", with: "&amp;")
            .replacingOccurrences(of: "<", with: "&lt;")
            .replacingOccurrences(of: ">", with: "&gt;")
            .replacingOccurrences(of: "\"", with: "&quot;")
    }

    private func showStatusPage(title: String, message: String, showRetry: Bool) {
        guard let webView = webView else { return }
        webView.dragZone = false
        let button = showRetry
            ? "<button onclick=\"window.webkit.messageHandlers.launchpad.postMessage('retryServer')\">重试</button>"
            : ""
        let html = """
        <!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
        <style>
        body{font-family:-apple-system,BlinkMacSystemFont,sans-serif;margin:0;
        min-height:100vh;display:flex;align-items:center;justify-content:center;
        background:transparent;color:#f5f5f7;text-align:center}
        main{max-width:560px;padding:32px}h1{font-size:24px}p{line-height:1.6;color:#d1d1d6}
        button{font-size:15px;padding:8px 22px;border:0;border-radius:8px;
        background:#0a84ff;color:white;cursor:pointer}
        </style></head><body><main>
        <h1>\(escapedHTML(title))</h1><p>\(escapedHTML(message))</p>\(button)
        </main></body></html>
        """
        webView.loadHTMLString(html, baseURL: nil)
    }

    func webView(_ webView: WKWebView,
                 didStartProvisionalNavigation navigation: WKNavigation!) {
        (webView as? DeckWebView)?.dragZone = false
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        (webView as? DeckWebView)?.dragZone = false
        if serverReady {
            pageRetryCount = 0
        }
    }

    func webView(_ webView: WKWebView,
                 didFail navigation: WKNavigation!, withError error: Error) {
        handleNavigationFailure(error)
    }

    func webView(_ webView: WKWebView,
                 didFailProvisionalNavigation navigation: WKNavigation!,
                 withError error: Error) {
        handleNavigationFailure(error)
    }

    private func handleNavigationFailure(_ error: Error) {
        webView?.dragZone = false
        guard serverReady, selectedPort != nil, !pageRetryScheduled else { return }
        guard pageRetryCount < 30 else {
            showStatusPage(
                title: "无法载入发射台",
                message: "本地页面多次载入失败：\(error.localizedDescription)",
                showRetry: true)
            return
        }
        pageRetryCount += 1
        pageRetryScheduled = true
        DispatchQueue.main.asyncAfter(deadline: .now() + 1) { [weak self] in
            guard let self = self else { return }
            self.pageRetryScheduled = false
            if self.serverReady {
                self.loadPanel()
            }
        }
    }

    // MARK: Web-to-native messages

    func userContentController(_ userContentController: WKUserContentController,
                               didReceive message: WKScriptMessage) {
        guard message.name == "launchpad",
              let command = message.body as? String else { return }

        if command == "settings" {
            applySettings(loadSettings())
        } else if command == "close" {
            hidePanel()
        } else if command == "retryServer" {
            retryServer()
        } else if command.hasPrefix("drag:") {
            webView?.dragZone = command == "drag:1"
            if command == "drag:0" { webView?.lastDragZero = ProcessInfo.processInfo.systemUptime }
        } else if command.hasPrefix("open:") {
            let value = String(command.dropFirst(5))
            guard let url = URL(string: value),
                  url.scheme?.lowercased() == "https",
                  url.host != nil else { return }
            NSWorkspace.shared.open(url)
        }
    }

    // MARK: Alerts

    private func showAlert(title: String, message: String, onceKey: String?) {
        DispatchQueue.main.async { [weak self] in
            guard let self = self, !self.isTerminating else { return }
            if let onceKey = onceKey {
                if self.shownAlertKeys.contains(onceKey) { return }
                self.shownAlertKeys.insert(onceKey)
            }
            let alert = NSAlert()
            alert.alertStyle = .warning
            alert.messageText = title
            alert.informativeText = message
            alert.addButton(withTitle: "好")
            if let window = self.window, window.isVisible {
                alert.beginSheetModal(for: window, completionHandler: nil)
            } else {
                NSApp.activate(ignoringOtherApps: true)
                alert.runModal()
            }
        }
    }

    // MARK: Menu

    private func buildMainMenu() {
        let mainMenu = NSMenu()

        let appMenuItem = NSMenuItem()
        let appMenu = NSMenu()
        appMenu.addItem(withTitle: "退出发射台",
                        action: #selector(NSApplication.terminate(_:)),
                        keyEquivalent: "q")
        appMenuItem.submenu = appMenu
        mainMenu.addItem(appMenuItem)

        let windowMenuItem = NSMenuItem()
        let windowMenu = NSMenu(title: "窗口")
        let toggle = windowMenu.addItem(
            withTitle: "显示 / 隐藏发射台",
            action: #selector(togglePanel), keyEquivalent: "")
        toggle.target = self
        toggleMenuItem = toggle
        let hide = windowMenu.addItem(
            withTitle: "隐藏发射台",
            action: #selector(hidePanel), keyEquivalent: "w")
        hide.target = self
        windowMenuItem.submenu = windowMenu
        mainMenu.addItem(windowMenuItem)

        let editMenuItem = NSMenuItem()
        let editMenu = NSMenu(title: "编辑")
        editMenu.addItem(withTitle: "撤销", action: Selector(("undo:")), keyEquivalent: "z")
        let redo = editMenu.addItem(withTitle: "重做", action: Selector(("redo:")), keyEquivalent: "z")
        redo.keyEquivalentModifierMask = [.command, .shift]
        editMenu.addItem(.separator())
        editMenu.addItem(withTitle: "剪切", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        editMenu.addItem(withTitle: "拷贝", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        editMenu.addItem(withTitle: "粘贴", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        editMenu.addItem(withTitle: "全选", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editMenuItem.submenu = editMenu
        mainMenu.addItem(editMenuItem)

        let viewMenuItem = NSMenuItem()
        let viewMenu = NSMenu(title: "显示")
        let find = viewMenu.addItem(withTitle: "搜索应用",
                                    action: #selector(findInPage), keyEquivalent: "f")
        find.target = self
        let reload = viewMenu.addItem(withTitle: "重新载入",
                                      action: #selector(reloadPage), keyEquivalent: "r")
        reload.target = self
        let full = viewMenu.addItem(withTitle: "完整刷新（含描述）",
                                    action: #selector(fullRescan), keyEquivalent: "")
        full.target = self
        viewMenuItem.submenu = viewMenu
        mainMenu.addItem(viewMenuItem)

        NSApp.mainMenu = mainMenu
    }

    @objc private func findInPage() {
        webView?.evaluateJavaScript(
            "const q=document.querySelector('#q'); if(q){q.focus(); q.select();}",
            completionHandler: nil)
    }

    @objc private func reloadPage() {
        if serverReady {
            pageRetryCount = 0
            loadPanel()
        } else {
            retryServer()
        }
    }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.regular)
app.run()
