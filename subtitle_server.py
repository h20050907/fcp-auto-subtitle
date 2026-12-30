#!/usr/bin/env python3
"""
Local HTTP bridge for the Final Cut Pro Workflow Extension.
Runs on http://127.0.0.1:18765.
Supports:
  GET  /health
  POST /preview  -> accepts dropped FCPXML (project/clip) or file_path,
                    renders timeline-accurate audio, transcribes with faster-whisper,
                    converts to Taiwan Traditional Chinese, and returns editable preview segments + job_id.
  POST /apply    -> takes job_id + user-confirmed/edited segments, injects Basic Title
                    subtitles directly into the original project FCPXML (preserving all cuts/edits),
                    saves .srt & .fcpxml, and imports straight into Final Cut Pro.
"""

import datetime
import html
import json
import os
import re
import subprocess
import tempfile
import urllib.parse
import uuid
import wave
import xml.etree.ElementTree as ET
from fractions import Fraction
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

os.environ["HF_HUB_DISABLE_XET"] = "1"

import numpy as np
from faster_whisper import WhisperModel
from opencc import OpenCC

from fcp_subtitle import (
    BASIC_TITLE_UID,
    CUSTOM_TITLE_UID,
    extract_wav,
    frame_rational,
    get_ffmpeg_exe,
    get_frame_duration_str,
    load_wav_as_float32,
    probe_video_info,
    split_words_into_subtitles,
    write_fcpxml,
    write_srt,
)


HOST = "127.0.0.1"
PORT = 18765
OUT_BASE = Path.home() / "Movies" / "FCP Auto Subtitles"
SAMPLE_RATE = 16000
HF_HUB_CACHE = Path.home() / ".cache" / "huggingface" / "hub"

MODEL_EXPECTED_MB = {
    "base": 145,
    "small": 484,
    "medium": 1528,
    "large-v3": 3090,
}

# In-memory job store + cached Whisper models + live progress
JOBS: dict[str, dict] = {}
MODEL_CACHE: dict[str, WhisperModel] = {}
PROGRESS: dict[str, object] = {"phase": "idle", "message": "就緒", "model": ""}


def get_model_download_mb(base_model: str) -> tuple[float, int]:
    """Return (current_downloaded_mb, expected_mb) from HF hub cache."""
    expected = MODEL_EXPECTED_MB.get(base_model, 1500)
    repo_dir = HF_HUB_CACHE / f"models--Systran--faster-whisper-{base_model}" / "blobs"
    if not repo_dir.exists():
        return 0.0, expected
    max_bytes = 0
    for f in repo_dir.iterdir():
        try:
            sz = f.stat().st_size
            if sz > max_bytes:
                max_bytes = sz
        except OSError:
            pass
    return round(max_bytes / (1024 * 1024), 1), expected


def is_model_cached(base_model: str) -> bool:
    snap_dir = HF_HUB_CACHE / f"models--Systran--faster-whisper-{base_model}" / "snapshots"
    if not snap_dir.exists():
        return False
    for snap in snap_dir.iterdir():
        mb = snap / "model.bin"
        if mb.exists() and mb.stat().st_size > 50 * 1024 * 1024:
            return True
    return False


def get_whisper_model(model_size: str) -> WhisperModel:
    base_model = "small" if model_size == "small-accurate" else model_size
    if base_model not in MODEL_CACHE:
        if not is_model_cached(base_model):
            PROGRESS["phase"] = "downloading"
            PROGRESS["model"] = base_model
            PROGRESS["message"] = f"首次使用 {base_model}，正在從 Hugging Face 下載模型..."
        else:
            PROGRESS["phase"] = "loading"
            PROGRESS["model"] = base_model
            PROGRESS["message"] = f"正在載入 {base_model} 模型..."
        MODEL_CACHE[base_model] = WhisperModel(base_model, device="cpu", compute_type="int8")
    return MODEL_CACHE[base_model]


def parse_fcp_time(val: str | None) -> Fraction:
    """Parse FCPXML rational time string like '1001/30000s' or '3600s' into Fraction seconds."""
    if not val:
        return Fraction(0)
    s = val.strip()
    if s.endswith("s"):
        s = s[:-1]
    if "/" in s:
        num, den = s.split("/", 1)
        return Fraction(int(num), int(den))
    try:
        return Fraction(s)
    except Exception:
        return Fraction(0)


def format_fcp_time(sec: Fraction, frame_dur: Fraction) -> str:
    """Snap Fraction seconds to frame_dur grid and format as FCPXML rational string."""
    if frame_dur <= 0:
        frame_dur = Fraction(100, 3000)
    frames = int(round(float(sec / frame_dur)))
    snapped = frame_dur * frames
    if snapped == 0:
        return "0s"
    if snapped.denominator == 1:
        return f"{snapped.numerator}s"
    return f"{snapped.numerator}/{snapped.denominator}s"


