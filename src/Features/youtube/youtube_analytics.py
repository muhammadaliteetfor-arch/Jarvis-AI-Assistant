"""Real-time YouTube channel and latest-video analytics with voice-friendly summaries."""
from __future__ import annotations

from dataclasses import dataclass
import datetime
from typing import Any, Dict, List, Optional


@dataclass(frozen=True)
class VideoPerformance:
    """Performance metrics for a single YouTube video."""

    video_id: str
    title: str
    published_at: str
    views: int
    likes: int
    comments: int


@dataclass(frozen=True)
class ChannelStats:
    """Aggregated YouTube channel analytics snapshot."""

    channel_id: str
    channel_title: str
    subscribers: int
    total_views: int
    video_count: int
    watch_time_minutes: Optional[float] = None
    latest_video: Optional[VideoPerformance] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "channel_id": self.channel_id,
            "channel_title": self.channel_title,
            "subscribers": self.subscribers,
            "total_views": self.total_views,
            "video_count": self.video_count,
            "watch_time_minutes": self.watch_time_minutes,
            "latest_video": (
                {
                    "video_id": self.latest_video.video_id,
                    "title": self.latest_video.title,
                    "published_at": self.latest_video.published_at,
                    "views": self.latest_video.views,
                    "likes": self.latest_video.likes,
                    "comments": self.latest_video.comments,
                }
                if self.latest_video
                else None
            ),
        }

    def format_voice_summary(self) -> str:
        """Render a concise, natural summary tailored for Jarvis TTS output."""
        parts: List[str] = [
            f"Your YouTube channel {self.channel_title} has "
            f"{self.subscribers:,} subscribers, "
            f"{self.total_views:,} total views, "
            f"and {self.video_count:,} uploaded videos."
        ]
        if self.watch_time_minutes is not None:
            hours = self.watch_time_minutes / 60.0
            parts.append(
                f"Over the last 28 days, you logged {hours:,.1f} hours of watch time."
            )
        if self.latest_video is not None:
            lv = self.latest_video
            parts.append(
                f"Your latest video, {lv.title}, has "
                f"{lv.views:,} views, {lv.likes:,} likes, and {lv.comments:,} comments."
            )
        return " ".join(parts)


def _to_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


class YouTubeAnalytics:
    """Fetches channel stats, 28-day watch time, and latest video performance."""

    def __init__(
        self,
        youtube_service: Any,
        analytics_service: Optional[Any] = None,
    ) -> None:
        self.youtube = youtube_service
        self.analytics = analytics_service

    def get_channel_stats(self, days: int = 28) -> ChannelStats:
        """Fetch real-time channel metrics and the latest uploaded video stats."""
        resp = (
            self.youtube.channels()
            .list(part="snippet,statistics,contentDetails", mine=True)
            .execute()
        )
        items = resp.get("items") or []
        if not items:
            raise RuntimeError("No YouTube channel found for the authenticated account.")

        ch = items[0]
        channel_id = str(ch.get("id", ""))
        snippet = ch.get("snippet") or {}
        stats = ch.get("statistics") or {}
        uploads_playlist = (
            ((ch.get("contentDetails") or {}).get("relatedPlaylists") or {}).get("uploads")
        )

        watch_time_minutes: Optional[float] = None
        if self.analytics is not None:
            watch_time_minutes = self._fetch_watch_time_minutes(days=days)

        latest_video: Optional[VideoPerformance] = None
        if uploads_playlist:
            latest_video = self.get_latest_video_performance(uploads_playlist)

        return ChannelStats(
            channel_id=channel_id,
            channel_title=str(snippet.get("title", "Your Channel")),
            subscribers=_to_int(stats.get("subscriberCount")),
            total_views=_to_int(stats.get("viewCount")),
            video_count=_to_int(stats.get("videoCount")),
            watch_time_minutes=watch_time_minutes,
            latest_video=latest_video,
        )

    def _fetch_watch_time_minutes(self, days: int = 28) -> Optional[float]:
        if self.analytics is None:
            return None
        safe_days = max(1, min(365, int(days)))
        end_date = datetime.date.today()
        start_date = end_date - datetime.timedelta(days=safe_days)
        try:
            report = (
                self.analytics.reports()
                .query(
                    ids="channel==MINE",
                    startDate=start_date.isoformat(),
                    endDate=end_date.isoformat(),
                    metrics="estimatedMinutesWatched",
                )
                .execute()
            )
            rows = report.get("rows") or []
            if rows and rows[0]:
                return float(rows[0][0])
        except Exception:
            return None
        return None

    def get_latest_video_performance(
        self, uploads_playlist_id: str
    ) -> Optional[VideoPerformance]:
        """Fetch view/like/comment counts for the newest video in an uploads playlist."""
        pl_resp = (
            self.youtube.playlistItems()
            .list(
                part="snippet,contentDetails",
                playlistId=uploads_playlist_id,
                maxResults=1,
            )
            .execute()
        )
        pl_items = pl_resp.get("items") or []
        if not pl_items:
            return None
        video_id = str((pl_items[0].get("contentDetails") or {}).get("videoId", "")).strip()
        if not video_id:
            return None
        vid_resp = (
            self.youtube.videos()
            .list(part="snippet,statistics", id=video_id)
            .execute()
        )
        vid_items = vid_resp.get("items") or []
        if not vid_items:
            return None
        vid = vid_items[0]
        v_snip = vid.get("snippet") or {}
        v_stats = vid.get("statistics") or {}
        return VideoPerformance(
            video_id=video_id,
            title=str(v_snip.get("title", "Untitled Video")),
            published_at=str(v_snip.get("publishedAt", "")),
            views=_to_int(v_stats.get("viewCount")),
            likes=_to_int(v_stats.get("likeCount")),
            comments=_to_int(v_stats.get("commentCount")),
        )

    def summarize_for_voice(self, days: int = 28) -> str:
        """Convenience helper returning a voice-ready channel summary."""
        return self.get_channel_stats(days=days).format_voice_summary()
