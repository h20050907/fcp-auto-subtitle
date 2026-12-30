#!/usr/bin/env python3
"""
Final Cut Pro Auto-Subtitle Pipeline
- Extracts audio via bundled ffmpeg (imageio-ffmpeg)
- Transcribes locally with faster-whisper
- Converts to Taiwan Traditional Chinese via OpenCC (s2twp)
- Outputs both .srt and .fcpxml (editable Basic Title layers for Final Cut Pro)
"""

import argparse
import html
import os
import re
import subprocess
import sys
import tempfile
import urllib.parse
import wave
import xml.etree.ElementTree as ET
from pathlib import Path

import imageio_ffmpeg
import numpy as np
from faster_whisper import WhisperModel
from opencc import OpenCC


BASIC_TITLE_UID = ".../Titles.localized/Bumper:Opener.localized/Basic Title.localized/Basic Title.moti"
CUSTOM_TITLE_UID = ".../Titles.localized/Build In:Out.localized/Custom.localized/Custom.moti"


def get_ffmpeg_exe() -> str:
    return imageio_ffmpeg.get_ffmpeg_exe()


def probe_video_info(media_path: Path, ffmpeg_exe: str) -> dict:
    """Probe resolution, fps, and duration using ffmpeg stderr output."""
    cmd = [ffmpeg_exe, "-i", str(media_path)]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    stderr = proc.stderr

    info = {"width": 1920, "height": 1080, "fps": 30.0, "duration": 0.0, "has_video": False}

    dur_match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", stderr)
    if dur_match:
        h, m, s = int(dur_match.group(1)), int(dur_match.group(2)), float(dur_match.group(3))
        info["duration"] = h * 3600 + m * 60 + s

    vid_match = re.search(r"Video:.*?,\s*(\d{3,5})x(\d{3,5}).*?(\d+(?:\.\d+)?)\s*fps", stderr)
    if vid_match:
        info["has_video"] = True
        info["width"] = int(vid_match.group(1))
        info["height"] = int(vid_match.group(2))
        info["fps"] = float(vid_match.group(3))

    return info


def extract_wav(media_path: Path, wav_path: Path, ffmpeg_exe: str) -> None:
    cmd = [
        ffmpeg_exe,
        "-y",
        "-i",
        str(media_path),
        "-vn",
        "-acodec",
        "pcm_s16le",
        "-ar",
        "16000",
        "-ac",
        "1",
        str(wav_path),
    ]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


def format_srt_time(seconds: float) -> str:
    ms = max(0, int(round(seconds * 1000)))
    h = ms // 3600000
    ms %= 3600000
    m = ms // 60000
    ms %= 60000
    s = ms // 1000
    ms %= 1000
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def frame_rational(seconds: float, fps: float = 30.0) -> str:
    """Snap seconds to frame boundary and return FCPXML rational string."""
    if abs(fps - 29.97) < 0.01:
        frame_dur_num, timebase = 1001, 30000
    elif abs(fps - 23.976) < 0.01:
        frame_dur_num, timebase = 1001, 24000
    elif abs(fps - 59.94) < 0.01:
        frame_dur_num, timebase = 1001, 60000
    else:
        fps_int = max(1, int(round(fps)))
        frame_dur_num, timebase = 100, fps_int * 100

    frames = max(0, int(round(seconds * (timebase / frame_dur_num))))
    if frames == 0:
        return "0s"
    return f"{frames * frame_dur_num}/{timebase}s"


def get_frame_duration_str(fps: float = 30.0) -> str:
    if abs(fps - 29.97) < 0.01:
        return "1001/30000s"
    if abs(fps - 23.976) < 0.01:
        return "1001/24000s"
    if abs(fps - 59.94) < 0.01:
        return "1001/60000s"
    fps_int = max(1, int(round(fps)))
    return f"100/{fps_int * 100}s"


def write_srt(segments: list[dict], out_srt: Path) -> None:
    lines = []
    for idx, seg in enumerate(segments, start=1):
        start = format_srt_time(seg["start"])
        end = format_srt_time(seg["end"])
        lines.append(f"{idx}\n{start} --> {end}\n{seg['text']}\n")
    out_srt.write_text("\n".join(lines), encoding="utf-8")