def extract_wav_slice(media_path: Path, start_sec: float, dur_sec: float, ffmpeg_exe: str) -> np.ndarray | None:
    """Extract a specific [start_sec, start_sec + dur_sec] slice as 16kHz mono float32 numpy array."""
    if dur_sec <= 0.02 or not media_path.exists():
        return None
    with tempfile.TemporaryDirectory() as tmpdir:
        wav_path = Path(tmpdir) / "slice.wav"
        cmd = [
            ffmpeg_exe,
            "-y",
            "-ss",
            f"{max(0.0, start_sec):.4f}",
            "-t",
            f"{dur_sec:.4f}",
            "-i",
            str(media_path),
            "-vn",
            "-acodec",
            "pcm_s16le",
            "-ar",
            str(SAMPLE_RATE),
            "-ac",
            "1",
            str(wav_path),
        ]
        proc = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        if proc.returncode != 0 or not wav_path.exists() or wav_path.stat().st_size <= 44:
            return None
        return load_wav_as_float32(wav_path)


def is_clip_muted(elem: ET.Element) -> bool:
    if elem.attrib.get("enabled") == "0":
        return True
    vol = elem.find("adjust-volume")
    if vol is not None:
        amt = vol.attrib.get("amount", "")
        m = re.match(r"(-?\d+(?:\.\d+)?)\s*dB", amt)
        if m and float(m.group(1)) <= -60.0:
            return True
    return False


def parse_fcpxml_resources(root: ET.Element) -> tuple[dict, dict, dict]:
    """Return (assets_map, formats_map, media_map) from <resources>."""
    assets = {}
    formats = {}
    media_defs = {}

    for fmt in root.findall("./resources/format"):
        fid = fmt.attrib.get("id")
        if fid:
            fd = parse_fcp_time(fmt.attrib.get("frameDuration", "100/3000s"))
            if fd <= 0:
                fd = Fraction(100, 3000)
            formats[fid] = {
                "width": int(fmt.attrib.get("width", "1920")),
                "height": int(fmt.attrib.get("height", "1080")),
                "frameDuration": fd,
                "fps": float(1 / fd),
            }

    for asset in root.findall("./resources/asset"):
        aid = asset.attrib.get("id")
        src = asset.attrib.get("src")
        if not src:
            rep = asset.find("media-rep")
            if rep is not None:
                src = rep.attrib.get("src")
        path = None
        if src and src.startswith("file://"):
            p = Path(urllib.parse.unquote(urllib.parse.urlparse(src).path))
            if p.exists():
                path = p
        if aid:
            assets[aid] = {
                "path": path,
                "start": parse_fcp_time(asset.attrib.get("start", "0s")),
                "duration": parse_fcp_time(asset.attrib.get("duration", "0s")),
                "hasAudio": asset.attrib.get("hasAudio", "1") != "0",
                "hasVideo": asset.attrib.get("hasVideo", "0") == "1",
                "name": asset.attrib.get("name", path.stem if path else aid),
            }

    for media in root.findall("./resources/media"):
        mid = media.attrib.get("id")
        if mid:
            media_defs[mid] = media

    return assets, formats, media_defs


