import Cocoa
import ProExtensionHost

private func debugFileLog(_ msg: String) {
    let url = URL(fileURLWithPath: NSTemporaryDirectory()).appendingPathComponent("ext_debug.log")
    let line = "\(Date()): \(msg)\n"
    if let data = line.data(using: .utf8) {
        if FileManager.default.fileExists(atPath: url.path),
           let fh = try? FileHandle(forWritingTo: url) {
            fh.seekToEndOfFile()
            fh.write(data)
            fh.closeFile()
        } else {
            try? data.write(to: url)
        }
    }
}

private enum DragTypes {
    static let fcpXML = NSPasteboard.PasteboardType("com.apple.finalcutpro.xml")
    static let fcpXMLD = NSPasteboard.PasteboardType("com.apple.finalcutpro.xmld")
    static let fcpXMLv14 = NSPasteboard.PasteboardType("com.apple.finalcutpro.xml.v1-14")
    static let fcpXMLv13 = NSPasteboard.PasteboardType("com.apple.finalcutpro.xml.v1-13")
    static let fcpXMLv12 = NSPasteboard.PasteboardType("com.apple.finalcutpro.xml.v1-12")
    static let fcpXMLv11 = NSPasteboard.PasteboardType("com.apple.finalcutpro.xml.v1-11")
    static let fcpXMLv10 = NSPasteboard.PasteboardType("com.apple.finalcutpro.xml.v1-10")
    static let publicXML = NSPasteboard.PasteboardType("public.xml")
    static let fileURL = NSPasteboard.PasteboardType("public.file-url")
    static let plainText = NSPasteboard.PasteboardType("public.utf8-plain-text")

    static var all: [NSPasteboard.PasteboardType] {
        [fcpXML, fcpXMLD, fcpXMLv14, fcpXMLv13, fcpXMLv12, fcpXMLv11, fcpXMLv10, publicXML, fileURL, plainText]
    }
}

final class DropZoneView: NSView {
    var onDropFCPXML: ((String) -> Void)?
    var onDropFileURL: ((URL) -> Void)?
    private let label: NSTextField
    private var isHighlighted = false {
        didSet { needsDisplay = true }
    }

    override init(frame frameRect: NSRect) {
        label = NSTextField(wrappingLabelWithString: "把 Final Cut 專案或片段拖到這裡\n系統將自動辨識語音並顯示字幕預覽")
        super.init(frame: frameRect)
        wantsLayer = true
        label.alignment = .center
        label.font = .systemFont(ofSize: 13, weight: .medium)
        label.textColor = .secondaryLabelColor
        label.frame = NSRect(x: 12, y: (frameRect.height - 44) / 2, width: frameRect.width - 24, height: 44)
        label.autoresizingMask = [.width, .minYMargin, .maxYMargin]
        addSubview(label)
    }

    required init?(coder: NSCoder) { fatalError() }

    func enableDragAndDrop() {
        registerForDraggedTypes(DragTypes.all)
    }

    override func draw(_ dirtyRect: NSRect) {
        super.draw(dirtyRect)
        let path = NSBezierPath(roundedRect: bounds.insetBy(dx: 2, dy: 2), xRadius: 10, yRadius: 10)
        (isHighlighted ? NSColor.controlAccentColor.withAlphaComponent(0.22) : NSColor.quaternaryLabelColor.withAlphaComponent(0.12)).setFill()
        path.fill()
        let dash: [CGFloat] = [6, 4]
        path.setLineDash(dash, count: 2, phase: 0)
        path.lineWidth = 1.5
        (isHighlighted ? NSColor.controlAccentColor : NSColor.separatorColor).setStroke()
        path.stroke()
    }

    override func draggingEntered(_ sender: NSDraggingInfo) -> NSDragOperation {
        isHighlighted = true
        return .copy
    }

    override func draggingExited(_ sender: NSDraggingInfo?) {
        isHighlighted = false
    }

