# fcp-auto-subtitle

[繁體中文](#繁體中文) | [English](#english)

## 繁體中文

Final Cut Pro 本機離線自動上字幕工具。包含 CLI 與原生 FCP Workflow Extension，走 FCPXML 進出，用 `faster-whisper` 辨識語音、`opencc` 轉台灣繁中 (`s2twp`)，輸出 `.srt` 與可編輯的「自定 (Custom)」Title 圖層。

### 架構

Final Cut Pro 的 Workflow Extension 在 sandbox 內，不能直接執行本機 Python，所以拆成兩層：

- `fcp_subtitle.py` — 單檔 CLI，用 `imageio-ffmpeg` 抽 16kHz mono WAV，跑 `faster-whisper`（word timestamps 斷句）+ `opencc`，輸出 `.srt` 與 `.fcpxml`。
- `subtitle_server.py` — 跑在 `http://127.0.0.1:18765` 的本機 HTTP bridge，負責解析拖入的專案 FCPXML、依時間軸剪輯切點混音抽音軌、快取音訊支援換模型重試、把 `<title>` 插回原 FCPXML（符合 DTD 順序），並產生可單獨拖回時間軸的字幕軌 XML。
- `Extension/` — 原生 Swift AppKit 的 FCP Workflow Extension（直接用 `swiftc` + Command Line Tools 編譯，不需要開 Xcode 專案）。

### 環境需求

- macOS (Apple Silicon)
- Final Cut Pro
- Python 3
- 編譯 Workflow Extension 才需要：
  - Xcode Command Line Tools (`swiftc`, `MacOSX.sdk`)
  - Apple Workflow Extensions SDK（需自行從 Apple Developer 下載，本 repo 不附帶 SDK 檔案）

### 安裝

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

### 用法

#### 1. CLI 模式

```bash
./run.sh /path/to/video.mp4 --model small --lang zh --open-fcp
```

常用參數：

- `--model`：`tiny` / `base` / `small` / `medium` / `large-v3`（預設 `small`）
- `--lang`：預設 `zh`，自動偵測用 `auto`
- `--no-trad`：不做 `s2twp` 繁中轉換
- `--open-fcp`：產完直接用 Final Cut Pro 打開 `.fcpxml`

#### 2. Workflow Extension 模式

啟動本機辨識服務：

```bash
.venv/bin/python subtitle_server.py
```

解開 Apple 的 `Workflow_Extensions_SDK.dmg` 後編譯並註冊插件：

```bash
WF_SDK=/path/to/WorkflowExtensionSDK.sdk ./Extension/build_extension.sh
```

可選環境變數：`FCP_APP`（預設 `/Applications/Final Cut Pro.app`）、`BUNDLE_PREFIX`（預設 `com.local`）。

在 Final Cut Pro 點 `窗口 -> 扩展 -> Auto Subtitle`（或 Workflow Extensions 按鈕）：
- 把專案或片段拖進插件面板
- 預覽文字可直接編輯；不滿意可切模型點「換模型重試」（重用已抽好的音軌快取，`/retranscribe`）
- 確認後直接把藍色字幕軌拖到原時間軸 `00:00:00` 上方（不會複製新項目），或按「確認並匯入專案」

### 實作筆記

- `faster-whisper` 搭配新版 `av` 在 `decode_audio` 會碰到 `metadata_errors` 參數相容問題，所以這裡直接用 `ffmpeg` 解成 PCM16 WAV 再用 `wave` + `numpy` 餵 float32 array 給模型。
- 寫入 `<title>` 時必須插在 `marker`、`audio-channel-source`、`filter-*`、`metadata` 之前，並跳過 `<transition>`，不然會撞 FCPXML v1.14 DTD 驗證。
- `ProExtensionHost.framework` 在 sandboxed `.appex` 內直接用 ad-hoc 簽章跑時會抓不到 `@rpath`，`build_extension.sh` 會把 FCP 內的 framework 複製進 `.appex/Contents/Frameworks/` 並重簽。
- macOS 需先對 `/Applications/Final Cut Pro.app/Contents/Helpers/RegisterProExtension.app` 跑 `lsregister -f`，`pluginkit` 才看得到 `com.apple.FinalCut.WorkflowExtension` 這個 extension point。
- 預設字幕樣式（`Custom.moti`）：Helvetica Regular 42pt、置中、Y = -287、白字黑外框 `strokeWidth="-4"`，要改直接在 `subtitle_server.py` 與 `fcp_subtitle.py` 調整。

### HTTP Endpoints

- `GET /health` — 服務狀態與已快取模型清單
- `GET /status` — 目前下載模型 / 辨識進度
- `POST /preview` — 傳入 `fcpxml` 或 `file_path`，回傳 `job_id`、字幕陣列與 `subtitle_only_fcpxml`
- `POST /retranscribe` — 傳入 `job_id` 與 `model`，用快取音軌重跑辨識
- `POST /apply` — 傳入 `job_id` 與編輯後的 `segments`，寫入 `.srt` / `.fcpxml`（可選 `open_fcp`）

---

## English

Local offline auto-subtitling tool for Final Cut Pro. Includes both a CLI and a native FCP Workflow Extension powered by FCPXML, `faster-whisper`, and `opencc` (Simplified-to-Taiwan Traditional Chinese `s2twp`), outputting `.srt` files and editable "Custom" Title layers.

### Architecture

Because Final Cut Pro Workflow Extensions run inside a sandbox and cannot directly invoke local Python, the tool is split into two layers:

- `fcp_subtitle.py` — Standalone CLI that extracts 16kHz mono WAV via `imageio-ffmpeg`, runs `faster-whisper` (word-level timestamps for segmentation) + `opencc`, and outputs `.srt` and `.fcpxml`.
- `subtitle_server.py` — Local HTTP bridge on `http://127.0.0.1:18765` that parses dropped project FCPXML, mixes and extracts audio following timeline edit points, caches extracted audio for fast model switching, inserts `<title>` nodes back into the FCPXML (preserving DTD element ordering), and generates a standalone subtitle-track XML for dragging onto the timeline.
- `Extension/` — Native Swift AppKit FCP Workflow Extension (compiled directly with `swiftc` + Command Line Tools, no Xcode project needed).

### Requirements

- macOS (Apple Silicon)
- Final Cut Pro
- Python 3
- Only required if building the Workflow Extension:
  - Xcode Command Line Tools (`swiftc`, `MacOSX.sdk`)
  - Apple Workflow Extensions SDK (download separately from Apple Developer; not bundled in this repo)

### Installation

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

### Usage

#### 1. CLI Mode

```bash
./run.sh /path/to/video.mp4 --model small --lang zh --open-fcp
```

Common options:

- `--model`: `tiny` / `base` / `small` / `medium` / `large-v3` (default: `small`)
- `--lang`: default `zh`; use `auto` for automatic detection
- `--no-trad`: skip `s2twp` Traditional Chinese conversion
- `--open-fcp`: open the generated `.fcpxml` directly in Final Cut Pro

#### 2. Workflow Extension Mode

Start the local transcription server:

```bash
.venv/bin/python subtitle_server.py
```

Mount/extract Apple's `Workflow_Extensions_SDK.dmg`, then build and register the extension:

```bash
WF_SDK=/path/to/WorkflowExtensionSDK.sdk ./Extension/build_extension.sh
```

Optional environment variables: `FCP_APP` (default `/Applications/Final Cut Pro.app`), `BUNDLE_PREFIX` (default `com.local`).

In Final Cut Pro, open `Window -> Extensions -> Auto Subtitle` (or click the Workflow Extensions button):
- Drag a project or clip into the extension panel
- Edit preview captions directly, or switch models and click "Retry with model" (reuses cached audio via `/retranscribe`)
- Drag the blue subtitle track directly above `00:00:00` on your existing timeline (without duplicating the project), or click "Confirm & Import Project"

### Implementation Notes

- `faster-whisper` with newer `av` hits a `metadata_errors` compatibility issue in `decode_audio`; this tool decodes directly to PCM16 WAV via `ffmpeg` and feeds a `float32` array using `wave` + `numpy`.
- `<title>` elements must be inserted before `marker`, `audio-channel-source`, `filter-*`, and `metadata` while skipping `<transition>`, otherwise FCPXML v1.14 DTD validation fails.
- `ProExtensionHost.framework` cannot resolve `@rpath` inside an ad-hoc signed sandboxed `.appex`; `build_extension.sh` copies the framework from Final Cut Pro into `.appex/Contents/Frameworks/` and re-signs it.
- macOS requires running `lsregister -f` on `/Applications/Final Cut Pro.app/Contents/Helpers/RegisterProExtension.app` so `pluginkit` discovers the `com.apple.FinalCut.WorkflowExtension` extension point.
- Default caption style (`Custom.moti`): Helvetica Regular 42pt, centered, `Y = -287`, white text with black outline `strokeWidth="-4"`. Edit directly in `subtitle_server.py` and `fcp_subtitle.py` to customize.

### HTTP Endpoints

- `GET /health` — Server status and cached model list
- `GET /status` — Active model download / transcription progress
- `POST /preview` — Accepts `fcpxml` or `file_path`; returns `job_id`, caption segments, and `subtitle_only_fcpxml`
- `POST /retranscribe` — Accepts `job_id` and `model`; re-runs transcription using cached audio
- `POST /apply` — Accepts `job_id` and edited `segments`; writes `.srt` / `.fcpxml` (optional `open_fcp`)