def collect_audio_slices_from_node(
    node: ET.Element,
    node_tl_offset: Fraction,
    node_local_start: Fraction,
    assets: dict,
    media_defs: dict,
    out_slices: list[dict],
    clip_window_end: Fraction | None = None,
) -> None:
    """Recursively collect audio slices (media path, source_in, timeline_offset, duration, role)."""
    if is_clip_muted(node):
        return

    tag = node.tag
    ref = node.attrib.get("ref")
    dur = parse_fcp_time(node.attrib.get("duration"))
    start = parse_fcp_time(node.attrib.get("start"))
    role = (node.attrib.get("audioRole") or node.attrib.get("role") or "").lower()

    # Clamp duration to parent window if inside a compound/sync clip
    eff_dur = dur
    if clip_window_end is not None and node_tl_offset + eff_dur > clip_window_end:
        eff_dur = max(Fraction(0), clip_window_end - node_tl_offset)

    if tag in ("asset-clip", "audio") and ref in assets:
        asset = assets[ref]
        if asset["path"] and asset["hasAudio"] and eff_dur > 0:
            # Check if audio is explicitly disabled via audio-channel-source
            src_in = max(Fraction(0), start - asset["start"])
            out_slices.append(
                {
                    "path": asset["path"],
                    "source_in": float(src_in),
                    "tl_offset": float(node_tl_offset),
                    "duration": float(eff_dur),
                    "role": role,
                    "has_video": asset["hasVideo"],
                }
            )
    elif tag == "ref-clip" and ref in media_defs:
        # Compound clip: traverse its inner sequence spine
        seq = media_defs[ref].find("sequence")
        if seq is not None:
            inner_spine = seq.find("spine")
            inner_tc = parse_fcp_time(seq.attrib.get("tcStart", "0s"))
            if inner_spine is not None:
                cur_off = inner_tc
                for child in inner_spine:
                    c_dur = parse_fcp_time(child.attrib.get("duration"))
                    c_off = parse_fcp_time(child.attrib.get("offset")) if "offset" in child.attrib else cur_off
                    c_start = parse_fcp_time(child.attrib.get("start"))
                    # Map inner timeline position to outer timeline
                    rel_in_parent = c_off - start
                    if rel_in_parent + c_dur > 0 and rel_in_parent < eff_dur:
                        trim_left = max(Fraction(0), -rel_in_parent)
                        child_tl = node_tl_offset + max(Fraction(0), rel_in_parent)
                        child_end = node_tl_offset + eff_dur
                        collect_audio_slices_from_node(
                            child,
                            child_tl,
                            c_start + trim_left,
                            assets,
                            media_defs,
                            out_slices,
                            clip_window_end=child_end,
                        )
                    cur_off = c_off + c_dur

    # Recurse into nested/connected child clips (e.g. <audio>, <asset-clip>, <sync-clip>, <clip>, <ref-clip>)
    for child in node:
        if child.tag in ("asset-clip", "audio", "clip", "sync-clip", "ref-clip", "video"):
            c_off = parse_fcp_time(child.attrib.get("offset"))
            c_start = parse_fcp_time(child.attrib.get("start"))
            # Child offset is in parent's local time coordinates (relative to node's `start`)
            child_tl = node_tl_offset + (c_off - node_local_start)
            if child_tl < 0:
                continue
            collect_audio_slices_from_node(
                child,
                child_tl,
                c_start,
                assets,
                media_defs,
                out_slices,
                clip_window_end=clip_window_end,
            )


def render_fcpxml_audio(fcpxml_text: str) -> tuple[np.ndarray, dict]:
    """Parse FCPXML and render composite timeline audio matching exact sequence cuts."""
    root = ET.fromstring(fcpxml_text)
    assets, formats, media_defs = parse_fcpxml_resources(root)
    ffmpeg_exe = get_ffmpeg_exe()

    # Locate primary <project><sequence> or fallback to standalone clip
    project = root.find(".//project")
    sequence = project.find("sequence") if project is not None else root.find(".//sequence")

    if sequence is not None:
        fmt_id = sequence.attrib.get("format", "")
        fmt = formats.get(fmt_id, {"width": 1920, "height": 1080, "frameDuration": Fraction(100, 3000), "fps": 30.0})
        tc_start = parse_fcp_time(sequence.attrib.get("tcStart", "0s"))
        seq_dur = parse_fcp_time(sequence.attrib.get("duration", "0s"))
        project_name = project.attrib.get("name", "Untitled Project") if project is not None else "Untitled Sequence"

        spine = sequence.find("spine")
        slices: list[dict] = []
        if spine is not None:
            cur_off = tc_start
            for child in spine:
                c_dur = parse_fcp_time(child.attrib.get("duration"))
                c_off = parse_fcp_time(child.attrib.get("offset")) if "offset" in child.attrib else cur_off
                c_start = parse_fcp_time(child.attrib.get("start"))
                tl_off = c_off - tc_start
                collect_audio_slices_from_node(child, tl_off, c_start, assets, media_defs, slices)
                cur_off = c_off + c_dur

        # Filter out obvious music/effects if dialogue slices exist
        non_sfx = [s for s in slices if not (s["role"].startswith("music") or s["role"].startswith("effects"))]
        if non_sfx:
            slices = non_sfx

        total_sec = max(float(seq_dur), max((s["tl_offset"] + s["duration"] for s in slices), default=0.0))
        if total_sec <= 0 or not slices:
            raise ValueError("在專案時間軸中找不到可讀取的音訊素材。")

        total_samples = int(round(total_sec * SAMPLE_RATE)) + SAMPLE_RATE
        mix = np.zeros(total_samples, dtype=np.float32)

        for sl in slices:
            arr = extract_wav_slice(sl["path"], sl["source_in"], sl["duration"], ffmpeg_exe)
            if arr is None or len(arr) == 0:
                continue
            idx = max(0, int(round(sl["tl_offset"] * SAMPLE_RATE)))
            end_idx = min(len(mix), idx + len(arr))
            if end_idx > idx:
                mix[idx:end_idx] += arr[: end_idx - idx]

        peak = float(np.max(np.abs(mix))) if len(mix) else 0.0
        if peak > 1.0:
            mix /= peak

        meta = {
            "mode": "sequence",
            "project_name": project_name,
            "width": fmt["width"],
            "height": fmt["height"],
            "frameDuration": fmt["frameDuration"],
            "fps": fmt["fps"],
            "tcStart": tc_start,
            "duration": total_sec,
            "slice_count": len(slices),
        }
        return mix, meta

    # Fallback: standalone clip(s) dragged from Browser (not a Project)
    first_asset = None
    for a in assets.values():
        if a["path"] and a["hasAudio"]:
            first_asset = a
            break
    if not first_asset:
        raise ValueError("找不到有效的影片或音訊素材。")

    info = probe_video_info(first_asset["path"], ffmpeg_exe)
    with tempfile.TemporaryDirectory() as tmpdir:
        wav_path = Path(tmpdir) / "audio.wav"
        extract_wav(first_asset["path"], wav_path, ffmpeg_exe)
        audio_np = load_wav_as_float32(wav_path)

    meta = {
        "mode": "single_file",
        "media_path": first_asset["path"],
        "project_name": first_asset["name"],
        "width": info["width"],
        "height": info["height"],
        "frameDuration": Fraction(100, max(1, int(round(info["fps"]))) * 100),
        "fps": info["fps"],
        "tcStart": Fraction(0),
        "duration": info["duration"],
        "media_info": info,
    }
    return audio_np, meta