    private func extractXMLString(from pb: NSPasteboard) -> String? {
        let xmlTypes = [DragTypes.fcpXML, DragTypes.fcpXMLv14, DragTypes.fcpXMLv13, DragTypes.fcpXMLv12, DragTypes.fcpXMLv11, DragTypes.fcpXMLv10, DragTypes.publicXML, DragTypes.plainText]
        for t in xmlTypes {
            if let data = pb.data(forType: t),
               let s = String(data: data, encoding: .utf8), s.contains("<fcpxml") {
                return s
            }
            if let s = pb.string(forType: t), s.contains("<fcpxml") {
                return s
            }
        }
        if let urls = pb.readObjects(forClasses: [NSURL.self], options: nil) as? [URL], let first = urls.first {
            let ext = first.pathExtension.lowercased()
            if ext == "fcpxmld" {
                let infoURL = first.appendingPathComponent("Info.fcpxml")
                if let s = try? String(contentsOf: infoURL, encoding: .utf8), s.contains("<fcpxml") {
                    return s
                }
            } else if ext == "fcpxml" {
                if let s = try? String(contentsOf: first, encoding: .utf8), s.contains("<fcpxml") {
                    return s
                }
            }
        }
        return nil
    }

    override func performDragOperation(_ sender: NSDraggingInfo) -> Bool {
        isHighlighted = false
        let pb = sender.draggingPasteboard
        if let xmlStr = extractXMLString(from: pb) {
            onDropFCPXML?(xmlStr)
            return true
        }
        if let urls = pb.readObjects(forClasses: [NSURL.self], options: nil) as? [URL], let first = urls.first {
            onDropFileURL?(first)
            return true
        }
        return false
    }
}

struct SubtitleSegment {
    var start: Double
    var end: Double
    var text: String
}

final class DragOutSubtitleView: NSView, NSDraggingSource {
    var getFCPXMLForDrag: (() -> String?)?
    var isReady: Bool = false {
        didSet {
            label.stringValue = isReady ? "拖我到 FCP 時間軸開頭（不複製項目）" : "完成辨識後，可從這裡直接拖字幕軌到時間軸"
            label.textColor = isReady ? .white : .tertiaryLabelColor
            needsDisplay = true
        }
    }
    private let label: NSTextField
    private var mouseDownPoint: NSPoint?

    override init(frame frameRect: NSRect) {
        label = NSTextField(labelWithString: "完成辨識後，可從這裡直接拖字幕軌到時間軸")
        super.init(frame: frameRect)
        wantsLayer = true
        label.alignment = .center
        label.font = .systemFont(ofSize: 12.5, weight: .semibold)
        label.textColor = .tertiaryLabelColor
        label.frame = NSRect(x: 8, y: (frameRect.height - 18) / 2, width: frameRect.width - 16, height: 18)
        label.autoresizingMask = [.width, .minYMargin, .maxYMargin]
        addSubview(label)
    }

    required init?(coder: NSCoder) { fatalError() }

    override func draw(_ dirtyRect: NSRect) {
        super.draw(dirtyRect)
        let path = NSBezierPath(roundedRect: bounds.insetBy(dx: 1, dy: 1), xRadius: 7, yRadius: 7)
        if isReady {
            NSColor.controlAccentColor.setFill()
            path.fill()
        } else {
            NSColor.quaternaryLabelColor.withAlphaComponent(0.15).setFill()
            path.fill()
            NSColor.separatorColor.setStroke()
            path.lineWidth = 1
            path.stroke()
        }
    }

    func draggingSession(_ session: NSDraggingSession, sourceOperationMaskFor context: NSDraggingContext) -> NSDragOperation {
        return .copy
    }

    override func mouseDown(with event: NSEvent) {
        mouseDownPoint = convert(event.locationInWindow, from: nil)
    }

