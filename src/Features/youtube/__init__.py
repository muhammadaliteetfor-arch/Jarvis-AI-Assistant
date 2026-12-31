"""JARVIS YouTube Channel Management & Automation subsystem."""
from __future__ import annotations

from .youtube_analytics import ChannelStats, VideoPerformance, YouTubeAnalytics
from .youtube_auth import (
    DEFAULT_CLIENT_SECRETS_PATH,
    DEFAULT_SCOPES,
    DEFAULT_TOKEN_PATH,
    YouTubeAuthError,
    YouTubeAuthManager,
)
from .youtube_community import (
    CommentItem,
    YouTubeCommunity,
    is_spam_or_toxic,
)
from .youtube_uploader import (
    VALID_PRIVACY_STATUSES,
    VideoMetadata,
    YouTubeUploader,
    YouTubeUploadError,
    generate_seo_metadata,
)
from .youtube_worker import ScheduledUploadTask, YouTubeBackgroundWorker

__all__ = [
    "ChannelStats",
    "CommentItem",
    "DEFAULT_CLIENT_SECRETS_PATH",
    "DEFAULT_SCOPES",
    "DEFAULT_TOKEN_PATH",
    "ScheduledUploadTask",
    "VALID_PRIVACY_STATUSES",
    "VideoMetadata",
    "VideoPerformance",
    "YouTubeAnalytics",
    "YouTubeAuthError",
    "YouTubeAuthManager",
    "YouTubeBackgroundWorker",
    "YouTubeCommunity",
    "YouTubeUploadError",
    "YouTubeUploader",
    "generate_seo_metadata",
    "is_spam_or_toxic",
]