def transcribe_audio_array(
    audio_np: np.ndarray,
    model_size: str = "small",
    language: str = "zh",
    traditional: bool = True,
    max_chars: int = 16,
) -> list[dict]:
    model = get_whisper_model(model_size)
    total_dur = max(1.0, len(audio_np) / SAMPLE_RATE)
    PROGRESS["phase"] = "transcribing"
    PROGRESS["model"] = model_size
    PROGRESS["message"] = f"正在用 {model_size} 辨識語音（0% / {int(total_dur)}秒）..."

    beam = 10 if model_size in ("small-accurate", "medium", "large-v3") else 5
    prompt = "以下是台灣繁體中文口語字幕，請使用正確的台灣繁體中文用語與標點符號。" if (language == "zh" and traditional) else None

    raw_segments, _ = model.transcribe(
        audio_np,
        language=language if language != "auto" else None,
        vad_filter=True,
        beam_size=beam,
        best_of=5,
        initial_prompt=prompt,
        word_timestamps=True,
    )
    cc = OpenCC("s2twp") if traditional else None
    segments = []
    for seg in raw_segments:
        pct = min(99, int(round((float(seg.end) / total_dur) * 100)))
        PROGRESS["message"] = f"正在用 {model_size} 辨識語音：{pct}%（{int(seg.end)}s / {int(total_dur)}s，已辨識 {len(segments)} 句）..."
        if getattr(seg, "words", None):
            sub_chunks = split_words_into_subtitles(seg.words, max_chars=max_chars)
        else:
            text = seg.text.strip()
            sub_chunks = [{"start": float(seg.start), "end": float(seg.end), "text": text}] if text else []

        for ch in sub_chunks:
            txt = cc.convert(ch["text"]) if cc else ch["text"]
            if txt:
                segments.append({"start": round(ch["start"], 3), "end": round(ch["end"], 3), "text": txt})
    PROGRESS["phase"] = "idle"
    PROGRESS["message"] = "就緒"
    return segments


def infer_library_and_event_from_assets(root: ET.Element) -> tuple[str | None, str | None]:
    """Infer .fcpbundle library URL and Event name from asset media-rep src paths."""
    for rep in root.findall(".//asset/media-rep"):
        src = rep.attrib.get("src", "")
        if ".fcpbundle/" in src and src.startswith("file://"):
            decoded = urllib.parse.unquote(urllib.parse.urlparse(src).path)
            m = re.match(r"^(.+?\.fcpbundle)/([^/]+)/", decoded)
            if m:
                lib_path, ev_name = m.group(1), m.group(2)
                lib_url = "file://" + urllib.parse.quote(lib_path) + "/"
                return lib_url, ev_name
    return None, None


