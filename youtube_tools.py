"""Reusable YouTube Data API v3 helper tools for JARVIS.

Provides simple functions to:
- List your channels
- List your latest videos
- Upload a video with title, description, and tags
- Update a video's title and description
- Reply to comments

Includes clear error handling for YouTube API quota/rate limits.
No destructive delete helpers are included without explicit user confirmation.
"""
from __future__ import annotations

import json
import mimetypes
import os
import re
import time
from typing import Any, Callable, Dict, List, Optional

from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

from youtube_auth import get_youtube_service


class YouTubeQuotaError(RuntimeError):
    """Raised when the YouTube Data API v3 returns a quota or rate-limit error."""


def _handle_http_error(exc: HttpError, action: str) -> None:
    """Raise a clear error message for quota limits and other YouTube API errors."""
    status = getattr(getattr(exc, "resp", None), "status", None)
    reason = ""
    message = str(exc)

    try:
        payload = json.loads((exc.content or b"{}").decode("utf-8", errors="replace"))
        err = payload.get("error") or {}
        message = err.get("message") or message
        errors = err.get("errors") or []
        if errors and isinstance(errors[0], dict):
            reason = str(errors[0].get("reason") or "")
    except Exception:
        pass

    quota_reasons = {
        "quotaExceeded",
        "dailyLimitExceeded",
        "userRateLimitExceeded",
        "rateLimitExceeded",
    }
    if status in (403, 429) and (reason in quota_reasons or "quota" in message.lower()):
        raise YouTubeQuotaError(
            f"YouTube API quota limit reached while trying to {action} "
            f"(reason={reason or 'quotaExceeded'}). "
            "Wait for the daily quota reset (midnight Pacific Time) or request a higher quota "
            "in Google Cloud Console."
        ) from exc

    raise RuntimeError(
        f"YouTube API error during {action} (HTTP {status}, reason={reason or 'unknown'}): {message}"
    ) from exc


def list_my_channels(youtube: Optional[Any] = None) -> List[Dict[str, Any]]:
    """List YouTube channels owned by the authenticated account."""
    client = youtube or get_youtube_service()
    try:
        resp = client.channels().list(
            part="snippet,statistics,contentDetails",
            mine=True,
        ).execute()
    except HttpError as exc:
        _handle_http_error(exc, "list channels")
        raise

    channels: List[Dict[str, Any]] = []
    for item in resp.get("items") or []:
        snippet = item.get("snippet") or {}
        stats = item.get("statistics") or {}
        uploads_id = (
            ((item.get("contentDetails") or {}).get("relatedPlaylists") or {}).get("uploads")
        )
        channels.append({
            "id": item.get("id", ""),
            "title": snippet.get("title", ""),
            "subscribers": int(stats.get("subscriberCount") or 0),
            "views": int(stats.get("viewCount") or 0),
            "videos": int(stats.get("videoCount") or 0),
            "uploads_playlist_id": uploads_id or "",
        })
    return channels


def list_latest_videos(
    max_results: int = 10,
    youtube: Optional[Any] = None,
) -> List[Dict[str, Any]]:
    """List the most recently uploaded videos on your primary channel."""
    client = youtube or get_youtube_service()
    channels = list_my_channels(youtube=client)
    if not channels:
        return []

    uploads_id = channels[0].get("uploads_playlist_id")
    if not uploads_id:
        return []

    safe_max = max(1, min(50, int(max_results)))
    try:
        resp = client.playlistItems().list(
            part="snippet,contentDetails",
            playlistId=uploads_id,
            maxResults=safe_max,
        ).execute()
    except HttpError as exc:
        _handle_http_error(exc, "list latest videos")
        raise

    videos: List[Dict[str, Any]] = []
    for item in resp.get("items") or []:
        snippet = item.get("snippet") or {}
        details = item.get("contentDetails") or {}
        video_id = details.get("videoId", "")
        videos.append({
            "video_id": video_id,
            "title": snippet.get("title", ""),
            "description": snippet.get("description", ""),
            "published_at": snippet.get("publishedAt", ""),
            "url": f"https://youtu.be/{video_id}" if video_id else "",
        })
    return videos