    override func mouseDragged(with event: NSEvent) {
        guard isReady, let xmlStr = getFCPXMLForDrag?(), let xmlData = xmlStr.data(using: .utf8) else { return }
        if let start = mouseDownPoint {
            let cur = convert(event.locationInWindow, from: nil)
            if hypot(cur.x - start.x, cur.y - start.y) < 4 { return }
        }
        mouseDownPoint = nil

        let pbItem = NSPasteboardItem()
        pbItem.setData(xmlData, forType: DragTypes.fcpXML)
        pbItem.setData(xmlData, forType: DragTypes.fcpXMLv14)
        pbItem.setData(xmlData, forType: DragTypes.publicXML)

        let dragItem = NSDraggingItem(pasteboardWriter: pbItem)
        let img = NSImage(size: bounds.size)
        img.lockFocus()
        NSColor.controlAccentColor.withAlphaComponent(0.85).setFill()
        NSBezierPath(roundedRect: bounds, xRadius: 7, yRadius: 7).fill()
        let attrs: [NSAttributedString.Key: Any] = [
            .foregroundColor: NSColor.white,
            .font: NSFont.systemFont(ofSize: 12, weight: .semibold),
        ]
        let txt = "字幕軌 (拖到時間軸 00:00)" as NSString
        txt.draw(at: NSPoint(x: 14, y: (bounds.height - 16) / 2), withAttributes: attrs)
        img.unlockFocus()

        dragItem.setDraggingFrame(bounds, contents: img)
        beginDraggingSession(with: [dragItem], event: event, source: self)
    }
}

@objc(AutoSubtitleViewController)
final class AutoSubtitleViewController: NSViewController, FCPXTimelineObserver {
    private var hostLabel: NSTextField!
    private var seqLabel: NSTextField!
    private var dropZone: DropZoneView!
    private var modelPopup: NSPopUpButton!
    private var retryButton: NSButton!
    private var pickButton: NSButton!
    private var spinner: NSProgressIndicator!
    private var previewTitleLabel: NSTextField!
    private var previewScrollView: NSScrollView!
    private var previewTextView: NSTextView!
    private var replaceCheckbox: NSButton!
    private var dragOutView: DragOutSubtitleView!
    private var cancelButton: NSButton!
    private var confirmButton: NSButton!
    private var statusLabel: NSTextField!

    private var currentJobId: String?
    private var currentProjectName: String = ""
    private var currentSegments: [SubtitleSegment] = []
    private var currentSubtitleOnlyXML: String?
    private var lastInputPayload: [String: Any]?
    private var currentTask: URLSessionDataTask?
    private var statusTimer: Timer?
    private var isBusy: Bool = false

    override var nibName: NSNib.Name? { return nil }