def build_subtitle_only_fcpxml(
    segments: list[dict],
    project_name: str,
    width: int = 1080,
    height: int = 1920,
    frame_dur: Fraction = Fraction(1001, 60000),
    total_dur_sec: float = 10.0,
) -> str:
    """Build a lightweight FCPXML containing ONLY a gap + Custom Title subtitles for direct drag onto a timeline."""
    fps_int = max(1, int(round(float(1 / frame_dur))))
    fd_str = f"{frame_dur.numerator}/{frame_dur.denominator}s"
    if segments:
        total_dur_sec = max(total_dur_sec, max(float(s["end"]) for s in segments) + 0.5)
    total_dur = format_fcp_time(Fraction(str(round(total_dur_sec, 3))), frame_dur)

    root = ET.Element("fcpxml", {"version": "1.14"})
    resources = ET.SubElement(root, "resources")
    ET.SubElement(
        resources,
        "format",
        {
            "id": "r1",
            "name": f"FFVideoFormat{height}p{fps_int}",
            "frameDuration": fd_str,
            "width": str(width),
            "height": str(height),
            "colorSpace": "1-1-1 (Rec. 709)",
        },
    )
    ET.SubElement(resources, "effect", {"id": "r2", "name": "自定", "uid": CUSTOM_TITLE_UID})

    # Compound clip (<media>) so dragging onto an open FCP timeline drops cleanly as one aligned subtitle track
    media = ET.SubElement(resources, "media", {"id": "r3", "name": f"{project_name} 字幕軌"})
    seq = ET.SubElement(
        media,
        "sequence",
        {"format": "r1", "duration": total_dur, "tcStart": "0s", "tcFormat": "NDF"},
    )
    spine = ET.SubElement(seq, "spine")
    gap = ET.SubElement(spine, "gap", {"name": "字幕軌", "offset": "0s", "duration": total_dur, "start": "3600s"})

    for i, seg in enumerate(segments, start=1):
        txt = seg["text"].strip()
        if not txt:
            continue
        st = Fraction(3600) + Fraction(str(round(float(seg["start"]), 3)))
        dur = Fraction(str(round(max(0.25, float(seg["end"]) - float(seg["start"])), 3)))
        style_id = f"sub_drag_ts_{i}"
        t_el = ET.SubElement(
            gap,
            "title",
            {
                "ref": "r2",
                "lane": "1",
                "offset": format_fcp_time(st, frame_dur),
                "name": f"{txt[:40]} - 自定",
                "duration": format_fcp_time(dur, frame_dur),
                "start": "3600s",
            },
        )
        ET.SubElement(t_el, "param", {"name": "位置", "key": "9999/10199/10201/1/100/101", "value": "0 -287"})
        ET.SubElement(t_el, "param", {"name": "对齐", "key": "9999/10199/10201/2/354/1002961760/401", "value": "1 (居中)"})
        ET.SubElement(t_el, "param", {"name": "Out Sequencing", "key": "9999/10199/10201/4/10233/201/202", "value": "0 (到)"})
        text_el = ET.SubElement(t_el, "text")
        ts_el = ET.SubElement(text_el, "text-style", {"ref": style_id})
        ts_el.text = txt
        ts_def = ET.SubElement(t_el, "text-style-def", {"id": style_id})
        ET.SubElement(
            ts_def,
            "text-style",
            {
                "font": "Helvetica",
                "fontSize": "42",
                "fontFace": "Regular",
                "fontColor": "1 1 1 1",
                "strokeColor": "0 0 0 1",
                "strokeWidth": "-4",
                "alignment": "center",
            },
        )

    ET.SubElement(
        root,
        "ref-clip",
        {"ref": "r3", "name": f"{project_name} 字幕軌", "duration": total_dur},
    )
    ET.indent(root, space="    ")
    return '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE fcpxml>\n' + ET.tostring(root, encoding="unicode") + "\n"