def write_fcpxml(
    segments: list[dict],
    out_fcpxml: Path,
    project_name: str,
    media_path: Path | None,
    media_info: dict,
) -> None:
    fps = media_info["fps"]
    width = media_info["width"]
    height = media_info["height"]
    frame_dur = get_frame_duration_str(fps)

    total_sec = media_info["duration"]
    if segments:
        total_sec = max(total_sec, segments[-1]["end"] + 0.5)
    if total_sec <= 0:
        total_sec = 10.0

    total_dur_str = frame_rational(total_sec, fps)

    asset_xml = ""
    spine_open = ""
    spine_close = ""

    if media_path and media_path.exists():
        file_url = "file://" + urllib.parse.quote(str(media_path.resolve()))
        has_vid = "1" if media_info["has_video"] else "0"
        asset_xml = (
            f'        <asset id="r3" name="{html.escape(media_path.name)}" '
            f'start="0s" duration="{total_dur_str}" hasVideo="{has_vid}" hasAudio="1" '
            f'format="r1" audioSources="1" audioChannels="2" audioRate="48000">\n'
            f'            <media-rep kind="original-media" src="{html.escape(file_url)}"/>\n'
            f'        </asset>\n'
        )
        spine_open = (
            f'                    <asset-clip ref="r3" offset="0s" name="{html.escape(media_path.stem)}" '
            f'duration="{total_dur_str}" format="r1" tcFormat="NDF">\n'
        )
        spine_close = "                    </asset-clip>\n"
    else:
        spine_open = (
            f'                    <gap name="Gap" offset="0s" duration="{total_dur_str}" start="3600s">\n'
        )
        spine_close = "                    </gap>\n"

    titles_xml = []
    for i, seg in enumerate(segments, start=1):
        start_s = seg["start"]
        dur_s = max(0.2, seg["end"] - seg["start"])
        offset_str = frame_rational(start_s, fps)
        dur_str = frame_rational(dur_s, fps)
        escaped_text = html.escape(seg["text"])
        style_id = f"ts{i}"

        title_block = (
            f'                        <title ref="r2" lane="1" offset="{offset_str}" '
            f'name="{escaped_text[:40]} - 自定" duration="{dur_str}" start="3600s">\n'
            f'                            <param name="位置" key="9999/10199/10201/1/100/101" value="0 -287"/>\n'
            f'                            <param name="对齐" key="9999/10199/10201/2/354/1002961760/401" value="1 (居中)"/>\n'
            f'                            <param name="Out Sequencing" key="9999/10199/10201/4/10233/201/202" value="0 (到)"/>\n'
            f'                            <text>\n'
            f'                                <text-style ref="{style_id}">{escaped_text}</text-style>\n'
            f'                            </text>\n'
            f'                            <text-style-def id="{style_id}">\n'
            f'                                <text-style font="Helvetica" fontSize="42" fontFace="Regular" '
            f'fontColor="1 1 1 1" strokeColor="0 0 0 1" strokeWidth="-4" alignment="center"/>\n'
            f'                            </text-style-def>\n'
            f'                        </title>'
        )
        titles_xml.append(title_block)

    fcpxml_content = f'''<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE fcpxml>
<fcpxml version="1.10">
    <resources>
        <format id="r1" name="FFVideoFormat{height}p{int(round(fps))}" frameDuration="{frame_dur}" width="{width}" height="{height}" colorSpace="1-1-1 (Rec. 709)"/>
        <effect id="r2" name="自定" uid="{CUSTOM_TITLE_UID}"/>
{asset_xml}    </resources>
    <library>
        <event name="Auto Subtitles">
            <project name="{html.escape(project_name)}">
                <sequence format="r1" duration="{total_dur_str}" tcStart="0s" tcFormat="NDF" audioLayout="stereo" audioRate="48k">
                    <spine>
{spine_open}{chr(10).join(titles_xml)}
{spine_close}                    </spine>
                </sequence>
            </project>
        </event>
    </library>
</fcpxml>
'''
    out_fcpxml.write_text(fcpxml_content, encoding="utf-8")


def load_wav_as_float32(wav_path: Path) -> np.ndarray:
    """Load 16kHz mono PCM16 WAV into float32 numpy array normalized to [-1, 1]."""
    with wave.open(str(wav_path), "rb") as wf:
        frames = wf.readframes(wf.getnframes())
    return np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0


