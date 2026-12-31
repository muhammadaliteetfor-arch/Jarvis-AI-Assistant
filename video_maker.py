"""JARVIS YouTube Shorts Quran video system (H.264 + AAC, 1080x1920, 30 fps).

Key guarantees:
    - Verbatim Quran text ONLY via `quran_source.get_ayah()`. Never generated or edited.
    - NEVER downloads third-party Quran recitation audio.
    - Optional user recitation audio is checked with `ffprobe`: refuses to cut it
      if longer than `duration`, and mixes it clearly louder than background audio.
    - Background audio ONLY from `background_audio/` with verified public-YouTube
      license sidecar `.json` (CC0, CC BY, Pixabay License, YouTube Audio Library).
    - NEVER uploads automatically. Returns finished video path, title, description,
      tags, and source list for human approval first.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import shutil
import subprocess
import tempfile
import textwrap
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

import background_audio
import quran_source

# ==============================================================================
# CENTRALIZED FORMAT & RENDER SETTINGS (edit in one place)
# ==============================================================================
VIDEO_CONFIG: Dict[str, Any] = {
    "width": 1080,
    "height": 1920,
    "fps": 30,
    "video_codec": "libx264",
    "pixel_format": "yuv420p",
    "audio_codec": "aac",
    "audio_bitrate": "192k",
    "background_volume": 0.18,       # 18% low background volume
    "recitation_volume": 1.00,       # Clearly louder than background
    "fade_in_s": 1.2,
    "fade_out_s": 1.5,
    "hook_duration_s": 2.6,          # First 2–3 seconds grab attention immediately
    "channel_handle": "@AlQuran571",
    "output_dir": os.path.join(os.path.dirname(os.path.abspath(__file__)), "output"),
    "log_filename": "video_log.json",
}

# Subtle style variations so videos are never mass-produced identical copies.
STYLE_VARIANTS: Tuple[Dict[str, Tuple[int, int, int]], ...] = (
    {"top": (8, 12, 18), "bottom": (14, 34, 30), "accent": (218, 184, 82), "text": (248, 246, 238)},
    {"top": (12, 10, 20), "bottom": (22, 20, 40), "accent": (205, 178, 118), "text": (246, 244, 240)},
    {"top": (10, 14, 16), "bottom": (18, 30, 38), "accent": (180, 204, 188), "text": (245, 247, 245)},
    {"top": (16, 12, 10), "bottom": (30, 24, 20), "accent": (222, 186, 108), "text": (249, 245, 236)},
)

_WINDOWS_ARABIC_FONTS: Tuple[str, ...] = (
    r"C:\Windows\Fonts\tahoma.ttf",
    r"C:\Windows\Fonts\arial.ttf",
    r"C:\Windows\Fonts\segoeui.ttf",
)

ALLOWED_AUDIO_EXTS: Tuple[str, ...] = background_audio.ALLOWED_AUDIO_EXTENSIONS


class VideoMakerError(RuntimeError):
    """Raised when video creation, audio validation, or encoding fails."""


# ==============================================================================
# FFMPEG / FFPROBE DISCOVERY (also finds WinGet installs before shell restart)
# ==============================================================================
def _find_binary(name: str) -> Optional[str]:
    found = shutil.which(name)
    if found:
        return found
    local_app = os.environ.get("LOCALAPPDATA", "")
    if local_app:
        pkg_root = os.path.join(local_app, "Microsoft", "WinGet", "Packages")
        if os.path.isdir(pkg_root):
            target = f"{name}.exe".lower()
            for root, _dirs, files in os.walk(pkg_root):
                for fn in files:
                    if fn.lower() == target:
                        return os.path.join(root, fn)
    return None


def _get_audio_duration_s(audio_path: str) -> float:
    ffprobe = _find_binary("ffprobe")
    if not ffprobe:
        raise VideoMakerError("ffprobe is required to measure recitation audio duration.")
    proc = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            audio_path,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        raise VideoMakerError(f"Could not read duration of audio file: {audio_path}")
    return float(proc.stdout.strip())


# ==============================================================================
# TEXT SHAPING & FRAME RENDERING
# ==============================================================================
def _load_font(size: int, path: Optional[str] = None) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = ([path] if path else []) + list(_WINDOWS_ARABIC_FONTS)
    for fp in candidates:
        if fp and os.path.isfile(fp):
            try:
                return ImageFont.truetype(fp, size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def _shape_rtl(text: str) -> str:
    """Join Arabic/Urdu letters properly for Pillow when arabic-reshaper & python-bidi are installed."""
    raw = str(text or "")
    try:
        import arabic_reshaper
        from bidi.algorithm import get_display

        return get_display(arabic_reshaper.reshape(raw))
    except ImportError:
        return raw


def _make_dark_background(width: int, height: int, style: Dict[str, Tuple[int, int, int]]) -> Image.Image:
    y = np.linspace(0.0, 1.0, height, dtype=np.float32)[:, None]
    top = np.array(style["top"], dtype=np.float32)
    bot = np.array(style["bottom"], dtype=np.float32)
    grad = (top * (1.0 - y[..., None]) + bot * y[..., None]).astype(np.uint8)
    arr = np.repeat(grad, width, axis=1)
    img = Image.fromarray(arr, mode="RGB")
    draw = ImageDraw.Draw(img)
    accent = style["accent"]
    draw.rectangle([48, 48, width - 48, height - 48], outline=accent, width=2)
    return img


def _default_hook_for_ayah(ayah: Dict[str, Any]) -> str:
    """Honest, respectful hook question referencing the ayah (never altering Quran text)."""
    return f"Pause for a moment — listen to Surah {ayah['surah_name']} ({ayah['surah_number']}:{ayah['ayah_number']})"


def _render_slide(
    ayah: Dict[str, Any],
    style: Dict[str, Tuple[int, int, int]],
    hook_text: str,
    mode: str = "ayah",
    reflection_text: str = "",
) -> np.ndarray:
    """Render a vertical 1080x1920 BGR frame for OpenCV encoding."""
    w, h = int(VIDEO_CONFIG["width"]), int(VIDEO_CONFIG["height"])
    img = _make_dark_background(w, h, style)
    draw = ImageDraw.Draw(img)

    accent = style["accent"]
    text_color = style["text"]
    muted = (192, 200, 198)

    font_hook = _load_font(48)
    font_arabic = _load_font(68)
    font_urdu = _load_font(42)
    font_ref = _load_font(38)
    font_small = _load_font(28)

    # Bottom reference (always shown cleanly on main ayah slide)
    ref_line = f"Surah {ayah['surah_name']}  •  Ayah {ayah['surah_number']}:{ayah['ayah_number']}"
    draw.text((w // 2, h - 220), ref_line, font=font_ref, fill=accent, anchor="mm")
    draw.text((w // 2, h - 155), f"Translation: {ayah['translator_name']}", font=font_small, fill=muted, anchor="mm")
    draw.text((w // 2, h - 105), VIDEO_CONFIG["channel_handle"], font=font_small, fill=accent, anchor="mm")

    if mode == "hook":
        # Grab attention immediately (first 2–3 seconds) with key readable text on screen.
        lines = textwrap.wrap(hook_text.strip(), width=26)
        y = h // 2 - (len(lines) * 38)
        for line in lines:
            draw.text((w // 2, y), _shape_rtl(line), font=font_hook, fill=text_color, anchor="mm")
            y += 74
        draw.line([(w // 2 - 140, y + 30), (w // 2 + 140, y + 30)], fill=accent, width=3)
    elif mode == "reflection":
        lines = textwrap.wrap(reflection_text.strip(), width=30)
        y = h // 2 - (len(lines) * 32)
        for line in lines:
            draw.text((w // 2, y), _shape_rtl(line), font=font_urdu, fill=text_color, anchor="mm")
            y += 66
    else:
        # Large centered Arabic text (properly joined) + Urdu translation below it.
        ara_lines = textwrap.wrap(str(ayah["arabic_text"]).strip(), width=28)
        y = 480
        for line in ara_lines:
            draw.text((w // 2, y), _shape_rtl(line), font=font_arabic, fill=text_color, anchor="mm")
            y += 108

        y += 45
        draw.line([(w // 2 - 150, y), (w // 2 + 150, y)], fill=accent, width=2)
        y += 85

        tr_lines = textwrap.wrap(str(ayah["translation"]).strip(), width=36)
        for line in tr_lines:
            draw.text((w // 2, y), _shape_rtl(line), font=font_urdu, fill=text_color, anchor="mm")
            y += 72

    return cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)


# ==============================================================================
# VIDEO LOGGING & YOUTUBE PERFORMANCE READBACK
# ==============================================================================
def _log_path(output_dir: str) -> str:
    return os.path.join(output_dir, VIDEO_CONFIG["log_filename"])


def log_video_record(entry: Dict[str, Any], output_dir: Optional[str] = None) -> str:
    out_dir = output_dir or VIDEO_CONFIG["output_dir"]
    os.makedirs(out_dir, exist_ok=True)
    lp = _log_path(out_dir)
    records: List[Dict[str, Any]] = []
    if os.path.isfile(lp):
        try:
            with open(lp, "r", encoding="utf-8") as fh:
                loaded = json.load(fh)
            if isinstance(loaded, list):
                records = loaded
        except Exception:
            records = []
    records.append(entry)
    with open(lp, "w", encoding="utf-8") as fh:
        json.dump(records, fh, ensure_ascii=False, indent=2)
    return lp


def analyze_video_log_performance(
    output_dir: Optional[str] = None,
    youtube: Optional[Any] = None,
) -> Dict[str, Any]:
    """Read views for logged videos that have a `video_id` and compare hooks/durations."""
    lp = _log_path(output_dir or VIDEO_CONFIG["output_dir"])
    if not os.path.isfile(lp):
        return {"ok": False, "message": "No video log found yet.", "videos": []}
    with open(lp, "r", encoding="utf-8") as fh:
        records = json.load(fh)
    ids = [str(r.get("video_id") or "").strip() for r in records if r.get("video_id")]
    if not ids:
        return {
            "ok": True,
            "message": "Videos are logged locally, but none have been uploaded with a video_id yet.",
            "videos": records,
        }
    if youtube is None:
        import youtube_auth

        youtube = youtube_auth.get_youtube_service()
    resp = youtube.videos().list(part="statistics,snippet", id=",".join(ids[:50])).execute()
    stats_map = {
        v["id"]: {
            "views": int((v.get("statistics") or {}).get("viewCount") or 0),
            "likes": int((v.get("statistics") or {}).get("likeCount") or 0),
            "comments": int((v.get("statistics") or {}).get("commentCount") or 0),
        }
        for v in resp.get("items") or []
    }
    enriched = []
    for r in records:
        item = dict(r)
        vid = r.get("video_id")
        if vid and vid in stats_map:
            item.update(stats_map[vid])
        enriched.append(item)
    return {"ok": True, "videos": enriched}


# ==============================================================================
# METADATA BUILDER (honest, policy-compliant, no misleading clickbait)
# ==============================================================================
def build_youtube_metadata(
    ayah: Dict[str, Any],
    hook_text: str,
    bg_track: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    title = f"Surah {ayah['surah_name']} {ayah['surah_number']}:{ayah['ayah_number']} — Quran Reflection #shorts"
    if len(title) > 100:
        title = title[:97].rstrip() + "..."

    sources = [
        f"Quran Text & Translation: {ayah.get('source_api', 'https://api.alquran.cloud/v1')}",
    ]
    desc_lines = [
        hook_text.strip(),
        "",
        f"Surah {ayah['surah_name']} ({ayah['surah_name_arabic']}) — Ayah {ayah['surah_number']}:{ayah['ayah_number']}",
        f"Translation: {ayah['translator_name']}",
        f"Source: {ayah.get('source_api', 'https://api.alquran.cloud/v1')}",
    ]
    attr_line = background_audio.format_audio_attribution(bg_track)
    if attr_line:
        desc_lines.append(attr_line)
        sources.append(attr_line)
    desc_lines.extend([
        "",
        "#Quran #QuranShorts #Surah" + ayah["surah_name"].replace("-", "").replace(" ", "") + " #AlQuran571 #IslamicReminder",
    ])
    tags = [
        "Quran",
        f"Surah {ayah['surah_name']}",
        f"Surah {ayah['surah_number']} Ayah {ayah['ayah_number']}",
        "Quran translation Urdu",
        "Islamic reminder",
        "Quran Shorts",
        "Al Quran 571",
    ]
    return {
        "title": title,
        "description": "\n".join(desc_lines)[:5000],
        "tags": tags,
        "sources": sources,
    }


# ==============================================================================
# MAIN PUBLIC ENTRY POINT: make_video(surah, ayah, duration)
# ==============================================================================
def make_video(
    surah: int,
    ayah: int,
    duration: float = 15.0,
    hook: Optional[str] = None,
    reflection: Optional[str] = None,
    mood: str = "calm",
    recitation_path: Optional[str] = None,
    has_written_audio_permission: bool = False,
    style_index: Optional[int] = None,
    output_dir: Optional[str] = None,
    output_filename: Optional[str] = None,
    ayah_data: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Build a vertical 1080x1920 30fps H.264/AAC MP4 YouTube Short for a Quran ayah.

    Does NOT upload anything automatically. Returns a full review bundle
    (video path, title, description, tags, sources) for user approval first.
    """
    dur = float(duration)
    if dur < 5.0:
        raise ValueError("duration must be at least 5 seconds.")

    ffmpeg_bin = _find_binary("ffmpeg")
    if not ffmpeg_bin:
        raise VideoMakerError("ffmpeg was not found on PATH or in WinGet packages.")

    # Strict recitation safety checks BEFORE rendering anything.
    resolved_recitation: Optional[str] = None
    if recitation_path:
        if not has_written_audio_permission:
            raise VideoMakerError(
                "Refusing to attach recitation audio without written permission "
                "(pass has_written_audio_permission=True)."
            )
        resolved_recitation = os.path.abspath(str(recitation_path).strip())
        if not os.path.isfile(resolved_recitation):
            raise VideoMakerError(f"Recitation audio file not found: {recitation_path}")
        ext = os.path.splitext(resolved_recitation)[1].lower()
        if ext not in ALLOWED_AUDIO_EXTS:
            raise VideoMakerError(f"Unsupported audio format '{ext}'. Allowed: {ALLOWED_AUDIO_EXTS}")
        rec_dur = _get_audio_duration_s(resolved_recitation)
        if rec_dur > dur + 0.25:
            raise VideoMakerError(
                f"Your recitation audio ({rec_dur:.1f}s) is longer than the requested video "
                f"duration ({dur:.1f}s). I will not cut it in the middle — please pass "
                f"duration >= {rec_dur:.1f}s (or trim the audio yourself)."
            )

    # Fetch verbatim ayah strictly from quran_source.get_ayah()
    ayah_rec = ayah_data if ayah_data is not None else quran_source.get_ayah(int(surah), int(ayah))
    hook_text = (hook or "").strip() or _default_hook_for_ayah(ayah_rec)

    # Pick licensed background audio from cache, or fetch a verified CC0/CC-BY track via Openverse.
    bg_track = background_audio.get_or_fetch_background_audio(mood=mood)

    # Vary visual style across videos to avoid identical mass-produced look.
    out_dir = output_dir or VIDEO_CONFIG["output_dir"]
    os.makedirs(out_dir, exist_ok=True)
    if style_index is None:
        lp = _log_path(out_dir)
        count = 0
        if os.path.isfile(lp):
            try:
                with open(lp, "r", encoding="utf-8") as fh:
                    count = len(json.load(fh))
            except Exception:
                count = 0
        style_index = count % len(STYLE_VARIANTS)
    style = STYLE_VARIANTS[int(style_index) % len(STYLE_VARIANTS)]

    fps = int(VIDEO_CONFIG["fps"])
    w, h = int(VIDEO_CONFIG["width"]), int(VIDEO_CONFIG["height"])
    total_frames = int(round(dur * fps))

    # Pacing by duration:
    #   10–15s: Hook (2.6s) -> One focused ayah idea (smooth loop back to start)
    #   30s+:   Hook (2.6s) -> Ayah + translation -> Short reflection/end line
    hook_frames = min(total_frames // 3, int(round(VIDEO_CONFIG["hook_duration_s"] * fps)))
    use_reflection = dur >= 25.0 and bool(reflection and reflection.strip())
    refl_frames = int(round(min(6.0, dur * 0.22) * fps)) if use_reflection else 0
    ayah_frames = max(1, total_frames - hook_frames - refl_frames)

    frame_hook = _render_slide(ayah_rec, style, hook_text, mode="hook")
    frame_ayah = _render_slide(ayah_rec, style, hook_text, mode="ayah")
    frame_refl = (
        _render_slide(ayah_rec, style, hook_text, mode="reflection", reflection_text=reflection or "")
        if use_reflection
        else None
    )

    filename = output_filename or f"surah_{ayah_rec['surah_number']}_ayah_{ayah_rec['ayah_number']}_{int(round(dur))}s.mp4"
    out_path = os.path.abspath(os.path.join(out_dir, filename))

    with tempfile.TemporaryDirectory() as tmp:
        raw_vid = os.path.join(tmp, "raw.mp4")
        writer = cv2.VideoWriter(raw_vid, cv2.VideoWriter_fourcc(*"mp4v"), float(fps), (w, h))
        if not writer.isOpened():
            raise VideoMakerError("Could not initialize OpenCV VideoWriter.")
        try:
            for _ in range(hook_frames):
                writer.write(frame_hook)
            for _ in range(ayah_frames):
                writer.write(frame_ayah)
            if frame_refl is not None:
                for _ in range(refl_frames):
                    writer.write(frame_refl)
        finally:
            writer.release()

        # Re-encode to YouTube Shorts standard: H.264 (libx264, yuv420p) + AAC audio with fades.
        fade_in = float(VIDEO_CONFIG["fade_in_s"])
        fade_out_start = max(0.0, dur - float(VIDEO_CONFIG["fade_out_s"]))
        bg_vol = float(VIDEO_CONFIG["background_volume"])
        rec_vol = float(VIDEO_CONFIG["recitation_volume"])

        cmd = [ffmpeg_bin, "-y", "-i", raw_vid]
        if resolved_recitation and bg_track:
            cmd.extend(["-i", resolved_recitation, "-stream_loop", "-1", "-i", bg_track["file_path"]])
            filter_complex = (
                f"[1:a]volume={rec_vol:.2f},apad[rec];"
                f"[2:a]loudnorm=I=-16:TP=-1.5:LRA=11,volume={bg_vol:.2f},"
                f"afade=t=in:st=0:d={fade_in:.2f},"
                f"afade=t=out:st={fade_out_start:.2f}:d={VIDEO_CONFIG['fade_out_s']:.2f}[bg];"
                f"[rec][bg]amix=inputs=2:duration=first:dropout_transition=2[aout]"
            )
            cmd.extend(["-filter_complex", filter_complex, "-map", "0:v:0", "-map", "[aout]"])
        elif resolved_recitation:
            cmd.extend(["-i", resolved_recitation])
            filter_complex = (
                f"[1:a]volume={rec_vol:.2f},afade=t=in:st=0:d=0.4,"
                f"afade=t=out:st={max(0.0, dur - 0.8):.2f}:d=0.8[aout]"
            )
            cmd.extend(["-filter_complex", filter_complex, "-map", "0:v:0", "-map", "[aout]"])
        elif bg_track:
            cmd.extend(["-stream_loop", "-1", "-i", bg_track["file_path"]])
            filter_complex = (
                f"[1:a]loudnorm=I=-16:TP=-1.5:LRA=11,volume={bg_vol:.2f},"
                f"afade=t=in:st=0:d={fade_in:.2f},"
                f"afade=t=out:st={fade_out_start:.2f}:d={VIDEO_CONFIG['fade_out_s']:.2f}[aout]"
            )
            cmd.extend(["-filter_complex", filter_complex, "-map", "0:v:0", "-map", "[aout]"])
        else:
            # Silent AAC stream so output is strictly H.264 + AAC MP4 ready for YouTube Shorts.
            cmd.extend(["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100"])
            cmd.extend(["-map", "0:v:0", "-map", "1:a:0"])

        cmd.extend([
            "-t", f"{dur:.3f}",
            "-c:v", VIDEO_CONFIG["video_codec"],
            "-pix_fmt", VIDEO_CONFIG["pixel_format"],
            "-r", str(fps),
            "-c:a", VIDEO_CONFIG["audio_codec"],
            "-b:a", VIDEO_CONFIG["audio_bitrate"],
            "-movflags", "+faststart",
            out_path,
        ])
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            raise VideoMakerError(f"ffmpeg encoding failed: {proc.stderr.strip()[-500:]}")

    metadata = build_youtube_metadata(ayah_rec, hook_text, bg_track=bg_track)
    log_entry = {
        "ayah": f"{ayah_rec['surah_number']}:{ayah_rec['ayah_number']}",
        "surah_name": ayah_rec["surah_name"],
        "duration_s": dur,
        "hook": hook_text,
        "style_index": style_index,
        "background_audio": bg_track["title"] if bg_track else "none (no verified licensed track cached)",
        "recitation_attached": bool(resolved_recitation),
        "output_path": out_path,
        "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "upload_time": None,
        "video_id": None,
        "approved_for_upload": False,
    }
    log_video_record(log_entry, output_dir=out_dir)

    return {
        "ok": True,
        "video_path": out_path,
        "duration_s": dur,
        "resolution": f"{w}x{h}",
        "fps": fps,
        "codec": "H.264 / AAC",
        "recitation_attached": bool(resolved_recitation),
        "background_audio": bg_track,
        "title": metadata["title"],
        "description": metadata["description"],
        "tags": metadata["tags"],
        "sources": metadata["sources"],
        "file_size_bytes": os.path.getsize(out_path),
        "approved_for_upload": False,
    }


def _main() -> int:
    parser = argparse.ArgumentParser(description="Build a YouTube Shorts Quran Ayah video (approval required before upload).")
    parser.add_argument("--surah", type=int, default=2, help="Surah number (1-114)")
    parser.add_argument("--ayah", type=int, default=115, help="Ayah number")
    parser.add_argument("--duration", type=float, default=15.0, help="Duration in seconds (e.g. 10, 15, 30)")
    parser.add_argument("--hook", default=None, help="Short honest hook text for first 2-3 seconds")
    parser.add_argument("--reflection", default=None, help="Short reflection shown on 30s+ videos")
    parser.add_argument("--mood", default="calm", help="Mood tag for licensed background audio lookup")
    parser.add_argument("--recitation", default=None, help="Optional path to YOUR OWN / permitted recitation audio")
    parser.add_argument("--confirm-audio-permission", action="store_true", help="Confirm written permission for recitation audio")
    args = parser.parse_args()

    try:
        res = make_video(
            surah=args.surah,
            ayah=args.ayah,
            duration=args.duration,
            hook=args.hook,
            reflection=args.reflection,
            mood=args.mood,
            recitation_path=args.recitation,
            has_written_audio_permission=args.confirm_audio_permission,
        )
    except (VideoMakerError, ValueError) as exc:
        print(f"[VIDEO MAKER ERROR] {exc}")
        return 1

    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