def inject_subtitles_into_fcpxml(
    original_fcpxml: str,
    segments: list[dict],
    library_url: str | None = None,
    event_name: str | None = None,
    event_uid: str | None = None,
    replace_existing: bool = True,
) -> tuple[str, str, str]:
    """
    Inject Custom ("自定") Title subtitle elements directly into the original project FCPXML,
    preserving all existing cuts, clips, audio, effects, and project structure.
    Returns (new_fcpxml_str, project_name, subtitle_only_fcpxml_str).
    """
    root = ET.fromstring(original_fcpxml)
    _, formats, _ = parse_fcpxml_resources(root)

    resources = root.find("resources")
    if resources is None:
        resources = ET.Element("resources")
        root.insert(0, resources)

    # Reuse existing Custom ("自定") Title effect or insert a new one
    title_effect_id = None
    existing_ids = {el.attrib.get("id") for el in resources if el.attrib.get("id")}
    for eff in resources.findall("effect"):
        if eff.attrib.get("uid") == CUSTOM_TITLE_UID:
            title_effect_id = eff.attrib.get("id")
            break
    if not title_effect_id:
        idx = 900
        while f"r{idx}" in existing_ids:
            idx += 1
        title_effect_id = f"r{idx}"
        ET.SubElement(
            resources,
            "effect",
            {"id": title_effect_id, "name": "自定", "uid": CUSTOM_TITLE_UID},
        )

    inferred_lib, inferred_ev = infer_library_and_event_from_assets(root)
    final_lib_url = library_url or inferred_lib
    final_ev_name = event_name or inferred_ev or "Auto Subtitles"

    project = root.find(".//project")
    sequence = project.find("sequence") if project is not None else root.find(".//sequence")
    if sequence is None:
        raise ValueError("FCPXML 中找不到 sequence 結構。")

    project_name = project.attrib.get("name", "Subtitled Project") if project is not None else "Subtitled Project"
    if project is not None:
        now_str = datetime.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %z")
        project.attrib["modDate"] = now_str
        if not replace_existing:
            project.attrib["name"] = f"{project_name} (字幕)"
            project.attrib.pop("uid", None)

    # Wrap bare top-level <project> in <library location="..."><event name="..." uid="...">
    # so FCP imports into the EXACT same Library & Event and prompts Replace instead of duplicating blindly
    if project is not None and root.find("library") is None and final_lib_url:
        if project in list(root):
            root.remove(project)
            lib_el = ET.SubElement(root, "library", {"location": final_lib_url})
            ev_attrs = {"name": final_ev_name}
            if event_uid:
                ev_attrs["uid"] = event_uid
            ev_el = ET.SubElement(lib_el, "event", ev_attrs)
            ev_el.append(project)
    else:
        lib = root.find("library")
        if lib is not None and final_lib_url and not lib.attrib.get("location"):
            lib.attrib["location"] = final_lib_url

    fmt = formats.get(
        sequence.attrib.get("format", ""),
        {"width": 1920, "height": 1080, "frameDuration": Fraction(100, 3000), "fps": 30.0},
    )
    frame_dur: Fraction = fmt["frameDuration"]
    width = fmt["width"]
    height = fmt["height"]
    tc_start = parse_fcp_time(sequence.attrib.get("tcStart", "0s"))

    # User's exact default Custom ("自定") subtitle style:
    # Helvetica Regular 42pt, center aligned, X=0 Y=-287, white fill 100%, black outline 4.0 (-4), no shadow
    style_id_prefix = "auto_sub_ts_"

    spine = sequence.find("spine")
    if spine is None or len(spine) == 0:
        raise ValueError("專案時間軸 (spine) 是空的。")

    # Build index of primary storyline elements (skipping <transition>, which cannot host connected titles)
    spine_items = []
    cur_off = tc_start
    for elem in spine:
        if elem.tag == "transition":
            continue
        e_dur = parse_fcp_time(elem.attrib.get("duration"))
        e_off = parse_fcp_time(elem.attrib.get("offset")) if "offset" in elem.attrib else cur_off
        e_start = parse_fcp_time(elem.attrib.get("start"))
        spine_items.append({"elem": elem, "offset": e_off, "start": e_start, "duration": e_dur})
        cur_off = e_off + e_dur

    if not spine_items:
        raise ValueError("專案時間軸 (spine) 中沒有可掛載字幕的片段。")

    # Pick a high lane above any existing connected clips so we never collide
    max_lane = 0
    for item in spine_items:
        for ch in item["elem"]:
            ln = ch.attrib.get("lane")
            if ln:
                try:
                    max_lane = max(max_lane, int(ln))
                except ValueError:
                    pass
    sub_lane = str(max(1, max_lane + 1))

    # Tags that MUST come AFTER connected clips (<title>) per FCPXML DTD
    trailing_tags = {
        "marker",
        "chapter-marker",
        "rating",
        "keyword",
        "analysis-marker",
        "hidden-clip-marker",
        "audio-channel-source",
        "audio-role-source",
        "filter-video",
        "filter-video-mask",
        "filter-audio",
        "metadata",
        "reserved",
    }

    # Attach each subtitle <title> to the spine item covering its start time
    for i, seg in enumerate(segments, start=1):
        text = seg["text"].strip()
        if not text:
            continue
        seg_start = tc_start + Fraction(str(round(float(seg["start"]), 3)))
        seg_dur_sec = max(0.25, float(seg["end"]) - float(seg["start"]))
        seg_dur = Fraction(str(round(seg_dur_sec, 3)))

        # Find covering spine element
        target = spine_items[-1]
        for item in spine_items:
            if item["offset"] <= seg_start < item["offset"] + item["duration"]:
                target = item
                break
        if seg_start < spine_items[0]["offset"]:
            target = spine_items[0]

        # Local offset inside target spine element = target.start + (seg_start - target.offset)
        local_offset = target["start"] + (seg_start - target["offset"])
        if local_offset < target["start"]:
            local_offset = target["start"]

        style_id = f"{style_id_prefix}{i}"
        title_el = ET.Element(
            "title",
            {
                "ref": title_effect_id,
                "lane": sub_lane,
                "offset": format_fcp_time(local_offset, frame_dur),
                "name": f"{text[:40]} - 自定",
                "duration": format_fcp_time(seg_dur, frame_dur),
                "start": "3600s",
            },
        )
        ET.SubElement(
            title_el,
            "param",
            {
                "name": "位置",
                "key": "9999/10199/10201/1/100/101",
                "value": "0 -287",
            },
        )
        ET.SubElement(
            title_el,
            "param",
            {
                "name": "对齐",
                "key": "9999/10199/10201/2/354/1002961760/401",
                "value": "1 (居中)",
            },
        )
        ET.SubElement(
            title_el,
            "param",
            {
                "name": "Out Sequencing",
                "key": "9999/10199/10201/4/10233/201/202",
                "value": "0 (到)",
            },
        )
        text_el = ET.SubElement(title_el, "text")
        ts_el = ET.SubElement(text_el, "text-style", {"ref": style_id})
        ts_el.text = text

        ts_def = ET.SubElement(title_el, "text-style-def", {"id": style_id})
        ET.SubElement(
            ts_def,
            "text-style",
            {
                "font": "Helvetica",
                "fontSize": "42",
                "fontFace": "Regular",
                "fontColor": "1 1 1 1",
                "strokeColor": "0 0 0 1",
                "strokeWidth": "-4",
                "alignment": "center",
            },
        )

        # Insert <title> at the DTD-valid index (before markers/audio-channel-source/filters/metadata)
        parent_el = target["elem"]
        insert_idx = len(parent_el)
        for idx, child in enumerate(parent_el):
            if child.tag in trailing_tags:
                insert_idx = idx
                break
        parent_el.insert(insert_idx, title_el)

    ET.indent(root, space="    ")
    xml_body = ET.tostring(root, encoding="unicode")
    full_xml = '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE fcpxml>\n' + xml_body + "\n"
    seq_dur = float(parse_fcp_time(sequence.attrib.get("duration", "10s")))
    sub_only_xml = build_subtitle_only_fcpxml(
        segments,
        project_name=project_name,
        width=width,
        height=height,
        frame_dur=frame_dur,
        total_dur_sec=seq_dur,
    )
    return full_xml, project_name, sub_only_xml


