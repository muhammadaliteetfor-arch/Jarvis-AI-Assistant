"""YouTube comment fetching, spam/toxicity filtering, and confirmation-gated replies."""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

_SPAM_PATTERNS: Tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(sub\s*4\s*sub|sub4sub|follow\s*back|check\s+my\s+channel)\b", re.IGNORECASE),
    re.compile(r"\b(free\s+(?:crypto|bitcoin|btc|money|robux|iphone|followers))\b", re.IGNORECASE),
    re.compile(r"\b(whatsapp\s*\+?\d{7,}|telegram\s*@\w+|dm\s+me\s+on\s+telegram)\b", re.IGNORECASE),
    re.compile(r"\b(guaranteed\s+profit|100%\s+return|double\s+your\s+(?:crypto|money))\b", re.IGNORECASE),
    re.compile(r"(https?://\S+.*){2,}", re.IGNORECASE),
    re.compile(r"\b(bit\.ly|tinyurl\.com|t\.me)/\S+", re.IGNORECASE),
)

_TOXIC_WORDS = frozenset({
    "idiot",
    "stupid",
    "moron",
    "scam",
    "scammer",
    "trash",
    "loser",
    "hate you",
    "kill yourself",
    "shut up",
    "worthless",
})


@dataclass(frozen=True)
class CommentItem:
    """Normalized top-level YouTube comment thread entry."""

    comment_id: str
    video_id: str
    author: str
    text: str
    like_count: int
    published_at: str
    flagged: bool = False
    flag_reason: str = ""


def is_spam_or_toxic(text: str) -> Tuple[bool, str]:
    """Return `(is_flagged, reason)` for spam, scam, or toxic comment text."""
    clean = str(text or "").strip()
    if not clean:
        return True, "empty"
    for pattern in _SPAM_PATTERNS:
        if pattern.search(clean):
            return True, "spam_pattern"
    low = clean.lower()
    for term in _TOXIC_WORDS:
        if re.search(rf"\b{re.escape(term)}\b", low):
            return True, f"toxic:{term}"
    letters = [ch for ch in clean if ch.isalpha()]
    if len(letters) >= 18 and sum(1 for ch in letters if ch.isupper()) / len(letters) > 0.85:
        return True, "excessive_caps"
    return False, ""


