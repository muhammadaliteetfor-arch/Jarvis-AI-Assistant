"""JARVIS feature plugin bridging voice/text commands to `src/Features/youtube/`.

Automatically discovered by `Assistant-hud.py`'s `load_features()` without
modifying any HUD, camera, biometric, or core voice pipelines.
"""
from __future__ import annotations

import os
import re
import sys
from typing import Any, Callable, Dict, Optional

# Ensure repository root is importable for `src.Features.youtube`.
_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from src.Features.youtube import (  # noqa: E402
    YouTubeAnalytics,
    YouTubeAuthError,
    YouTubeAuthManager,
    YouTubeBackgroundWorker,
    YouTubeCommunity,
    YouTubeUploader,
    YouTubeUploadError,
    generate_seo_metadata,
)

NAME = "youtube"
PRIORITY = 50
HELP = [
    "check my YouTube channel stats",
    "read latest comments on my recent video",
    "reply to comments on my video",
    "upload video [path] to YouTube",
    "generate YouTube title, description, and tags for [topic]",
    "start YouTube monitor",
]

# Intent regexes
_STATS_RE = re.compile(
    r"\b(?:check|show|get|what(?:'s| is))\s+(?:my\s+)?youtube\s+(?:channel\s+)?(?:stats|analytics|statistics|subscribers|views)\b",
    re.IGNORECASE,
)
_COMMENTS_RE = re.compile(
    r"\b(?:read|show|check|get|fetch)\s+(?:the\s+)?(?:latest|recent|new)\s+comments?\b.*\b(?:video|youtube)\b"
    r"|\b(?:read|show|check|get)\s+(?:my\s+)?youtube\s+comments?\b",
    re.IGNORECASE,
)
_REPLY_RE = re.compile(
    r"\breply\s+to\s+(?:the\s+)?(?:latest\s+|recent\s+)?comments?\b",
    re.IGNORECASE,
)
_UPLOAD_RE = re.compile(
    r"\bupload\s+video\s+[\"']?(.+?)[\"']?\s+to\s+youtube(?:\s+as\s+(private|unlisted|public))?$",
    re.IGNORECASE,
)
_SEO_RE = re.compile(
    r"\bgenerate\s+youtube\s+(?:title|seo|metadata)(?:[,\s]+description)?(?:[,\s]+(?:and\s+)?tags)?\s+for\s+(.+)$",
    re.IGNORECASE,
)
_START_MONITOR_RE = re.compile(r"\bstart\s+youtube\s+(?:monitor|worker|watcher)\b", re.IGNORECASE)
_STOP_MONITOR_RE = re.compile(r"\bstop\s+youtube\s+(?:monitor|worker|watcher)\b", re.IGNORECASE)
_STATUS_RE = re.compile(r"\byoutube\s+status\b", re.IGNORECASE)

_state: Dict[str, Any] = {
    "auth": None,
    "worker": None,
}


def _get_auth(base_dir: Optional[str] = None) -> YouTubeAuthManager:
    auth = _state.get("auth")
    if auth is None:
        auth = YouTubeAuthManager(base_dir=base_dir or _REPO_ROOT)
        _state["auth"] = auth
    return auth


def _get_worker(api: Any = None, auth: Optional[YouTubeAuthManager] = None) -> YouTubeBackgroundWorker:
    worker = _state.get("worker")
    if worker is None:
        mgr = auth or _get_auth(getattr(api, "project_dir", _REPO_ROOT))
        yt = mgr.get_youtube_service(interactive=False)
        an = None
        try:
            an = mgr.get_analytics_service(interactive=False)
        except Exception:
            an = None
        chat_fn = getattr(api, "chat", None)
        log_fn = getattr(api, "log", None)
        worker = YouTubeBackgroundWorker(
            analytics=YouTubeAnalytics(yt, analytics_service=an),
            community=YouTubeCommunity(yt, chat_fn=chat_fn),
            uploader=YouTubeUploader(yt),
            on_new_comments=(
                (lambda items: log_fn(f"[YouTube] {len(items)} new comment(s) detected."))
                if callable(log_fn)
                else None
            ),
            on_error=(
                (lambda msg: log_fn(f"[YouTube] Monitor error: {msg}"))
                if callable(log_fn)
                else None
            ),
        )
        _state["worker"] = worker
    return worker


def _safe_confirm(api: Any, label: str, action: Callable[[], Any], speak: Callable[[str], Any]) -> bool:
    """Route external/public YouTube actions through Jarvis's confirmation gate."""
    ask_confirm = getattr(api, "ask_confirm", None)
    if callable(ask_confirm):
        ask_confirm(label, action, speak)
        return True
    speak("Confirmation gate is unavailable; refusing to perform public YouTube action.")
    return False


