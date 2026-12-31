"""Licensed background audio cache & validator for JARVIS YouTube Shorts.

Strict license policy:
    ONLY accepts audio with an explicit, verified license allowing public YouTube use:
    - YouTube Audio Library
    - Pixabay License
    - Creative Commons CC0
    - Creative Commons CC BY

    Anything with a missing, unclear, or non-commercial license is rejected.
    Every cached audio file has a sidecar `<name>.json` containing title,
    source_url, license, attribution, and mood_tags.
"""
from __future__ import annotations

import json
import os
from typing import Any, Dict, List, Optional, Sequence, Tuple

import requests

DEFAULT_CACHE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "background_audio")

ALLOWED_LICENSES: Tuple[str, ...] = (
    "YouTube Audio Library",
    "Pixabay License",
    "CC0",
    "CC BY",
)

ALLOWED_AUDIO_EXTENSIONS: Tuple[str, ...] = (".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac")


class AudioLicenseError(RuntimeError):
    """Raised when an audio file lacks a clear, YouTube-safe license."""


def is_license_allowed(license_name: str) -> bool:
    """Return True only for explicitly approved public-YouTube licenses."""
    clean = (license_name or "").strip().lower()
    if not clean:
        return False
    return any(allowed.lower() == clean or clean.startswith(allowed.lower() + " ") for allowed in ALLOWED_LICENSES)


def requires_attribution(license_name: str) -> bool:
    """CC BY tracks require attribution text in the YouTube video description."""
    return (license_name or "").strip().lower().startswith("cc by")


def _sidecar_path(audio_path: str) -> str:
    stem, _ = os.path.splitext(audio_path)
    return f"{stem}.json"


def _validate_metadata(meta: Dict[str, Any]) -> Dict[str, Any]:
    title = str(meta.get("title") or "").strip()
    source_url = str(meta.get("source_url") or "").strip()
    license_name = str(meta.get("license") or "").strip()
    attribution = str(meta.get("attribution") or "").strip()
    mood_tags = [str(t).strip().lower() for t in (meta.get("mood_tags") or []) if str(t).strip()]
    allows_yt = bool(meta.get("allows_public_youtube", False))

    if not title:
        raise AudioLicenseError("Audio metadata is missing 'title'.")
    if not source_url:
        raise AudioLicenseError("Audio metadata is missing 'source_url'.")
    if not is_license_allowed(license_name):
        raise AudioLicenseError(
            f"Rejected license '{license_name}'. Allowed licenses: {ALLOWED_LICENSES}"
        )
    if not allows_yt:
        raise AudioLicenseError("Audio metadata does not confirm public YouTube use.")
    if requires_attribution(license_name) and not attribution:
        raise AudioLicenseError(
            f"License '{license_name}' requires 'attribution' text for the video description."
        )

    return {
        "title": title,
        "source_url": source_url,
        "license": license_name,
        "attribution": attribution,
        "mood_tags": mood_tags,
        "allows_public_youtube": True,
    }


def list_cached_tracks(cache_dir: str = DEFAULT_CACHE_DIR) -> List[Dict[str, Any]]:
    """Return all cached background audio files that pass license verification."""
    if not os.path.isdir(cache_dir):
        return []
    tracks: List[Dict[str, Any]] = []
    for name in sorted(os.listdir(cache_dir)):
        full = os.path.join(cache_dir, name)
        if not os.path.isfile(full):
            continue
        ext = os.path.splitext(name)[1].lower()
        if ext not in ALLOWED_AUDIO_EXTENSIONS:
            continue
        meta_file = _sidecar_path(full)
        if not os.path.isfile(meta_file):
            # Skip any audio file without explicit sidecar license JSON.
            continue
        try:
            with open(meta_file, "r", encoding="utf-8") as fh:
                raw_meta = json.load(fh)
            clean_meta = _validate_metadata(raw_meta)
        except Exception:
            continue
        clean_meta["file_path"] = os.path.abspath(full)
        tracks.append(clean_meta)
    return tracks


def find_cached_audio(
    mood: str = "calm",
    cache_dir: str = DEFAULT_CACHE_DIR,
) -> Optional[Dict[str, Any]]:
    """Pick a cached, license-verified audio track matching the requested mood."""
    tracks = list_cached_tracks(cache_dir=cache_dir)
    if not tracks:
        return None
    target = (mood or "").strip().lower()
    if target:
        for track in tracks:
            if target in track["mood_tags"]:
                return track
    return tracks[0]