class YouTubeCommunity:
    """Manages reading, filtering, drafting, and safely replying to YouTube comments."""

    def __init__(
        self,
        youtube_service: Any,
        chat_fn: Optional[Callable[[str], Optional[str]]] = None,
    ) -> None:
        self.youtube = youtube_service
        self._chat_fn = chat_fn

    def get_latest_video_id(self) -> Optional[str]:
        """Resolve the authenticated channel's most recently uploaded video ID."""
        ch_resp = (
            self.youtube.channels()
            .list(part="contentDetails", mine=True)
            .execute()
        )
        items = ch_resp.get("items") or []
        if not items:
            return None
        uploads_id = (
            ((items[0].get("contentDetails") or {}).get("relatedPlaylists") or {}).get("uploads")
        )
        if not uploads_id:
            return None
        pl_resp = (
            self.youtube.playlistItems()
            .list(part="contentDetails", playlistId=uploads_id, maxResults=1)
            .execute()
        )
        pl_items = pl_resp.get("items") or []
        if not pl_items:
            return None
        vid = str((pl_items[0].get("contentDetails") or {}).get("videoId", "")).strip()
        return vid or None

    def fetch_recent_comments(
        self,
        video_id: Optional[str] = None,
        max_results: int = 10,
        exclude_flagged: bool = True,
    ) -> List[CommentItem]:
        """Fetch recent top-level comments for a video (or the latest upload)."""
        target_vid = (video_id or "").strip() or self.get_latest_video_id()
        if not target_vid:
            return []
        safe_max = max(1, min(100, int(max_results)))
        resp = (
            self.youtube.commentThreads()
            .list(
                part="snippet",
                videoId=target_vid,
                maxResults=safe_max,
                order="time",
                textFormat="plainText",
            )
            .execute()
        )
        results: List[CommentItem] = []
        for item in resp.get("items") or []:
            top = ((item.get("snippet") or {}).get("topLevelComment") or {})
            top_snip = top.get("snippet") or {}
            text = str(top_snip.get("textDisplay") or top_snip.get("textOriginal") or "").strip()
            flagged, reason = is_spam_or_toxic(text)
            if exclude_flagged and flagged:
                continue
            results.append(
                CommentItem(
                    comment_id=str(top.get("id") or item.get("id") or ""),
                    video_id=target_vid,
                    author=str(top_snip.get("authorDisplayName") or "Viewer"),
                    text=text,
                    like_count=int(top_snip.get("likeCount") or 0),
                    published_at=str(top_snip.get("publishedAt") or ""),
                    flagged=flagged,
                    flag_reason=reason,
                )
            )
        return results

    def draft_reply(
        self,
        comment: CommentItem,
        tone: str = "friendly and helpful",
    ) -> str:
        """Generate a concise AI-assisted reply draft for a viewer comment."""
        if self._chat_fn is not None:
            prompt = (
                f"Write a short (1-2 sentences), {tone} YouTube creator reply "
                "to this viewer comment. Output only the reply text, no quotes.\n"
                f"Author: {comment.author}\n"
                f"Comment: {comment.text}"
            )
            try:
                ai_reply = (self._chat_fn(prompt) or "").strip().strip('"')
                if ai_reply:
                    return ai_reply[:500]
            except Exception:
                pass
        return f"Thanks for watching and commenting, {comment.author}! Glad you checked out the video."

    def post_reply(
        self,
        parent_comment_id: str,
        reply_text: str,
        confirm_callback: Optional[Callable[[str], bool]] = None,
    ) -> Dict[str, Any]:
        """Post a public reply ONLY after explicit human confirmation (fail-closed)."""
        parent_id = str(parent_comment_id or "").strip()
        text = str(reply_text or "").strip()
        if not parent_id:
            return {"ok": False, "error": "parent_comment_id is required."}
        if not text:
            return {"ok": False, "error": "reply_text cannot be empty."}
        flagged, reason = is_spam_or_toxic(text)
        if flagged:
            return {"ok": False, "error": f"Reply blocked by safety filter ({reason})."}

        # Public posting is EXTERNAL_OR_DESTRUCTIVE: fail closed without confirmation.
        if confirm_callback is None:
            return {
                "ok": False,
                "error": "Confirmation callback required before posting a public YouTube reply.",
                "requires_confirmation": True,
            }
        preview = f"Post public YouTube reply to comment {parent_id}: {text}"
        approved = bool(confirm_callback(preview))
        if not approved:
            return {"ok": False, "cancelled": True, "error": "Reply cancelled by user."}

        resp = (
            self.youtube.comments()
            .insert(
                part="snippet",
                body={
                    "snippet": {
                        "parentId": parent_id,
                        "textOriginal": text,
                    }
                },
            )
            .execute()
        )
        return {
            "ok": True,
            "reply_id": str((resp or {}).get("id") or ""),
            "parent_id": parent_id,
            "text": text,
        }

    def format_comments_for_voice(self, comments: List[CommentItem], max_read: int = 3) -> str:
        """Summarize recent non-spam comments cleanly for voice playback."""
        if not comments:
            return "There are no new non-spam comments on your latest video."
        subset = comments[: max(1, max_read)]
        lines = [f"Here are the latest {len(subset)} comments:"]
        for idx, item in enumerate(subset, start=1):
            snippet = item.text if len(item.text) <= 140 else item.text[:137].rstrip() + "..."
            lines.append(f"{idx}. {item.author} said: {snippet}")
        return " ".join(lines)
