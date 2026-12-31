"""Offline mocked unit tests for the JARVIS YouTube Automation subsystem."""
from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from unittest.mock import MagicMock

from Features import youtube_automation
from src.Features.youtube import (
    CommentItem,
    ScheduledUploadTask,
    VideoMetadata,
    YouTubeAnalytics,
    YouTubeAuthError,
    YouTubeAuthManager,
    YouTubeBackgroundWorker,
    YouTubeCommunity,
    YouTubeUploader,
    YouTubeUploadError,
    generate_seo_metadata,
    is_spam_or_toxic,
)


def _mock_youtube_service() -> MagicMock:
    svc = MagicMock()
    svc.channels.return_value.list.return_value.execute.return_value = {
        "items": [
            {
                "id": "UC12345",
                "snippet": {"title": "Ali Tech Lab"},
                "statistics": {
                    "subscriberCount": "12500",
                    "viewCount": "450000",
                    "videoCount": "42",
                },
                "contentDetails": {"relatedPlaylists": {"uploads": "UU12345"}},
            }
        ]
    }
    svc.playlistItems.return_value.list.return_value.execute.return_value = {
        "items": [{"contentDetails": {"videoId": "vid001"}}]
    }
    svc.videos.return_value.list.return_value.execute.return_value = {
        "items": [
            {
                "id": "vid001",
                "snippet": {
                    "title": "Build JARVIS in Python",
                    "publishedAt": "2026-12-01T12:00:00Z",
                },
                "statistics": {
                    "viewCount": "9800",
                    "likeCount": "720",
                    "commentCount": "54",
                },
            }
        ]
    }
    svc.commentThreads.return_value.list.return_value.execute.return_value = {
        "items": [
            {
                "id": "c_clean",
                "snippet": {
                    "topLevelComment": {
                        "id": "c_clean",
                        "snippet": {
                            "authorDisplayName": "Sara",
                            "textDisplay": "Awesome tutorial, really helped me!",
                            "likeCount": 5,
                            "publishedAt": "2026-12-02T10:00:00Z",
                        },
                    }
                },
            },
            {
                "id": "c_spam",
                "snippet": {
                    "topLevelComment": {
                        "id": "c_spam",
                        "snippet": {
                            "authorDisplayName": "SpamBot",
                            "textDisplay": "Free crypto! Check my channel sub4sub",
                            "likeCount": 0,
                            "publishedAt": "2026-12-02T11:00:00Z",
                        },
                    }
                },
            },
        ]
    }
    svc.comments.return_value.insert.return_value.execute.return_value = {
        "id": "reply_001"
    }
    return svc


class TestYouTubeAuth(unittest.TestCase):
    def test_validate_client_secrets_missing_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mgr = YouTubeAuthManager(
                client_secrets_path=os.path.join(tmp, "missing.json"),
                token_path=os.path.join(tmp, "token.json"),
                base_dir=tmp,
            )
            with self.assertRaises(YouTubeAuthError):
                mgr.validate_client_secrets()

    def test_validate_client_secrets_valid_installed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cs_path = os.path.join(tmp, "client_secrets.json")
            with open(cs_path, "w", encoding="utf-8") as fh:
                json.dump({"installed": {"client_id": "abc", "project_id": "demo"}}, fh)
            mgr = YouTubeAuthManager(
                client_secrets_path=cs_path,
                token_path=os.path.join(tmp, "token.json"),
                base_dir=tmp,
            )
            self.assertEqual(mgr.validate_client_secrets(), {"ok": True, "type": "installed"})

    def test_custom_service_builder(self) -> None:
        mock_svc = MagicMock()
        mgr = YouTubeAuthManager(service_builder=lambda name, version: mock_svc)
        self.assertIs(mgr.get_youtube_service(), mock_svc)
        self.assertIs(mgr.get_analytics_service(), mock_svc)