def wait_for_processing(
    video_id: str,
    youtube: Optional[Any] = None,
    timeout_s: float = 90.0,
    poll_interval_s: float = 5.0,
) -> Dict[str, Any]:
    """Poll YouTube until a newly uploaded video finishes processing (or times out)."""
    vid = (video_id or "").strip()
    if not vid:
        raise ValueError("video_id is required to verify processing status.")
    client = youtube or get_youtube_service()
    deadline = time.time() + max(0.0, float(timeout_s))
    last_info: Dict[str, Any] = {
        "video_id": vid,
        "upload_status": "unknown",
        "processing_status": "unknown",
        "privacy_status": "unknown",
        "duration": "P0D",
        "processed_ok": False,
    }

    while True:
        try:
            resp = client.videos().list(
                part="status,processingDetails,contentDetails",
                id=vid,
            ).execute()
        except HttpError as exc:
            _handle_http_error(exc, f"verify processing for video {vid}")
            raise
        except Exception:
            break

        items = resp.get("items") if isinstance(resp, dict) else None
        if not isinstance(items, list) or not items or not isinstance(items[0], dict):
            break

        item = items[0]
        status_block = item.get("status") if isinstance(item.get("status"), dict) else {}
        proc_block = (
            item.get("processingDetails") if isinstance(item.get("processingDetails"), dict) else {}
        )
        content_block = (
            item.get("contentDetails") if isinstance(item.get("contentDetails"), dict) else {}
        )

        u_st = str(status_block.get("uploadStatus") or "unknown")
        pr_st = str(proc_block.get("processingStatus") or "unknown")
        priv = str(status_block.get("privacyStatus") or "unknown")
        dur = str(content_block.get("duration") or "P0D")

        processed_ok = (u_st == "processed" or pr_st == "succeeded") and dur != "P0D"
        last_info = {
            "video_id": vid,
            "upload_status": u_st,
            "processing_status": pr_st,
            "privacy_status": priv,
            "duration": dur,
            "processed_ok": processed_ok,
        }

        if processed_ok or pr_st in ("failed", "terminated") or u_st in ("failed", "rejected"):
            return last_info
        if time.time() >= deadline:
            return last_info
        time.sleep(max(0.1, float(poll_interval_s)))

    return last_info


def upload_video(
    file_path: str,
    title: str,
    description: str,
    tags: Optional[List[str]] = None,
    privacy_status: str = "private",
    category_id: str = "28",
    verify_processing: bool = True,
    processing_timeout_s: float = 90.0,
    youtube: Optional[Any] = None,
) -> Dict[str, Any]:
    """Upload a video file with title, description, and tags.

    Uses the exact MIME type in 1 MB resumable chunks and verifies YouTube
    processing status (`uploadStatus == 'processed'` / `processingStatus == 'succeeded'`).
    Defaults to `privacy_status='private'` so new uploads are safe to review first.
    """
    resolved = os.path.abspath(str(file_path or "").strip())
    if not file_path or not os.path.isfile(resolved):
        raise FileNotFoundError(f"Video file not found: {file_path}")

    clean_title = (title or "").strip()
    if not clean_title:
        raise ValueError("Video title cannot be empty.")

    privacy = (privacy_status or "private").strip().lower()
    if privacy not in ("private", "unlisted", "public"):
        raise ValueError("privacy_status must be 'private', 'unlisted', or 'public'.")

    body = {
        "snippet": {
            "title": clean_title[:100],
            "description": (description or "")[:5000],
            "tags": [str(t).strip() for t in (tags or []) if str(t).strip()],
            "categoryId": str(category_id or "28"),
        },
        "status": {
            "privacyStatus": privacy,
            "selfDeclaredMadeForKids": False,
        },
    }

    guessed_mime, _ = mimetypes.guess_type(resolved)
    mime_type = guessed_mime if guessed_mime and guessed_mime.startswith("video/") else "video/*"

    client = youtube or get_youtube_service()
    media = MediaFileUpload(resolved, mimetype=mime_type, resumable=True, chunksize=1024 * 1024)
    try:
        request = client.videos().insert(
            part="snippet,status",
            body=body,
            media_body=media,
        )
        response = None
        while response is None:
            _status, response = request.next_chunk()
    except HttpError as exc:
        _handle_http_error(exc, f"upload video '{clean_title}'")
        raise

    video_id = str((response or {}).get("id") or "")
    result: Dict[str, Any] = {
        "video_id": video_id,
        "title": clean_title[:100],
        "privacy_status": privacy,
        "url": f"https://youtu.be/{video_id}" if video_id else "",
    }
    if video_id and verify_processing:
        result["processing"] = wait_for_processing(
            video_id,
            youtube=client,
            timeout_s=processing_timeout_s,
        )
        result["processed_ok"] = bool(result["processing"].get("processed_ok"))
    return result


def update_video(
    video_id: str,
    title: Optional[str] = None,
    description: Optional[str] = None,
    youtube: Optional[Any] = None,
) -> Dict[str, Any]:
    """Update an existing video's title and/or description without losing other snippet fields."""
    vid = (video_id or "").strip()
    if not vid:
        raise ValueError("video_id is required.")
    if title is None and description is None:
        raise ValueError("Provide at least one of title or description to update.")

    client = youtube or get_youtube_service()
    try:
        existing = client.videos().list(part="snippet", id=vid).execute()
        items = existing.get("items") or []
        if not items:
            raise ValueError(f"Video not found: {vid}")

        snippet = dict(items[0].get("snippet") or {})
        if title is not None:
            clean_title = title.strip()
            if not clean_title:
                raise ValueError("Updated title cannot be empty.")
            snippet["title"] = clean_title[:100]
        if description is not None:
            snippet["description"] = description[:5000]

        updated = client.videos().update(
            part="snippet",
            body={"id": vid, "snippet": snippet},
        ).execute()
    except HttpError as exc:
        _handle_http_error(exc, f"update video {vid}")
        raise

    out_snippet = (updated or {}).get("snippet") or {}
    return {
        "video_id": vid,
        "title": out_snippet.get("title", ""),
        "description": out_snippet.get("description", ""),
    }


