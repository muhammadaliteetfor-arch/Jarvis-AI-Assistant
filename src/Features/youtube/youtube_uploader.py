"""Automated YouTube video uploader with AI-assisted SEO metadata and validation."""
from __future__ import annotations

from dataclasses import dataclass, field
import datetime
import json
import mimetypes
import os
import re
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

try:
    from core.privacy import redact_secrets
except Exception:  # pragma: no cover
    def redact_secrets(text: str) -> str:
        return str(text)

VALID_PRIVACY_STATUSES: Tuple[str, ...] = ("private", "unlisted", "public", "scheduled")
ALLOWED_VIDEO_EXTENSIONS: Tuple[str, ...] = (".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v")
ALLOWED_THUMBNAIL_EXTENSIONS: Tuple[str, ...] = (".jpg", ".jpeg", ".png", ".webp")
MAX_TITLE_LENGTH = 100
MAX_DESCRIPTION_LENGTH = 5000
MAX_TAGS_TOTAL_CHARS = 500
DEFAULT_CATEGORY_ID = "28"  # Science & Technology


class YouTubeUploadError(RuntimeError):
    """Raised when video validation or YouTube upload fails."""


@dataclass
class VideoMetadata:
    """Validated YouTube video upload payload metadata."""

    title: str
    description: str
    tags: List[str] = field(default_factory=list)
    category_id: str = DEFAULT_CATEGORY_ID
    privacy_status: str = "private"
    publish_at: Optional[str] = None
    thumbnail_path: Optional[str] = None
    made_for_kids: bool = False

    def validate(self) -> None:
        title = (self.title or "").strip()
        if not title:
            raise YouTubeUploadError("Video title cannot be empty.")
        if len(title) > MAX_TITLE_LENGTH:
            raise YouTubeUploadError(
                f"Video title exceeds {MAX_TITLE_LENGTH} characters ({len(title)})."
            )
        desc = (self.description or "").strip()
        if len(desc) > MAX_DESCRIPTION_LENGTH:
            raise YouTubeUploadError(
                f"Video description exceeds {MAX_DESCRIPTION_LENGTH} characters."
            )
        privacy = (self.privacy_status or "private").strip().lower()
        if privacy not in VALID_PRIVACY_STATUSES:
            raise YouTubeUploadError(
                f"Invalid privacy_status '{privacy}'. Expected one of {VALID_PRIVACY_STATUSES}."
            )
        if privacy == "scheduled":
            if not self.publish_at:
                raise YouTubeUploadError(
                    "Scheduled uploads require an ISO-8601 UTC publish_at timestamp."
                )
            _validate_iso8601_utc(self.publish_at)
        clean_tags = [str(t).strip() for t in self.tags if str(t).strip()]
        if sum(len(t) for t in clean_tags) > MAX_TAGS_TOTAL_CHARS:
            raise YouTubeUploadError(
                f"Combined tags length exceeds {MAX_TAGS_TOTAL_CHARS} characters."
            )
        if self.thumbnail_path:
            if not os.path.isfile(self.thumbnail_path):
                raise YouTubeUploadError(
                    f"Thumbnail file not found: {self.thumbnail_path}"
                )
            ext = os.path.splitext(self.thumbnail_path)[1].lower()
            if ext not in ALLOWED_THUMBNAIL_EXTENSIONS:
                raise YouTubeUploadError(
                    f"Unsupported thumbnail format '{ext}'. Allowed: {ALLOWED_THUMBNAIL_EXTENSIONS}."
                )
        self.title = title
        self.description = desc
        self.privacy_status = privacy
        self.tags = clean_tags
        self.category_id = str(self.category_id or DEFAULT_CATEGORY_ID).strip()

    def to_request_body(self) -> Dict[str, Any]:
        """Build the YouTube Data API v3 `videos().insert` body."""
        self.validate()
        status_block: Dict[str, Any] = {
            "privacyStatus": "private" if self.privacy_status == "scheduled" else self.privacy_status,
            "selfDeclaredMadeForKids": bool(self.made_for_kids),
        }
        if self.privacy_status == "scheduled" and self.publish_at:
            status_block["publishAt"] = self.publish_at
        return {
            "snippet": {
                "title": self.title,
                "description": self.description,
                "tags": self.tags,
                "categoryId": self.category_id,
            },
            "status": status_block,
        }


def _validate_iso8601_utc(ts: str) -> datetime.datetime:
    raw = str(ts).strip()
    normalized = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
    try:
        dt = datetime.datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise YouTubeUploadError(
            f"Invalid ISO-8601 publish_at timestamp: {raw}"
        ) from exc
    if dt.tzinfo is None:
        raise YouTubeUploadError(
            "Scheduled publish_at timestamp must include timezone info (e.g. '2026-12-31T18:00:00Z')."
        )
    return dt


