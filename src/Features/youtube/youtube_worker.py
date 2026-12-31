"""Lightweight non-blocking background worker for YouTube monitoring & scheduled uploads."""
from __future__ import annotations

from dataclasses import dataclass
import logging
import threading
import time
from typing import Any, Callable, Dict, List, Optional

from .youtube_analytics import ChannelStats, YouTubeAnalytics
from .youtube_community import CommentItem, YouTubeCommunity
from .youtube_uploader import VideoMetadata, YouTubeUploader

logger = logging.getLogger(__name__)


@dataclass
class ScheduledUploadTask:
    """In-memory scheduled video upload task executed when `run_at_ts` is reached."""

    task_id: str
    video_path: str
    metadata: VideoMetadata
    run_at_ts: float
    completed: bool = False
    result: Optional[Dict[str, Any]] = None
    error: str = ""


class YouTubeBackgroundWorker:
    """Daemon thread scheduler that monitors channel health without freezing the HUD."""

    def __init__(
        self,
        analytics: Optional[YouTubeAnalytics] = None,
        community: Optional[YouTubeCommunity] = None,
        uploader: Optional[YouTubeUploader] = None,
        poll_interval_s: float = 300.0,
        on_new_comments: Optional[Callable[[List[CommentItem]], None]] = None,
        on_stats_update: Optional[Callable[[ChannelStats], None]] = None,
        on_error: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.analytics = analytics
        self.community = community
        self.uploader = uploader
        self.poll_interval_s = max(1.0, float(poll_interval_s))
        self.on_new_comments = on_new_comments
        self.on_stats_update = on_stats_update
        self.on_error = on_error

        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.RLock()
        self._seen_comment_ids: set[str] = set()
        self._scheduled_tasks: List[ScheduledUploadTask] = []
        self._last_stats: Optional[ChannelStats] = None
        self._last_run_ts: float = 0.0
        self._last_error: str = ""
        self._tick_count: int = 0

    def is_running(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    def start(self) -> bool:
        """Start the daemon background worker if not already running."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._run_loop,
                name="jarvis-youtube-worker",
                daemon=True,
            )
            self._thread.start()
            return True

    def stop(self, timeout_s: float = 5.0) -> None:
        """Signal the worker to stop cleanly and wait up to `timeout_s` seconds."""
        self._stop_event.set()
        with self._lock:
            thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=max(0.1, float(timeout_s)))
        with self._lock:
            self._thread = None

    def schedule_upload(self, task: ScheduledUploadTask) -> None:
        """Queue a scheduled upload task for execution on the next due tick."""
        with self._lock:
            self._scheduled_tasks.append(task)

    def status(self) -> Dict[str, Any]:
        """Return a thread-safe snapshot of worker state."""
        with self._lock:
            return {
                "running": self._thread is not None and self._thread.is_alive(),
                "poll_interval_s": self.poll_interval_s,
                "tick_count": self._tick_count,
                "last_run_ts": self._last_run_ts,
                "last_error": self._last_error,
                "pending_uploads": sum(1 for t in self._scheduled_tasks if not t.completed),
                "has_stats": self._last_stats is not None,
            }

    def run_once(self) -> Dict[str, Any]:
        """Execute a single monitoring and scheduled-task cycle synchronously."""
        now = time.time()
        summary: Dict[str, Any] = {
            "stats_updated": False,
            "new_comments": 0,
            "uploads_executed": 0,
            "errors": [],
        }

        if self.analytics is not None:
            try:
                stats = self.analytics.get_channel_stats()
                with self._lock:
                    self._last_stats = stats
                summary["stats_updated"] = True
                if self.on_stats_update is not None:
                    self.on_stats_update(stats)
            except Exception as exc:
                msg = f"analytics: {type(exc).__name__}: {exc}"
                summary["errors"].append(msg)
                self._record_error(msg)

        if self.community is not None:
            try:
                comments = self.community.fetch_recent_comments(exclude_flagged=True)
                fresh: List[CommentItem] = []
                with self._lock:
                    for item in comments:
                        if item.comment_id and item.comment_id not in self._seen_comment_ids:
                            self._seen_comment_ids.add(item.comment_id)
                            fresh.append(item)
                summary["new_comments"] = len(fresh)
                if fresh and self.on_new_comments is not None:
                    self.on_new_comments(fresh)
            except Exception as exc:
                msg = f"community: {type(exc).__name__}: {exc}"
                summary["errors"].append(msg)
                self._record_error(msg)

        if self.uploader is not None:
            due: List[ScheduledUploadTask] = []
            with self._lock:
                for task in self._scheduled_tasks:
                    if not task.completed and task.run_at_ts <= now:
                        due.append(task)
            for task in due:
                try:
                    task.result = self.uploader.upload_video(task.video_path, task.metadata)
                    task.completed = True
                    summary["uploads_executed"] += 1
                except Exception as exc:
                    task.error = f"{type(exc).__name__}: {exc}"
                    task.completed = True
                    summary["errors"].append(f"upload[{task.task_id}]: {task.error}")
                    self._record_error(task.error)

        with self._lock:
            self._last_run_ts = now
            self._tick_count += 1
            if not summary["errors"]:
                self._last_error = ""

        return summary

    def _record_error(self, message: str) -> None:
        logger.warning("YouTubeBackgroundWorker error: %s", message)
        with self._lock:
            self._last_error = message
        if self.on_error is not None:
            try:
                self.on_error(message)
            except Exception:
                pass

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            self.run_once()
            if self._stop_event.wait(timeout=self.poll_interval_s):
                break