class SubtitleHandler(BaseHTTPRequestHandler):
    def _send_json(self, code: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/health":
            self._send_json(
                200,
                {
                    "status": "ok",
                    "jobs": len(JOBS),
                    "cached_models": [m for m in ("base", "small", "medium", "large-v3") if is_model_cached(m)],
                },
            )
            return
        if self.path == "/status":
            msg = str(PROGRESS.get("message", "處理中..."))
            phase = str(PROGRESS.get("phase", "idle"))
            mdl = str(PROGRESS.get("model", ""))
            if phase == "downloading" and mdl:
                dl_mb, tot_mb = get_model_download_mb(mdl)
                pct = min(99, int(round((dl_mb / max(1, tot_mb)) * 100)))
                msg = f"首次下載 {mdl} 模型中：{dl_mb} / {tot_mb} MB（{pct}%），網路較慢可按「取消」改用已就緒的 small 模型..."
            self._send_json(200, {"phase": phase, "model": mdl, "message": msg})
            return
        self._send_json(404, {"error": "not found"})

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception as e:
            self._send_json(400, {"error": f"Invalid JSON: {e}"})
            return

        if self.path == "/preview":
            model_size = data.get("model", "small")
            lang = data.get("lang", "zh")
            library_url = data.get("library_url")
            event_name = data.get("event_name")
            event_uid = data.get("event_uid")

            try:
                if data.get("fcpxml"):
                    fcpxml_text = data["fcpxml"]
                    audio_np, meta = render_fcpxml_audio(fcpxml_text)
                    segments = transcribe_audio_array(audio_np, model_size=model_size, language=lang, traditional=True)
                    job_id = str(uuid.uuid4())[:8]
                    JOBS[job_id] = {
                        "mode": meta["mode"],
                        "original_fcpxml": fcpxml_text,
                        "media_path": meta.get("media_path"),
                        "media_info": meta.get("media_info"),
                        "project_name": meta["project_name"],
                        "library_url": library_url,
                        "event_name": event_name,
                        "event_uid": event_uid,
                        "width": meta.get("width", 1080),
                        "height": meta.get("height", 1920),
                        "frameDuration": meta.get("frameDuration", Fraction(1001, 60000)),
                        "audio_np": audio_np,
                        "duration": meta.get("duration", 0.0),
                        "segments": segments,
                    }
                elif data.get("file_path"):
                    p = Path(data["file_path"]).expanduser().resolve()
                    if not p.exists():
                        self._send_json(400, {"error": f"找不到檔案：{p}"})
                        return
                    ffmpeg_exe = get_ffmpeg_exe()
                    info = probe_video_info(p, ffmpeg_exe)
                    with tempfile.TemporaryDirectory() as tmpdir:
                        wav_path = Path(tmpdir) / "audio.wav"
                        extract_wav(p, wav_path, ffmpeg_exe)
                        audio_np = load_wav_as_float32(wav_path)
                    segments = transcribe_audio_array(audio_np, model_size=model_size, language=lang, traditional=True)
                    job_id = str(uuid.uuid4())[:8]
                    JOBS[job_id] = {
                        "mode": "single_file",
                        "original_fcpxml": None,
                        "media_path": p,
                        "media_info": info,
                        "project_name": p.stem,
                        "library_url": library_url,
                        "audio_np": audio_np,
                        "duration": info["duration"],
                        "segments": segments,
                    }
                    meta = {"project_name": p.stem, "duration": info["duration"]}
                else:
                    self._send_json(400, {"error": "請拖入 Final Cut Pro 專案／片段，或選擇影片／音訊檔。"})
                    return

                sub_only_xml = build_subtitle_only_fcpxml(
                    segments,
                    project_name=meta["project_name"],
                    width=JOBS[job_id].get("width", 1080),
                    height=JOBS[job_id].get("height", 1920),
                    frame_dur=JOBS[job_id].get("frameDuration", Fraction(1001, 60000)),
                    total_dur_sec=float(meta.get("duration", 10.0)),
                )
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "job_id": job_id,
                        "project_name": meta["project_name"],
                        "duration": round(float(meta.get("duration", 0.0)), 2),
                        "count": len(segments),
                        "segments": segments,
                        "subtitle_only_fcpxml": sub_only_xml,
                    },
                )
            except Exception as e:
                self._send_json(500, {"error": str(e)})
            return

        if self.path == "/retranscribe":
            job_id = data.get("job_id")
            model_size = data.get("model", "small")
            lang = data.get("lang", "zh")
            if not job_id or job_id not in JOBS:
                self._send_json(400, {"error": "找不到先前的工作快取，請重新拖入專案。"})
                return
            job = JOBS[job_id]
            try:
                segments = transcribe_audio_array(
                    job["audio_np"], model_size=model_size, language=lang, traditional=True
                )
                job["segments"] = segments
                sub_only_xml = build_subtitle_only_fcpxml(
                    segments,
                    project_name=job["project_name"],
                    width=job.get("width", 1080),
                    height=job.get("height", 1920),
                    frame_dur=job.get("frameDuration", Fraction(1001, 60000)),
                    total_dur_sec=float(job.get("duration", 10.0)),
                )
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "job_id": job_id,
                        "project_name": job["project_name"],
                        "duration": round(float(job.get("duration", 0.0)), 2),
                        "count": len(segments),
                        "segments": segments,
                        "subtitle_only_fcpxml": sub_only_xml,
                    },
                )
            except Exception as e:
                self._send_json(500, {"error": str(e)})
            return

        if self.path == "/apply":
            job_id = data.get("job_id")
            if not job_id or job_id not in JOBS:
                self._send_json(400, {"error": "找不到預覽工作，請重新拖入專案。"})
                return

            job = JOBS[job_id]
            segments = data.get("segments", job["segments"])
            open_fcp = bool(data.get("open_fcp", True))
            replace_existing = bool(data.get("replace_existing", True))

            OUT_BASE.mkdir(parents=True, exist_ok=True)
            safe_name = re.sub(r'[/:\\*?<>|"]', "_", job["project_name"]).strip() or "subtitled"
            out_srt = OUT_BASE / f"{safe_name}.srt"
            out_fcpxml = OUT_BASE / f"{safe_name}_subtitled.fcpxml"

            try:
                write_srt(segments, out_srt)

                if job["mode"] == "sequence" and job["original_fcpxml"]:
                    new_xml, _, sub_only_xml = inject_subtitles_into_fcpxml(
                        job["original_fcpxml"],
                        segments,
                        library_url=job.get("library_url"),
                        event_name=job.get("event_name"),
                        event_uid=job.get("event_uid"),
                        replace_existing=replace_existing,
                    )
                    out_fcpxml.write_text(new_xml, encoding="utf-8")
                else:
                    write_fcpxml(
                        segments,
                        out_fcpxml,
                        f"{job['project_name']} (字幕)",
                        job["media_path"],
                        job["media_info"],
                    )
                    new_xml = out_fcpxml.read_text(encoding="utf-8")
                    sub_only_xml = build_subtitle_only_fcpxml(
                        segments,
                        project_name=job["project_name"],
                        width=job.get("width", 1080),
                        height=job.get("height", 1920),
                        frame_dur=job.get("frameDuration", Fraction(1001, 60000)),
                        total_dur_sec=float(job.get("duration", 10.0)),
                    )

                if open_fcp:
                    subprocess.run(["open", "-a", "Final Cut Pro", str(out_fcpxml)], check=False)

                self._send_json(
                    200,
                    {
                        "ok": True,
                        "count": len(segments),
                        "project_name": job["project_name"],
                        "srt_path": str(out_srt),
                        "fcpxml_path": str(out_fcpxml),
                        "fcpxml": new_xml,
                        "subtitle_only_fcpxml": sub_only_xml,
                    },
                )
            except Exception as e:
                self._send_json(500, {"error": str(e)})
            return

        self._send_json(404, {"error": "not found"})

    def log_message(self, format, *args):
        pass


def main():
    server = ThreadingHTTPServer((HOST, PORT), SubtitleHandler)
    print(f"FCP Auto Subtitle server listening on http://{HOST}:{PORT}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