def _extract_json_object(raw_text: str) -> Optional[Dict[str, Any]]:
    text = (raw_text or "").strip()
    if not text:
        return None
    fenced = re.search(r"```(?:json)?\s*(\{[\s\S]*?\})\s*```", text, re.IGNORECASE)
    candidate = fenced.group(1) if fenced else text
    if not candidate.startswith("{"):
        start = candidate.find("{")
        end = candidate.rfind("}")
        if start == -1 or end <= start:
            return None
        candidate = candidate[start : end + 1]
    try:
        parsed = json.loads(candidate)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        return None


def _trim_tags(tags: Sequence[str], max_total_chars: int = MAX_TAGS_TOTAL_CHARS) -> List[str]:
    result: List[str] = []
    seen = set()
    total = 0
    for tag in tags:
        clean = re.sub(r"\s+", " ", str(tag).strip())
        if not clean:
            continue
        key = clean.lower()
        if key in seen:
            continue
        if total + len(clean) > max_total_chars:
            break
        seen.add(key)
        result.append(clean)
        total += len(clean)
    return result


def generate_seo_metadata(
    topic: str,
    chat_fn: Optional[Callable[[str], Optional[str]]] = None,
    category_id: str = DEFAULT_CATEGORY_ID,
) -> VideoMetadata:
    """Generate SEO-friendly title, description, and tags for a topic.

    Uses `chat_fn` (e.g., `api.chat`) when available and falls back to a clean,
    deterministic template offline so the command never fails silently.
    """
    clean_topic = re.sub(r"\s+", " ", str(topic or "").strip())
    if not clean_topic:
        raise YouTubeUploadError("Topic cannot be empty for SEO generation.")

    if chat_fn is not None:
        prompt = (
            "Generate SEO-optimized YouTube metadata for the following topic. "
            "Respond with strict JSON only using keys: "
            '{"title": string (<=100 chars), "description": string, "tags": [string, ...]}.\n'
            f"Topic: {clean_topic}"
        )
        try:
            raw = chat_fn(prompt)
            data = _extract_json_object(raw or "")
            if data and str(data.get("title", "")).strip():
                title = str(data["title"]).strip()[:MAX_TITLE_LENGTH]
                description = str(data.get("description", "")).strip()[:MAX_DESCRIPTION_LENGTH]
                raw_tags = data.get("tags") if isinstance(data.get("tags"), list) else []
                tags = _trim_tags([str(t) for t in raw_tags])
                meta = VideoMetadata(
                    title=title,
                    description=description,
                    tags=tags,
                    category_id=category_id,
                    privacy_status="private",
                )
                meta.validate()
                return meta
        except Exception:
            pass

    title_base = clean_topic[:1].upper() + clean_topic[1:]
    title = f"{title_base} | Complete Guide & Tutorial"
    if len(title) > MAX_TITLE_LENGTH:
        title = title[: MAX_TITLE_LENGTH - 3].rstrip() + "..."

    words = [w for w in re.findall(r"[A-Za-z0-9]+", clean_topic.lower()) if len(w) > 2]
    tags = _trim_tags([clean_topic, *words, "tutorial", "guide", "ai", "automation"])
    hashtags = " ".join(f"#{w}" for w in words[:4]) if words else "#YouTube #Tutorial"
    description = (
        f"In this video, we dive deep into {clean_topic}.\n\n"
        "What you will learn:\n"
        f"- Key concepts behind {clean_topic}\n"
        "- Step-by-step practical workflow\n"
        "- Pro tips to save time and get better results\n\n"
        "If you found this helpful, like, subscribe, and leave your questions in the comments!\n\n"
        f"{hashtags}"
    )[:MAX_DESCRIPTION_LENGTH]

    meta = VideoMetadata(
        title=title,
        description=description,
        tags=tags,
        category_id=category_id,
        privacy_status="private",
    )
    meta.validate()
    return meta