def download_licensed_audio(
    url: str,
    filename: str,
    metadata: Dict[str, Any],
    cache_dir: str = DEFAULT_CACHE_DIR,
    timeout_s: int = 30,
) -> Dict[str, Any]:
    """Download a background audio file ONLY if its license is explicitly approved."""
    clean_meta = _validate_metadata(metadata)
    ext = os.path.splitext(filename)[1].lower()
    if ext not in ALLOWED_AUDIO_EXTENSIONS:
        raise AudioLicenseError(
            f"Unsupported audio extension '{ext}'. Allowed: {ALLOWED_AUDIO_EXTENSIONS}"
        )

    os.makedirs(cache_dir, exist_ok=True)
    audio_path = os.path.abspath(os.path.join(cache_dir, os.path.basename(filename)))
    meta_path = _sidecar_path(audio_path)

    # Cache hit: never re-download if already present and valid.
    if os.path.isfile(audio_path) and os.path.isfile(meta_path):
        clean_meta["file_path"] = audio_path
        clean_meta["cached"] = True
        return clean_meta

    resp = requests.get(url, timeout=timeout_s)
    if resp.status_code != 200 or not resp.content:
        raise AudioLicenseError(f"Failed to download licensed audio (HTTP {resp.status_code}).")

    with open(audio_path, "wb") as fh:
        fh.write(resp.content)
    with open(meta_path, "w", encoding="utf-8") as fh:
        json.dump(clean_meta, fh, ensure_ascii=False, indent=2)

    clean_meta["file_path"] = audio_path
    clean_meta["cached"] = False
    return clean_meta


def format_audio_attribution(track: Optional[Dict[str, Any]]) -> str:
    """Return attribution line for the YouTube description when required (e.g. CC BY)."""
    if not track:
        return ""
    if requires_attribution(track.get("license", "")) or track.get("attribution"):
        attr = str(track.get("attribution") or track.get("title") or "").strip()
        src = str(track.get("source_url") or "").strip()
        lic = str(track.get("license") or "").strip()
        line = f"Background Audio: {attr} ({lic})"
        if src:
            line += f" — {src}"
        return line
    return ""


OPENVERSE_AUDIO_API = "https://api.openverse.org/v1/audio/"


def search_and_cache_openverse_audio(
    mood: str = "calm ambient",
    cache_dir: str = DEFAULT_CACHE_DIR,
    timeout_s: int = 20,
) -> Optional[Dict[str, Any]]:
    """Search Openverse API for a CC0 or CC BY audio track and cache it with sidecar JSON.

    Returns None (never raises for missing results) if no clearly licensed track is found.
    """
    headers = {
        "User-Agent": "JarvisYouTubeBot/1.0 (https://github.com/muhammadaliteetfor-arch/Jarvis-AI-Assistant)"
    }
    try:
        resp = requests.get(
            OPENVERSE_AUDIO_API,
            params={"q": mood, "license": "cc0,by", "page_size": 5},
            headers=headers,
            timeout=timeout_s,
        )
    except requests.RequestException:
        return None
    if resp.status_code != 200:
        return None
    try:
        results = (resp.json() or {}).get("results") or []
    except ValueError:
        return None

    for item in results:
        raw_license = str(item.get("license") or "").strip().lower()
        version = str(item.get("license_version") or "").strip()
        if raw_license == "cc0":
            license_name = f"CC0 {version}".strip()
        elif raw_license == "by":
            license_name = f"CC BY {version}".strip()
        else:
            continue  # Skip any unclear or restrictive license.

        audio_url = str(item.get("url") or "").strip()
        source_url = str(item.get("foreign_landing_url") or audio_url).strip()
        title = str(item.get("title") or "").strip()
        creator = str(item.get("creator") or "Unknown creator").strip()
        if not audio_url or not title:
            continue

        ext = os.path.splitext(audio_url.split("?")[0])[1].lower()
        if ext not in ALLOWED_AUDIO_EXTENSIONS:
            ext = ".mp3"
        safe_id = str(item.get("id") or "track").replace("-", "")[:12]
        filename = f"openverse_{raw_license}_{safe_id}{ext}"

        meta = {
            "title": title,
            "source_url": source_url,
            "license": license_name,
            "attribution": f"{title} by {creator} (via Openverse, {license_name})",
            "mood_tags": [t.strip().lower() for t in mood.split() if t.strip()],
            "allows_public_youtube": True,
        }
        try:
            return download_licensed_audio(
                url=audio_url,
                filename=filename,
                metadata=meta,
                cache_dir=cache_dir,
                timeout_s=30,
            )
        except AudioLicenseError:
            continue
    return None


def get_or_fetch_background_audio(
    mood: str = "calm",
    cache_dir: str = DEFAULT_CACHE_DIR,
) -> Optional[Dict[str, Any]]:
    """Return a cached licensed track matching `mood`, or fetch one via Openverse."""
    cached = find_cached_audio(mood=mood, cache_dir=cache_dir)
    if cached is not None:
        return cached
    return search_and_cache_openverse_audio(mood=f"{mood} ambient", cache_dir=cache_dir)