def split_words_into_subtitles(words: list, max_chars: int = 18) -> list[dict]:
    """Group word-level timestamps into readable subtitle lines."""
    if not words:
        return []
    chunks = []
    cur_text = ""
    cur_start = None
    cur_end = None

    for w in words:
        token = w.word
        if cur_start is None:
            cur_start = float(w.start)
        cur_text += token
        cur_end = float(w.end)

        stripped = cur_text.strip()
        ends_punct = stripped.endswith(("，", "。", "！", "？", ",", ".", "!", "?", "、", "；"))
        if len(stripped) >= max_chars or (ends_punct and len(stripped) >= 6):
            cleaned = stripped.rstrip("，,、。")
            if cleaned:
                chunks.append({"start": cur_start, "end": cur_end, "text": cleaned})
            cur_text = ""
            cur_start = None
            cur_end = None

    if cur_text.strip():
        cleaned = cur_text.strip().rstrip("，,、。")
        if cleaned:
            chunks.append({"start": cur_start, "end": cur_end, "text": cleaned})
    return chunks


def transcribe_media(
    media_path: Path,
    model_size: str = "small",
    language: str = "zh",
    traditional: bool = True,
    max_chars: int = 18,
) -> tuple[list[dict], dict]:
    ffmpeg_exe = get_ffmpeg_exe()
    info = probe_video_info(media_path, ffmpeg_exe)

    with tempfile.TemporaryDirectory() as tmpdir:
        wav_path = Path(tmpdir) / "audio.wav"
        extract_wav(media_path, wav_path, ffmpeg_exe)
        audio_np = load_wav_as_float32(wav_path)

        model = WhisperModel(model_size, device="cpu", compute_type="int8")
        raw_segments, _ = model.transcribe(
            audio_np,
            language=language if language != "auto" else None,
            vad_filter=True,
            beam_size=5,
            word_timestamps=True,
        )

        cc = OpenCC("s2twp") if traditional else None
        segments = []
        for seg in raw_segments:
            if getattr(seg, "words", None):
                sub_chunks = split_words_into_subtitles(seg.words, max_chars=max_chars)
            else:
                text = seg.text.strip()
                sub_chunks = [{"start": float(seg.start), "end": float(seg.end), "text": text}] if text else []

            for ch in sub_chunks:
                txt = cc.convert(ch["text"]) if cc else ch["text"]
                if txt:
                    segments.append({"start": ch["start"], "end": ch["end"], "text": txt})

    return segments, info


def main() -> int:
    parser = argparse.ArgumentParser(description="Transcribe video/audio and export .srt + .fcpxml for Final Cut Pro.")
    parser.add_argument("input", help="Path to video or audio file")
    parser.add_argument("--model", default="small", help="Whisper model size: tiny, base, small, medium, large-v3 (default: small)")
    parser.add_argument("--lang", default="zh", help="Language code (default: zh, use 'auto' for auto-detect)")
    parser.add_argument("--no-trad", action="store_true", help="Keep output as-is without s2twp Traditional Chinese conversion")
    parser.add_argument("--out-dir", default=None, help="Output directory (defaults to input file's directory)")
    parser.add_argument("--open-fcp", action="store_true", help="Automatically open the generated .fcpxml in Final Cut Pro")
    args = parser.parse_args()

    media_path = Path(args.input).expanduser().resolve()
    if not media_path.exists():
        print(f"Error: File not found: {media_path}", file=sys.stderr)
        return 1

    out_dir = Path(args.out_dir).expanduser().resolve() if args.out_dir else media_path.parent
    out_dir.mkdir(parents=True, exist_ok=True)

    stem = media_path.stem
    out_srt = out_dir / f"{stem}.srt"
    out_fcpxml = out_dir / f"{stem}_subtitled.fcpxml"

    print(f"[1/3] Extracting audio & transcribing ({args.model}, lang={args.lang})...")
    segments, info = transcribe_media(
        media_path,
        model_size=args.model,
        language=args.lang,
        traditional=not args.no_trad,
    )
    print(f"      Detected {len(segments)} subtitle segments.")

    print(f"[2/3] Writing SRT -> {out_srt}")
    write_srt(segments, out_srt)

    print(f"[3/3] Writing FCPXML -> {out_fcpxml}")
    write_fcpxml(segments, out_fcpxml, f"{stem} (Subtitled)", media_path, info)

    if args.open_fcp:
        print("Opening in Final Cut Pro...")
        subprocess.run(["open", "-a", "Final Cut Pro", str(out_fcpxml)], check=False)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