class TestYouTubeUploader(unittest.TestCase):
    def test_generate_seo_metadata_offline_fallback(self) -> None:
        meta = generate_seo_metadata("Python desktop automation", chat_fn=None)
        self.assertIn("Python desktop automation", meta.title)
        self.assertLessEqual(len(meta.title), 100)
        self.assertTrue(len(meta.tags) >= 3)
        self.assertEqual(meta.privacy_status, "private")

    def test_generate_seo_metadata_with_ai_json(self) -> None:
        ai_out = '```json\n{"title": "Master Python Automation", "description": "Full guide.", "tags": ["python", "ai"]}\n```'
        meta = generate_seo_metadata("Python", chat_fn=lambda _p: ai_out)
        self.assertEqual(meta.title, "Master Python Automation")
        self.assertEqual(meta.tags, ["python", "ai"])

    def test_scheduled_upload_requires_publish_at(self) -> None:
        meta = VideoMetadata(title="Demo", description="Desc", privacy_status="scheduled")
        with self.assertRaises(YouTubeUploadError):
            meta.validate()

    def test_upload_video_with_thumbnail(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vid_path = os.path.join(tmp, "clip.mp4")
            thumb_path = os.path.join(tmp, "thumb.jpg")
            with open(vid_path, "wb") as fh:
                fh.write(b"fake-video")
            with open(thumb_path, "wb") as fh:
                fh.write(b"fake-thumb")

            svc = MagicMock()
            req = MagicMock()
            req.next_chunk.side_effect = [(None, {"id": "abc123"})]
            svc.videos.return_value.insert.return_value = req
            svc.thumbnails.return_value.set.return_value.execute.return_value = {}

            uploader = YouTubeUploader(
                svc,
                media_upload_factory=lambda p, mimetype, resumable: {"path": p, "mime": mimetype},
            )
            meta = VideoMetadata(
                title="Scheduled Demo",
                description="Test upload",
                tags=["demo", "jarvis"],
                privacy_status="scheduled",
                publish_at="2027-01-15T18:00:00Z",
                thumbnail_path=thumb_path,
            )
            res = uploader.upload_video(vid_path, meta)
            self.assertTrue(res["ok"])
            self.assertEqual(res["video_id"], "abc123")
            self.assertTrue(res["thumbnail_uploaded"])
            self.assertEqual(res["url"], "https://youtu.be/abc123")


class TestYouTubeAnalytics(unittest.TestCase):
    def test_channel_stats_and_voice_summary(self) -> None:
        yt = _mock_youtube_service()
        an = MagicMock()
        an.reports.return_value.query.return_value.execute.return_value = {"rows": [[3600]]}
        stats = YouTubeAnalytics(yt, analytics_service=an).get_channel_stats(days=28)
        self.assertEqual(stats.subscribers, 12500)
        self.assertEqual(stats.total_views, 450000)
        self.assertEqual(stats.watch_time_minutes, 3600.0)
        self.assertIsNotNone(stats.latest_video)
        summary = stats.format_voice_summary()
        self.assertIn("Ali Tech Lab", summary)
        self.assertIn("12,500 subscribers", summary)
        self.assertIn("60.0 hours of watch time", summary)
        self.assertIn("Build JARVIS in Python", summary)


class TestYouTubeCommunity(unittest.TestCase):
    def test_spam_and_toxic_detection(self) -> None:
        self.assertTrue(is_spam_or_toxic("Free crypto! DM me on telegram @scam")[0])
        self.assertTrue(is_spam_or_toxic("You are an idiot and scammer")[0])
        self.assertFalse(is_spam_or_toxic("Great explanation, thank you!")[0])

    def test_fetch_filters_spam_and_post_requires_confirmation(self) -> None:
        yt = _mock_youtube_service()
        comm = YouTubeCommunity(yt)
        comments = comm.fetch_recent_comments(exclude_flagged=True)
        self.assertEqual(len(comments), 1)
        self.assertEqual(comments[0].author, "Sara")

        # Fail closed when no confirmation callback is provided.
        denied_no_cb = comm.post_reply("c_clean", "Thanks Sara!")
        self.assertFalse(denied_no_cb["ok"])
        self.assertTrue(denied_no_cb.get("requires_confirmation"))
        yt.comments.return_value.insert.assert_not_called()

        # Cancelled when user declines.
        cancelled = comm.post_reply("c_clean", "Thanks Sara!", confirm_callback=lambda _m: False)
        self.assertFalse(cancelled["ok"])
        self.assertTrue(cancelled.get("cancelled"))
        yt.comments.return_value.insert.assert_not_called()

        # Succeeds when user explicitly confirms.
        posted = comm.post_reply("c_clean", "Thanks Sara!", confirm_callback=lambda _m: True)
        self.assertTrue(posted["ok"])
        self.assertEqual(posted["reply_id"], "reply_001")


class TestYouTubeWorker(unittest.TestCase):
    def test_worker_run_once_tracks_new_comments_and_due_uploads(self) -> None:
        yt = _mock_youtube_service()
        seen_batches = []
        worker = YouTubeBackgroundWorker(
            analytics=YouTubeAnalytics(yt),
            community=YouTubeCommunity(yt),
            uploader=MagicMock(upload_video=MagicMock(return_value={"ok": True, "video_id": "up1"})),
            poll_interval_s=60.0,
            on_new_comments=lambda items: seen_batches.append(items),
        )
        task = ScheduledUploadTask(
            task_id="t1",
            video_path="dummy.mp4",
            metadata=VideoMetadata(title="T", description="D", privacy_status="private"),
            run_at_ts=time.time() - 10,
        )
        worker.schedule_upload(task)
        first = worker.run_once()
        self.assertTrue(first["stats_updated"])
        self.assertEqual(first["new_comments"], 1)
        self.assertEqual(first["uploads_executed"], 1)
        self.assertTrue(task.completed)
        self.assertEqual(len(seen_batches), 1)

        # Second run does not re-notify already seen comments.
        second = worker.run_once()
        self.assertEqual(second["new_comments"], 0)
        self.assertEqual(second["uploads_executed"], 0)


class TestYouTubeFeaturePlugin(unittest.TestCase):
    def setUp(self) -> None:
        self.orig_auth = youtube_automation._state["auth"]
        self.orig_worker = youtube_automation._state["worker"]
        self.mock_yt = _mock_youtube_service()
        youtube_automation._state["auth"] = YouTubeAuthManager(
            service_builder=lambda _n, _v: self.mock_yt
        )

    def tearDown(self) -> None:
        youtube_automation._state["auth"] = self.orig_auth
        youtube_automation._state["worker"] = self.orig_worker

    def test_handle_seo_stats_comments_and_reply(self) -> None:
        spoken = []
        confirms = []

        class FakeApi:
            project_dir = os.getcwd()
            chat = None

            def log(self, _text: str) -> None:
                pass

            def ask_confirm(self, label, action, speak):
                confirms.append(label)
                action()

        api = FakeApi()

        self.assertTrue(
            youtube_automation.handle(
                "Generate YouTube title, description, and tags for AI assistants",
                spoken.append,
                api,
            )
        )
        self.assertIn("Suggested YouTube title", spoken[-1])

        self.assertTrue(
            youtube_automation.handle("Check my YouTube channel stats", spoken.append, api)
        )
        self.assertIn("Ali Tech Lab", spoken[-1])

        self.assertTrue(
            youtube_automation.handle(
                "Read latest comments on my recent video", spoken.append, api
            )
        )
        self.assertIn("Sara", spoken[-1])

        self.assertTrue(
            youtube_automation.handle("Reply to comments on my video", spoken.append, api)
        )
        self.assertEqual(len(confirms), 1)
        self.assertIn("Reply posted to Sara", spoken[-1])

        # Unrelated command returns False so Jarvis continues routing normally.
        self.assertFalse(youtube_automation.handle("what time is it", spoken.append, api))


if __name__ == "__main__":
    unittest.main()