    override func loadView() {
        debugFileLog("V3 loadView start")
        let width: CGFloat = 560
        let height: CGFloat = 570
        let root = NSView(frame: NSRect(x: 0, y: 0, width: width, height: height))

        hostLabel = NSTextField(labelWithString: "Auto Subtitle — Final Cut Pro")
        hostLabel.font = .systemFont(ofSize: 15, weight: .bold)
        hostLabel.frame = NSRect(x: 16, y: height - 34, width: width - 32, height: 22)
        hostLabel.autoresizingMask = [.width, .minYMargin]
        root.addSubview(hostLabel)

        seqLabel = NSTextField(labelWithString: "讀取時間軸中...")
        seqLabel.font = .systemFont(ofSize: 12)
        seqLabel.textColor = .secondaryLabelColor
        seqLabel.frame = NSRect(x: 16, y: height - 54, width: width - 32, height: 18)
        seqLabel.autoresizingMask = [.width, .minYMargin]
        root.addSubview(seqLabel)

        dropZone = DropZoneView(frame: NSRect(x: 16, y: height - 146, width: width - 32, height: 84))
        dropZone.autoresizingMask = [.width, .minYMargin]
        dropZone.onDropFCPXML = { [weak self] xml in
            self?.requestPreview(payload: ["fcpxml": xml])
        }
        dropZone.onDropFileURL = { [weak self] url in
            self?.requestPreview(payload: ["file_path": url.path])
        }
        root.addSubview(dropZone)

        let modelTitle = NSTextField(labelWithString: "模型：")
        modelTitle.font = .systemFont(ofSize: 12)
        modelTitle.frame = NSRect(x: 16, y: height - 180, width: 44, height: 20)
        modelTitle.autoresizingMask = [.maxXMargin, .minYMargin]
        root.addSubview(modelTitle)

        modelPopup = NSPopUpButton(frame: NSRect(x: 60, y: height - 184, width: 215, height: 26), pullsDown: false)
        modelPopup.addItems(withTitles: [
            "small（快速・已就緒）",
            "small-accurate（繁中加強・已就緒）",
            "medium（首次需載 1.5GB）",
            "large-v3（首次需載 3.1GB）",
        ])
        modelPopup.autoresizingMask = [.maxXMargin, .minYMargin]
        root.addSubview(modelPopup)

        retryButton = NSButton(title: "換模型重試", target: self, action: #selector(retryModelClicked))
        retryButton.bezelStyle = .rounded
        retryButton.isEnabled = false
        retryButton.frame = NSRect(x: 282, y: height - 184, width: 98, height: 26)
        retryButton.autoresizingMask = [.maxXMargin, .minYMargin]
        root.addSubview(retryButton)

        pickButton = NSButton(title: "選擇本機檔案...", target: self, action: #selector(pickFileClicked))
        pickButton.bezelStyle = .rounded
        pickButton.frame = NSRect(x: 386, y: height - 184, width: 120, height: 26)
        pickButton.autoresizingMask = [.maxXMargin, .minYMargin]
        root.addSubview(pickButton)

        spinner = NSProgressIndicator(frame: NSRect(x: 514, y: height - 179, width: 16, height: 16))
        spinner.style = .spinning
        spinner.controlSize = .small
        spinner.isDisplayedWhenStopped = false
        spinner.autoresizingMask = [.maxXMargin, .minYMargin]
        root.addSubview(spinner)

        previewTitleLabel = NSTextField(labelWithString: "字幕預覽（可直接修改文字，不滿意可切換上方模型點「換模型重試」）：")
        previewTitleLabel.font = .systemFont(ofSize: 12, weight: .medium)
        previewTitleLabel.frame = NSRect(x: 16, y: height - 210, width: width - 32, height: 18)
        previewTitleLabel.autoresizingMask = [.width, .minYMargin]
        root.addSubview(previewTitleLabel)

        previewScrollView = NSScrollView(frame: NSRect(x: 16, y: 132, width: width - 32, height: height - 348))
        previewScrollView.hasVerticalScroller = true
        previewScrollView.borderType = .bezelBorder
        previewScrollView.autoresizingMask = [.width, .height]

        previewTextView = NSTextView(frame: NSRect(x: 0, y: 0, width: width - 48, height: height - 348))
        previewTextView.isEditable = true
        previewTextView.isRichText = false
        previewTextView.font = .monospacedSystemFont(ofSize: 12.5, weight: .regular)
        previewTextView.textContainerInset = NSSize(width: 6, height: 6)
        previewTextView.string = "（拖入專案後，辨識出的字幕與時間軸會顯示在這裡供你預覽與微調）"
        previewScrollView.documentView = previewTextView
        root.addSubview(previewScrollView)

        dragOutView = DragOutSubtitleView(frame: NSRect(x: 16, y: 92, width: width - 32, height: 32))
        dragOutView.autoresizingMask = [.width, .maxYMargin]
        dragOutView.getFCPXMLForDrag = { [weak self] in
            return self?.buildFreshSubtitleOnlyXMLSync()
        }
        root.addSubview(dragOutView)

        replaceCheckbox = NSButton(checkboxWithTitle: "匯入時提示替換原專案", target: nil, action: nil)
        replaceCheckbox.state = .on
        replaceCheckbox.font = .systemFont(ofSize: 12)
        replaceCheckbox.frame = NSRect(x: 16, y: 56, width: 220, height: 22)
        replaceCheckbox.autoresizingMask = [.maxXMargin, .maxYMargin]
        root.addSubview(replaceCheckbox)

        cancelButton = NSButton(title: "取消", target: self, action: #selector(cancelClicked))
        cancelButton.bezelStyle = .rounded
        cancelButton.keyEquivalent = "\u{1b}"
        cancelButton.isEnabled = false
        cancelButton.frame = NSRect(x: width - 266, y: 52, width: 92, height: 30)
        cancelButton.autoresizingMask = [.minXMargin, .maxYMargin]
        root.addSubview(cancelButton)

        confirmButton = NSButton(title: "確認並匯入專案", target: self, action: #selector(confirmApplyClicked))
        confirmButton.bezelStyle = .rounded
        confirmButton.keyEquivalent = "\r"
        confirmButton.isEnabled = false
        confirmButton.frame = NSRect(x: width - 166, y: 52, width: 150, height: 30)
        confirmButton.autoresizingMask = [.minXMargin, .maxYMargin]
        root.addSubview(confirmButton)

        statusLabel = NSTextField(wrappingLabelWithString: "就緒：把專案從瀏覽器拖進上方虛線框即可自動辨識。")
        statusLabel.font = .systemFont(ofSize: 12)
        statusLabel.textColor = .secondaryLabelColor
        statusLabel.frame = NSRect(x: 16, y: 12, width: width - 32, height: 34)
        statusLabel.autoresizingMask = [.width, .maxYMargin]
        root.addSubview(statusLabel)

        self.view = root
        self.preferredContentSize = NSSize(width: width, height: height)
        debugFileLog("V3 loadView done")
    }

    override func viewDidLoad() {
        super.viewDidLoad()
        refreshHostInfo()
        if let host = ProExtensionHostSingleton() as? FCPXHost {
            host.timeline?.add(self)
        }
    }

    override func viewDidAppear() {
        super.viewDidAppear()
        dropZone.enableDragAndDrop()
        refreshHostInfo()
    }

    func activeSequenceChanged() {
        DispatchQueue.main.async { self.refreshHostInfo() }
    }

    private func currentHostContext() -> (libURL: String?, eventName: String?, eventUID: String?) {
        guard let host = ProExtensionHostSingleton() as? FCPXHost,
              var obj: FCPXObject = host.timeline?.activeSequence else { return (nil, nil, nil) }
        var libURL: String? = nil
        var evName: String? = nil
        var evUID: String? = nil
        while let parent = obj.container {
            if let ev = parent as? FCPXEvent {
                evName = ev.name
                evUID = ev.uid
            } else if let lib = parent as? FCPXLibrary {
                libURL = lib.url.absoluteString
            }
            obj = parent
        }
        return (libURL, evName, evUID)
    }

    private func buildFreshSubtitleOnlyXMLSync() -> String? {
        guard let jobId = currentJobId else { return currentSubtitleOnlyXML }
        let editedSegs = parsePreviewText(previewTextView.string)
        let segDicts: [[String: Any]] = editedSegs.map { ["start": $0.start, "end": $0.end, "text": $0.text] }
        let bodyDict: [String: Any] = [
            "job_id": jobId,
            "segments": segDicts,
            "open_fcp": false,
            "replace_existing": true,
        ]
        guard let url = URL(string: "http://127.0.0.1:18765/apply"),
              let body = try? JSONSerialization.data(withJSONObject: bodyDict) else { return currentSubtitleOnlyXML }

        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = body
        req.timeoutInterval = 10

        let sem = DispatchSemaphore(value: 0)
        var resultXML: String? = currentSubtitleOnlyXML
        URLSession.shared.dataTask(with: req) { data, _, _ in
            if let data = data,
               let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
               let xml = json["subtitle_only_fcpxml"] as? String {
                resultXML = xml
            }
            sem.signal()
        }.resume()
        _ = sem.wait(timeout: .now() + 5)
        currentSubtitleOnlyXML = resultXML
        return resultXML
    }

    private func refreshHostInfo() {
        guard let host = ProExtensionHostSingleton() as? FCPXHost else {
            hostLabel?.stringValue = "Auto Subtitle"
            seqLabel?.stringValue = "等待連接 Final Cut Pro"
            return
        }
        hostLabel?.stringValue = "Auto Subtitle — \(host.name) \(host.versionString)"
        if let seq = host.timeline?.activeSequence {
            seqLabel?.stringValue = "目前時間軸：\(seq.name)"
        } else {
            seqLabel?.stringValue = "請從瀏覽器將專案或片段拖入下方框內"
        }
    }

    @objc private func pickFileClicked() {
        let panel = NSOpenPanel()
        panel.canChooseFiles = true
        panel.canChooseDirectories = false
        panel.allowsMultipleSelection = false
        panel.prompt = "自動辨識"
        if panel.runModal() == .OK, let url = panel.url {
            requestPreview(payload: ["file_path": url.path])
        }
    }

    @objc private func retryModelClicked() {
        if let jobId = currentJobId {
            requestRetranscribe(jobId: jobId)
        } else if let payload = lastInputPayload {
            requestPreview(payload: payload)
        }
    }

    @objc private func cancelClicked() {
        if isBusy {
            currentTask?.cancel()
            currentTask = nil
            setBusy(false, message: "已取消目前作業。你可以切換模型點「換模型重試」，或拖入其他專案。")
        } else {
            currentJobId = nil
            currentSegments = []
            previewTitleLabel.stringValue = "字幕預覽（可直接修改文字，不滿意可切換上方模型點「換模型重試」）："
            previewTextView.string = "（已清除預覽。可點「換模型重試」重新辨識原專案，或拖入新的專案）"
            updateButtonStates()
            statusLabel.stringValue = "已取消此次預覽。"
        }
    }

    private func selectedModel() -> String {
        switch modelPopup.indexOfSelectedItem {
        case 1: return "small-accurate"
        case 2: return "medium"
        case 3: return "large-v3"
        default: return "small"
        }
    }

    private func formatTimestamp(_ sec: Double) -> String {
        let m = Int(sec) / 60
        let s = sec - Double(m * 60)
        return String(format: "%02d:%05.2f", m, s)
    }

    private func parseTimestamp(_ str: String) -> Double? {
        let parts = str.trimmingCharacters(in: .whitespaces).split(separator: ":")
        guard parts.count == 2, let m = Double(parts[0]), let s = Double(parts[1]) else { return nil }
        return m * 60.0 + s
    }

    private func renderPreviewText(_ segs: [SubtitleSegment]) -> String {
        segs.map { "[\(formatTimestamp($0.start)) - \(formatTimestamp($0.end))] \($0.text)" }.joined(separator: "\n")
    }

    private func parsePreviewText(_ text: String) -> [SubtitleSegment] {
        var result: [SubtitleSegment] = []
        let lines = text.components(separatedBy: .newlines)
        let pattern = #"^\[(\d{2}:\d{2}\.\d{2})\s*-\s*(\d{2}:\d{2}\.\d{2})\]\s*(.+)$"#
        let regex = try? NSRegularExpression(pattern: pattern)

        for line in lines {
            let trimmed = line.trimmingCharacters(in: .whitespaces)
            if trimmed.isEmpty { continue }
            if let regex = regex,
               let match = regex.firstMatch(in: trimmed, range: NSRange(trimmed.startIndex..., in: trimmed)),
               let r1 = Range(match.range(at: 1), in: trimmed),
               let r2 = Range(match.range(at: 2), in: trimmed),
               let r3 = Range(match.range(at: 3), in: trimmed),
               let st = parseTimestamp(String(trimmed[r1])),
               let en = parseTimestamp(String(trimmed[r2])) {
                let txt = String(trimmed[r3]).trimmingCharacters(in: .whitespaces)
                if !txt.isEmpty {
                    result.append(SubtitleSegment(start: st, end: en, text: txt))
                }
            }
        }
        return result.isEmpty ? currentSegments : result
    }

    private func updateButtonStates() {
        let hasPreview = (currentJobId != nil && !currentSegments.isEmpty)
        pickButton.isEnabled = !isBusy
        modelPopup.isEnabled = !isBusy
        retryButton.isEnabled = !isBusy && (currentJobId != nil || lastInputPayload != nil)
        confirmButton.isEnabled = !isBusy && hasPreview
        cancelButton.isEnabled = isBusy || hasPreview
        dragOutView?.isReady = !isBusy && hasPreview
    }

    private func startStatusPolling() {
        statusTimer?.invalidate()
        statusTimer = Timer.scheduledTimer(withTimeInterval: 1.0, repeats: true) { [weak self] _ in
            guard let self = self, self.isBusy,
                  let url = URL(string: "http://127.0.0.1:18765/status") else { return }
            URLSession.shared.dataTask(with: url) { data, _, _ in
                guard let data = data,
                      let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                      let msg = json["message"] as? String,
                      let phase = json["phase"] as? String,
                      phase != "idle" else { return }
                DispatchQueue.main.async {
                    if self.isBusy {
                        self.statusLabel.stringValue = msg
                    }
                }
            }.resume()
        }
    }

    private func stopStatusPolling() {
        statusTimer?.invalidate()
        statusTimer = nil
    }

    private func setBusy(_ busy: Bool, message: String) {
        DispatchQueue.main.async {
            self.isBusy = busy
            if busy {
                self.spinner.startAnimation(nil)
                self.startStatusPolling()
            } else {
                self.spinner.stopAnimation(nil)
                self.stopStatusPolling()
            }
            self.updateButtonStates()
            self.statusLabel.stringValue = message
        }
    }

    private func handlePreviewResponse(data: Data?, err: Error?) {
        currentTask = nil
        if let nsErr = err as NSError?, nsErr.code == NSURLErrorCancelled {
            return
        }
        if let err = err {
            setBusy(false, message: "連線本機辨識服務失敗：\(err.localizedDescription)")
            return
        }
        guard let data = data,
              let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            setBusy(false, message: "回傳格式錯誤")
            return
        }
        if let ok = json["ok"] as? Bool, ok,
           let jobId = json["job_id"] as? String,
           let rawSegs = json["segments"] as? [[String: Any]] {
            let proj = json["project_name"] as? String ?? "專案"
            let segs: [SubtitleSegment] = rawSegs.compactMap { d in
                guard let st = d["start"] as? Double,
                      let en = d["end"] as? Double,
                      let txt = d["text"] as? String else { return nil }
                return SubtitleSegment(start: st, end: en, text: txt)
            }
            self.currentJobId = jobId
            self.currentProjectName = proj
            self.currentSegments = segs
            self.currentSubtitleOnlyXML = json["subtitle_only_fcpxml"] as? String
            self.previewTextView.string = self.renderPreviewText(segs)
            self.previewTitleLabel.stringValue = "字幕預覽 — \(proj)（模型：\(self.selectedModel())，共 \(segs.count) 句）："
            self.setBusy(false, message: "預覽完成！改完字後可直接「拖藍色方塊到時間軸（不複製項目）」，或點「確認並匯入專案」。")
        } else {
            let msg = json["error"] as? String ?? "未知錯誤"
            self.setBusy(false, message: "辨識失敗：\(msg)")
        }
    }

    private func requestPreview(payload: [String: Any]) {
        currentTask?.cancel()
        lastInputPayload = payload
        var bodyDict = payload
        bodyDict["model"] = selectedModel()
        bodyDict["lang"] = "zh"
        let ctx = currentHostContext()
        if let libURL = ctx.libURL { bodyDict["library_url"] = libURL }
        if let evName = ctx.eventName { bodyDict["event_name"] = evName }
        if let evUID = ctx.eventUID { bodyDict["event_uid"] = evUID }

        guard let url = URL(string: "http://127.0.0.1:18765/preview"),
              let body = try? JSONSerialization.data(withJSONObject: bodyDict) else { return }

        currentJobId = nil
        currentSegments = []
        setBusy(true, message: "正在使用 \(selectedModel()) 模型辨識語音（首次使用 medium/large-v3 會先下載模型），可隨時按「取消」...")

        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = body
        req.timeoutInterval = 900

        let task = URLSession.shared.dataTask(with: req) { [weak self] data, _, err in
            DispatchQueue.main.async {
                self?.handlePreviewResponse(data: data, err: err)
            }
        }
        currentTask = task
        task.resume()
    }

    private func requestRetranscribe(jobId: String) {
        currentTask?.cancel()
        let bodyDict: [String: Any] = [
            "job_id": jobId,
            "model": selectedModel(),
            "lang": "zh",
        ]
        guard let url = URL(string: "http://127.0.0.1:18765/retranscribe"),
              let body = try? JSONSerialization.data(withJSONObject: bodyDict) else { return }

        setBusy(true, message: "正在改用 \(selectedModel()) 模型重新辨識「\(currentProjectName)」...")

        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = body
        req.timeoutInterval = 900

        let task = URLSession.shared.dataTask(with: req) { [weak self] data, _, err in
            DispatchQueue.main.async {
                guard let self = self else { return }
                if let data = data,
                   let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                   json["ok"] as? Bool != true,
                   let payload = self.lastInputPayload {
                    // Cache expired (e.g. server restarted) -> fall back seamlessly to /preview
                    self.requestPreview(payload: payload)
                    return
                }
                self.handlePreviewResponse(data: data, err: err)
            }
        }
        currentTask = task
        task.resume()
    }

    @objc private func confirmApplyClicked() {
        guard let jobId = currentJobId else { return }
        currentTask?.cancel()
        let editedSegs = parsePreviewText(previewTextView.string)
        let segDicts: [[String: Any]] = editedSegs.map { ["start": $0.start, "end": $0.end, "text": $0.text] }

        let bodyDict: [String: Any] = [
            "job_id": jobId,
            "segments": segDicts,
            "open_fcp": true,
            "replace_existing": (replaceCheckbox.state == .on),
        ]
        guard let url = URL(string: "http://127.0.0.1:18765/apply"),
              let body = try? JSONSerialization.data(withJSONObject: bodyDict) else { return }

        setBusy(true, message: "正在將 \(editedSegs.count) 句字幕寫入「\(currentProjectName)」並匯入 Final Cut Pro...")

        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = body
        req.timeoutInterval = 120

        let task = URLSession.shared.dataTask(with: req) { [weak self] data, _, err in
            DispatchQueue.main.async {
                guard let self = self else { return }
                self.currentTask = nil
                if let nsErr = err as NSError?, nsErr.code == NSURLErrorCancelled {
                    return
                }
                if let err = err {
                    self.setBusy(false, message: "寫入失敗：\(err.localizedDescription)")
                    return
                }
                guard let data = data,
                      let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
                    self.setBusy(false, message: "回傳格式錯誤")
                    return
                }
                if let ok = json["ok"] as? Bool, ok {
                    let count = json["count"] as? Int ?? editedSegs.count
                    self.setBusy(false, message: "完成！已將 \(count) 句字幕加入「\(self.currentProjectName)」並送進 Final Cut Pro。")
                } else {
                    let msg = json["error"] as? String ?? "未知錯誤"
                    self.setBusy(false, message: "匯入失敗：\(msg)")
                }
            }
        }
        currentTask = task
        task.resume()
    }
}