def handle(command: str, speak: Callable[[str], Any], api: Any) -> bool:
    """Handle YouTube channel management voice/text commands."""
    raw = (command or "").strip()
    if not raw:
        return False

    base_dir = getattr(api, "project_dir", _REPO_ROOT)
    chat_fn = getattr(api, "chat", None)
    log_fn = getattr(api, "log", None)

    # 1. SEO metadata generation (works offline without YouTube OAuth)
    m_seo = _SEO_RE.search(raw)
    if m_seo:
        topic = m_seo.group(1).strip().strip("\"'")
        try:
            meta = generate_seo_metadata(topic, chat_fn=chat_fn)
            tags_preview = ", ".join(meta.tags[:6])
            msg = (
                f"Suggested YouTube title: {meta.title}. "
                f"Tags: {tags_preview}. "
                "I have logged the full description in the feed."
            )
            if callable(log_fn):
                log_fn(
                    f"[YouTube SEO]\nTitle: {meta.title}\n"
                    f"Tags: {', '.join(meta.tags)}\nDescription:\n{meta.description}"
                )
            speak(msg)
        except YouTubeUploadError as exc:
            speak(f"Could not generate YouTube metadata: {exc}")
        return True

    # 2. Local status check
    if _STATUS_RE.search(raw):
        auth = _get_auth(base_dir)
        st = auth.status()
        worker = _state.get("worker")
        w_running = bool(worker and worker.is_running())
        speak(
            f"YouTube client secrets {'found' if st['client_secrets_exists'] else 'missing'}, "
            f"token {'found' if st['token_exists'] else 'missing'}, "
            f"background monitor is {'running' if w_running else 'stopped'}."
        )
        return True

    # 3. Background monitor start/stop
    if _START_MONITOR_RE.search(raw):
        try:
            worker = _get_worker(api=api)
            started = worker.start()
            speak("YouTube background monitor started." if started else "YouTube monitor is already running.")
        except YouTubeAuthError as exc:
            speak(f"YouTube authentication required: {exc}")
        return True

    if _STOP_MONITOR_RE.search(raw):
        worker = _state.get("worker")
        if worker and worker.is_running():
            worker.stop()
            speak("YouTube background monitor stopped.")
        else:
            speak("YouTube background monitor is not running.")
        return True

    # 4. Channel stats / analytics
    if _STATS_RE.search(raw):
        try:
            auth = _get_auth(base_dir)
            yt = auth.get_youtube_service(interactive=False)
            an = None
            try:
                an = auth.get_analytics_service(interactive=False)
            except Exception:
                an = None
            summary = YouTubeAnalytics(yt, analytics_service=an).summarize_for_voice()
            if callable(log_fn):
                log_fn(f"[YouTube Stats] {summary}")
            speak(summary)
        except YouTubeAuthError as exc:
            speak(f"YouTube is not connected yet. {exc}")
        except Exception as exc:
            speak(f"Could not fetch YouTube analytics: {exc}")
        return True

    # 5. Read latest comments (spam/toxic filtered)
    if _COMMENTS_RE.search(raw):
        try:
            auth = _get_auth(base_dir)
            yt = auth.get_youtube_service(interactive=False)
            community = YouTubeCommunity(yt, chat_fn=chat_fn)
            comments = community.fetch_recent_comments(max_results=10, exclude_flagged=True)
            summary = community.format_comments_for_voice(comments, max_read=3)
            if callable(log_fn):
                log_fn(f"[YouTube Comments] {summary}")
            speak(summary)
        except YouTubeAuthError as exc:
            speak(f"YouTube is not connected yet. {exc}")
        except Exception as exc:
            speak(f"Could not read YouTube comments: {exc}")
        return True

    # 6. Reply to latest comment (confirmation-gated before posting publicly)
    if _REPLY_RE.search(raw):
        try:
            auth = _get_auth(base_dir)
            yt = auth.get_youtube_service(interactive=False)
            community = YouTubeCommunity(yt, chat_fn=chat_fn)
            comments = community.fetch_recent_comments(max_results=5, exclude_flagged=True)
            if not comments:
                speak("There are no clean recent comments to reply to.")
                return True
            target = comments[0]
            draft = community.draft_reply(target)
            if callable(log_fn):
                log_fn(f"[YouTube Reply Draft] To {target.author}: {draft}")
            label = f"post public YouTube reply to {target.author}: {draft}"

            def _do_reply() -> None:
                res = community.post_reply(
                    target.comment_id,
                    draft,
                    confirm_callback=lambda _msg: True,
                )
                if res.get("ok"):
                    speak(f"Reply posted to {target.author}'s comment.")
                else:
                    speak(f"Could not post reply: {res.get('error', 'unknown error')}")

            _safe_confirm(api, label, _do_reply, speak)
        except YouTubeAuthError as exc:
            speak(f"YouTube is not connected yet. {exc}")
        except Exception as exc:
            speak(f"Could not prepare YouTube reply: {exc}")
        return True

    # 7. Upload video (confirmation-gated external action)
    m_up = _UPLOAD_RE.search(raw)
    if m_up:
        video_path = m_up.group(1).strip().strip("\"'")
        privacy = (m_up.group(2) or "private").strip().lower()
        if not os.path.isfile(video_path):
            speak(f"I could not find the video file at {video_path}.")
            return True
        try:
            auth = _get_auth(base_dir)
            yt = auth.get_youtube_service(interactive=False)
            topic = os.path.splitext(os.path.basename(video_path))[0].replace("_", " ").replace("-", " ")
            meta = generate_seo_metadata(topic, chat_fn=chat_fn)
            meta.privacy_status = privacy
            meta.validate()
            uploader = YouTubeUploader(yt)
            label = f"upload {os.path.basename(video_path)} to YouTube as {privacy} titled '{meta.title}'"

            def _do_upload() -> None:
                res = uploader.upload_video(video_path, meta)
                speak(f"Video uploaded to YouTube as {privacy}. Link: {res['url']}")
                if callable(log_fn):
                    log_fn(f"[YouTube Upload] {res['url']} ({res['title']})")

            _safe_confirm(api, label, _do_upload, speak)
        except (YouTubeAuthError, YouTubeUploadError) as exc:
            speak(f"YouTube upload could not start: {exc}")
        except Exception as exc:
            speak(f"Unexpected YouTube upload error: {exc}")
        return True

    return False