def reply_to_comment(
    parent_comment_id: str,
    reply_text: str,
    youtube: Optional[Any] = None,
) -> Dict[str, Any]:
    """Post a reply to an existing top-level YouTube comment."""
    parent_id = (parent_comment_id or "").strip()
    text = (reply_text or "").strip()
    if not parent_id:
        raise ValueError("parent_comment_id is required.")
    if not text:
        raise ValueError("reply_text cannot be empty.")

    client = youtube or get_youtube_service()
    try:
        resp = client.comments().insert(
            part="snippet",
            body={
                "snippet": {
                    "parentId": parent_id,
                    "textOriginal": text,
                }
            },
        ).execute()
    except HttpError as exc:
        _handle_http_error(exc, f"reply to comment {parent_id}")
        raise

    return {
        "reply_id": str((resp or {}).get("id") or ""),
        "parent_id": parent_id,
        "text": text,
    }


def _detect_comment_language(text: str) -> str:
    """Detect whether a comment is in Urdu/Arabic script, Roman Urdu, or English."""
    sample = (text or "").strip()
    if re.search(r"[\u0600-\u06FF]", sample):
        # Basic check: Urdu-specific characters vs general Arabic/Urdu script.
        if re.search(r"[پچژڈڑٹگےںہھ]", sample):
            return "urdu"
        return "arabic_or_urdu"
    roman_urdu_hints = re.compile(
        r"\b(mashallah|mashaallah|subhanallah|alhamdulillah|jazakallah|ameen|aameen|"
        r"assalam|salam|shukriya|bahut|bohat|bht|accha|acha|zabardast|pyari|pyara|"
        r"khubsurat|khoobsurat|kya|hai|hain|aur|aap|allah|ya|rasool|madina|kaba|"
        r"naat|bhai|baji|apka|apki|mujhe|dil|dua)\b",
        re.IGNORECASE,
    )
    if roman_urdu_hints.search(sample):
        return "roman_urdu"
    return "english"


def get_unanswered_comments(
    max_results: int = 20,
    youtube: Optional[Any] = None,
) -> List[Dict[str, Any]]:
    """Fetch the latest top-level comments on your channel that you have not replied to yet."""
    client = youtube or get_youtube_service()
    channels = list_my_channels(youtube=client)
    if not channels:
        return []

    channel_id = channels[0]["id"]
    safe_max = max(1, min(100, int(max_results)))
    try:
        resp = client.commentThreads().list(
            part="snippet,replies",
            allThreadsRelatedToChannelId=channel_id,
            maxResults=safe_max,
            order="time",
            textFormat="plainText",
        ).execute()
    except HttpError as exc:
        _handle_http_error(exc, "fetch unanswered comments")
        raise

    unanswered: List[Dict[str, Any]] = []
    for thread in resp.get("items") or []:
        t_snippet = thread.get("snippet") or {}
        top = t_snippet.get("topLevelComment") or {}
        top_snip = top.get("snippet") or {}
        top_id = str(top.get("id") or thread.get("id") or "")

        # Skip comments written by the channel owner themselves.
        top_author_id = (top_snip.get("authorChannelId") or {}).get("value", "")
        if top_author_id and top_author_id == channel_id:
            continue

        # Check if the channel owner already replied inside this thread.
        replies = (thread.get("replies") or {}).get("comments") or []
        owner_replied = any(
            ((r.get("snippet") or {}).get("authorChannelId") or {}).get("value", "") == channel_id
            for r in replies
        )
        if owner_replied:
            continue

        # Fallback: if totalReplyCount > len(replies), inspect comments.list to be sure.
        total_reply_count = int(t_snippet.get("totalReplyCount") or 0)
        if total_reply_count > len(replies) and top_id:
            try:
                all_replies_resp = client.comments().list(
                    part="snippet",
                    parentId=top_id,
                    maxResults=100,
                    textFormat="plainText",
                ).execute()
                all_replies = all_replies_resp.get("items") or []
                if any(
                    ((r.get("snippet") or {}).get("authorChannelId") or {}).get("value", "")
                    == channel_id
                    for r in all_replies
                ):
                    continue
            except HttpError as exc:
                _handle_http_error(exc, f"check replies for comment {top_id}")
                raise

        video_id = str(t_snippet.get("videoId") or "")
        text = str(top_snip.get("textDisplay") or top_snip.get("textOriginal") or "").strip()
        unanswered.append({
            "comment_id": top_id,
            "video_id": video_id,
            "video_url": f"https://youtu.be/{video_id}" if video_id else "",
            "author": str(top_snip.get("authorDisplayName") or "Viewer"),
            "text": text,
            "published_at": str(top_snip.get("publishedAt") or ""),
            "language": _detect_comment_language(text),
        })

    return unanswered