class YouTubeUploader:
    """Uploads videos and thumbnails via YouTube Data API v3 with strict validation."""

    def __init__(
        self,
        youtube_service: Any,
        media_upload_factory: Optional[Callable[..., Any]] = None,
    ) -> None:
        self.youtube = youtube_service
        self._media_upload_factory = media_upload_factory

    def _build_media(self, path: str, mimetype: str, resumable: bool = True) -> Any:
        if self._media_upload_factory is not None:
            return self._media_upload_factory(path, mimetype=mimetype, resumable=resumable)
        try:
            from googleapiclient.http import MediaFileUpload
        except ImportError as exc:
            raise YouTubeUploadError(
                "Missing google-api-python-client for MediaFileUpload."
            ) from exc
        return MediaFileUpload(path, mimetype=mimetype, resumable=resumable)

    def upload_video(
        self,
        video_path: str,
        metadata: VideoMetadata,
        progress_callback: Optional[Callable[[int], None]] = None,
    ) -> Dict[str, Any]:
        """Upload a video file and optional thumbnail, returning video details."""
        resolved_video = os.path.abspath(str(video_path or "").strip())
        if not video_path or not os.path.isfile(resolved_video):
            raise YouTubeUploadError(f"Video file not found: {video_path}")
        ext = os.path.splitext(resolved_video)[1].lower()
        if ext not in ALLOWED_VIDEO_EXTENSIONS:
            raise YouTubeUploadError(
                f"Unsupported video format '{ext}'. Allowed: {ALLOWED_VIDEO_EXTENSIONS}."
            )

        body = metadata.to_request_body()
        guessed_mime, _ = mimetypes.guess_type(resolved_video)
        mime_type = guessed_mime if guessed_mime and guessed_mime.startswith("video/") else "video/*"
        media = self._build_media(resolved_video, mimetype=mime_type, resumable=True)

        try:
            request = self.youtube.videos().insert(
                part="snippet,status",
                body=body,
                media_body=media,
            )
            response = None
            if hasattr(request, "next_chunk"):
                while response is None:
                    status, response = request.next_chunk()
                    if status is not None and progress_callback is not None:
                        pct = int(getattr(status, "progress", lambda: 0.0)() * 100)
                        progress_callback(max(0, min(100, pct)))
            else:
                response = request.execute()
        except Exception as exc:
            raise YouTubeUploadError(
                f"Video upload failed: {redact_secrets(str(exc))}"
            ) from exc

        video_id = str((response or {}).get("id", "")).strip()
        if not video_id:
            raise YouTubeUploadError("YouTube API returned an empty video ID.")

        thumbnail_uploaded = False
        if metadata.thumbnail_path:
            thumbnail_uploaded = self.upload_thumbnail(video_id, metadata.thumbnail_path)

        processing_info = self.verify_processing(video_id)
        return {
            "ok": True,
            "video_id": video_id,
            "url": f"https://youtu.be/{video_id}",
            "title": metadata.title,
            "privacy_status": metadata.privacy_status,
            "publish_at": metadata.publish_at,
            "thumbnail_uploaded": thumbnail_uploaded,
            "processing": processing_info,
            "processed_ok": bool(processing_info.get("processed_ok")),
        }

    def verify_processing(
        self,
        video_id: str,
        timeout_s: float = 90.0,
        poll_interval_s: float = 5.0,
    ) -> Dict[str, Any]:
        """Poll YouTube API until processing finishes so incomplete uploads are never missed."""
        vid = str(video_id or "").strip()
        info: Dict[str, Any] = {
            "video_id": vid,
            "upload_status": "unknown",
            "processing_status": "unknown",
            "duration": "P0D",
            "processed_ok": False,
        }
        deadline = time.time() + max(0.0, float(timeout_s))
        while True:
            try:
                resp = self.youtube.videos().list(
                    part="status,processingDetails,contentDetails",
                    id=vid,
                ).execute()
            except Exception:
                return info

            items = resp.get("items") if isinstance(resp, dict) else None
            if not isinstance(items, list) or not items or not isinstance(items[0], dict):
                return info

            item = items[0]
            st = item.get("status") if isinstance(item.get("status"), dict) else {}
            pr = item.get("processingDetails") if isinstance(item.get("processingDetails"), dict) else {}
            cd = item.get("contentDetails") if isinstance(item.get("contentDetails"), dict) else {}

            u_st = str(st.get("uploadStatus") or "unknown")
            pr_st = str(pr.get("processingStatus") or "unknown")
            dur = str(cd.get("duration") or "P0D")
            processed_ok = (u_st == "processed" or pr_st == "succeeded") and dur != "P0D"
            info = {
                "video_id": vid,
                "upload_status": u_st,
                "processing_status": pr_st,
                "duration": dur,
                "processed_ok": processed_ok,
            }
            if processed_ok or pr_st in ("failed", "terminated") or u_st in ("failed", "rejected"):
                return info
            if time.time() >= deadline:
                return info
            time.sleep(max(0.1, float(poll_interval_s)))

    def upload_thumbnail(self, video_id: str, thumbnail_path: str) -> bool:
        """Attach a custom thumbnail image to an uploaded YouTube video."""
        vid = str(video_id or "").strip()
        if not vid:
            raise YouTubeUploadError("video_id is required to upload a thumbnail.")
        if not thumbnail_path or not os.path.isfile(thumbnail_path):
            raise YouTubeUploadError(f"Thumbnail file not found: {thumbnail_path}")
        ext = os.path.splitext(thumbnail_path)[1].lower()
        mime_map = {
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".png": "image/png",
            ".webp": "image/webp",
        }
        if ext not in mime_map:
            raise YouTubeUploadError(f"Unsupported thumbnail format '{ext}'.")
        media = self._build_media(thumbnail_path, mimetype=mime_map[ext], resumable=False)
        try:
            self.youtube.thumbnails().set(videoId=vid, media_body=media).execute()
            return True
        except Exception as exc:
            raise YouTubeUploadError(
                f"Thumbnail upload failed: {redact_secrets(str(exc))}"
            ) from exc