def draft_reply(
    comment_text: str,
    author: str = "",
    llm_fn: Optional[Callable[[str], str]] = None,
) -> str:
    """Draft a short, polite reply in the same language as the viewer's comment."""
    text = (comment_text or "").strip()
    lang = _detect_comment_language(text)

    if llm_fn is not None:
        prompt = (
            "Write a short (1 sentence), warm and polite YouTube channel reply "
            "in the EXACT same language and script as the comment below. "
            "Return only the reply text, nothing else.\n"
            f"Author: {author or 'Viewer'}\n"
            f"Comment: {text}"
        )
        try:
            ai_reply = (llm_fn(prompt) or "").strip().strip('"')
            if ai_reply:
                return ai_reply
        except Exception:
            pass

    low = text.lower()
    if lang == "urdu":
        return "بہت شکریہ آپ کے خوبصورت کمنٹ کا! اللہ آپ کو خوش رکھے۔"
    if lang == "arabic_or_urdu":
        if "جزاك" in text or "ماشاء" in text or "سبحان" in text or "آمین" in text or "امين" in text:
            return "آمین! جزاک اللہ خیر آپ کے کمنٹ کا بہت شکریہ۔"
        return "آپ کے خوبصورت کمنٹ کا بہت شکریہ! اللہ آپ کو خوش رکھے۔"
    if lang == "roman_urdu":
        if "assalam" in low or "salam" in low:
            return "Walaikum Assalam! Bohat shukriya aap ke comment ka, Allah aapko khush rakhe."
        if "ameen" in low or "aameen" in low:
            return "Aameen! JazakAllah khair, aap ke comment ka bohat shukriya."
        if "mashallah" in low or "mashaallah" in low or "subhanallah" in low or "jazakallah" in low:
            return "JazakAllah khair! Bohat shukriya aap ke khoobsurat comment ka."
        return "Bohat shukriya aap ke comment ka! Allah aapko khush rakhe."

    if "amen" in low:
        return "Amen! Thank you so much for watching and commenting."
    if "thank" in low:
        return "You're very welcome! Thank you so much for watching."
    return "Thank you so much for watching and leaving a kind comment!"


def draft_replies_for_comments(
    comments: List[Dict[str, Any]],
    llm_fn: Optional[Callable[[str], str]] = None,
) -> List[Dict[str, Any]]:
    """Attach a `draft_reply` field to each comment dict without posting anything."""
    drafted: List[Dict[str, Any]] = []
    for item in comments:
        entry = dict(item)
        entry["draft_reply"] = draft_reply(
            entry.get("text", ""),
            author=entry.get("author", ""),
            llm_fn=llm_fn,
        )
        drafted.append(entry)
    return drafted


def review_and_reply(
    comments: Optional[List[Dict[str, Any]]] = None,
    max_results: int = 20,
    llm_fn: Optional[Callable[[str], str]] = None,
    approve_fn: Optional[Callable[[Dict[str, Any], str], bool]] = None,
    youtube: Optional[Any] = None,
) -> List[Dict[str, Any]]:
    """Show each unanswered comment with its draft reply and post ONLY if approved.

    Never posts automatically: if `approve_fn` is omitted or returns False, the reply
    is skipped and returned with `posted=False`.
    """
    client = youtube or get_youtube_service()
    items = comments if comments is not None else get_unanswered_comments(
        max_results=max_results, youtube=client
    )
    drafted = draft_replies_for_comments(items, llm_fn=llm_fn)
    results: List[Dict[str, Any]] = []

    for entry in drafted:
        reply_text = entry["draft_reply"]
        approved = bool(approve_fn(entry, reply_text)) if approve_fn is not None else False
        if not approved:
            results.append({
                "comment_id": entry["comment_id"],
                "author": entry.get("author", ""),
                "comment": entry.get("text", ""),
                "draft_reply": reply_text,
                "posted": False,
            })
            continue

        posted = reply_to_comment(entry["comment_id"], reply_text, youtube=client)
        results.append({
            "comment_id": entry["comment_id"],
            "author": entry.get("author", ""),
            "comment": entry.get("text", ""),
            "draft_reply": reply_text,
            "posted": True,
            "reply_id": posted.get("reply_id", ""),
        })

    return results
