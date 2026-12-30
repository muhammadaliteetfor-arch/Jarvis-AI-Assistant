"""Phase 4 verification tests: adaptive VAD, PTT monitor, streamed PCM TTS + echo-gated barge-in,
single-window/multi-monitor UIA screen capture, quiet hours, scheduled briefings, and smart blockers.
"""
import datetime
import json
import os
import queue
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

from core.job_runner import BackgroundJobRunner
from core.proactive import ProactiveWatcher, detect_calendar_clashes
from core.voice_pipeline import (
    AdaptiveVAD,
    PushToTalkMonitor,
    StreamingTTSPlayer,
    run_echo_gated_barge_in,
)
from core.win_uia import capture_screen_region, format_uia_summary


class Phase4VoiceScreenProactiveTests(unittest.TestCase):
    def test_adaptive_vad_and_ptt_monitor(self):
        vad = AdaptiveVAD()
        thr = vad.threshold_for(80.0)
        self.assertGreaterEqual(thr, 200.0)

        # Short crisp command endpoints dramatically faster than legacy 1.6s wait
        h_short = vad.compute_hangover_s(utterance_s=0.7, peak_rms=2400.0, noise_floor=80.0)
        h_long = vad.compute_hangover_s(utterance_s=4.5, peak_rms=900.0, noise_floor=120.0)
        self.assertLess(h_short, 0.7)
        self.assertLess(h_short, h_long)
        self.assertLessEqual(h_long, 0.90)

        events = []
        state = {"down": False}
        mon = PushToTalkMonitor(
            get_preset_fn=lambda: "f9",
            on_press=lambda: events.append("press"),
            on_release=lambda: events.append("release"),
        )
        self.assertEqual(mon.hotkey_label(), "F9")
        with patch("core.voice_pipeline.is_vk_combo_down", side_effect=lambda _vks: state["down"]):
            mon.poll_once()
            self.assertEqual(events, [])
            state["down"] = True
            mon.poll_once()
            state["down"] = False
            mon.poll_once()
        self.assertEqual(events, ["press", "release"])

    def test_streaming_pcm_playback_and_echo_gated_barge_in(self):
        # 1. Test StreamingTTSPlayer.play_pcm tracks RMS and aborts promptly on stop_event
        rms_seen = []
        player = StreamingTTSPlayer(sample_rate=24000, on_chunk_rms=rms_seen.append)
        stop_ev = threading.Event()
        written_blocks = []

        class _FakeOutputStream:
            def __init__(self, **kwargs):
                self.aborted = False

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def write(self, arr):
                written_blocks.append(len(arr))
                if len(written_blocks) == 3:
                    stop_ev.set()

            def abort(self):
                self.aborted = True

        class _FakeSDOut:
            OutputStream = _FakeOutputStream

        tone = (np.sin(np.linspace(0, 40 * np.pi, 24000)) * 8000).astype("int16")
        ok = player.play_pcm(tone, stop_ev, sd_mod=_FakeSDOut, block_ms=40)
        self.assertTrue(ok)
        self.assertEqual(len(written_blocks), 3)
        self.assertTrue(any(v > 1000.0 for v in rms_seen))
        self.assertEqual(player.current_speaker_rms(), 0.0)

        # 2. Test echo-gated barge-in interrupts and captures interrupting utterance
        barge_stop = threading.Event()
        barge_done = threading.Event()
        captured = queue.Queue()
        interrupted = threading.Event()
        vad = AdaptiveVAD(min_hangover_s=0.16, max_hangover_s=0.25)

        chunk = int(0.08 * 16000)
        soft_noise = (np.ones((chunk, 1), dtype="int16") * 120)
        loud_voice = (np.sin(np.linspace(0, 20 * np.pi, chunk)) * 12000).astype("int16").reshape(-1, 1)
        trailing_silence = np.zeros((chunk, 1), dtype="int16")
        seq = [soft_noise, loud_voice, loud_voice, loud_voice, loud_voice, trailing_silence, trailing_silence, trailing_silence, trailing_silence]

        class _FakeInputStream:
            def __init__(self, **kwargs):
                self.idx = 0

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, n):
                if self.idx < len(seq):
                    d = seq[self.idx]
                    self.idx += 1
                    return d, False
                barge_done.set()
                return np.zeros((n, 1), dtype="int16"), False

        class _FakeSDIn:
            InputStream = _FakeInputStream

        t = run_echo_gated_barge_in(
            stop_event=barge_stop,
            done_event=barge_done,
            noise_level=90.0,
            speaker_rms_fn=lambda: 1500.0,
            on_interrupt=interrupted.set,
            captured_queue=captured,
            vad=vad,
            fs=16000,
            sd_mod=_FakeSDIn,
            is_running_fn=lambda: True,
        )
        t.join(timeout=3.0)
        self.assertTrue(interrupted.is_set())
        self.assertFalse(captured.empty())
        samples = captured.get_nowait()
        self.assertGreater(len(samples), chunk * 3)

    def test_single_window_and_multi_monitor_capture_plus_uia_redaction(self):
        hide_calls = []
        show_calls = []
        grab_calls = []

        def _fake_grab(bbox=None, all_screens=False):
            grab_calls.append((bbox, all_screens))
            return Image.new("RGB", (400, 300), color=(20, 40, 80))

        # Single external window avoids hiding HUD entirely
        with patch("core.win_uia.get_window_rect", return_value=(100, 50, 900, 650)), \
             patch("PIL.ImageGrab.grab", side_effect=_fake_grab):
            url, meta = capture_screen_region(
                mode="window",
                target_hwnd=12345,
                hud_hwnd=99999,
                hide_fn=lambda: hide_calls.append(1),
                show_fn=lambda: show_calls.append(1),
            )
            self.assertTrue(url.startswith("data:image/jpeg;base64,"))
            self.assertEqual(meta["mode"], "window")
            self.assertEqual((meta["origin_x"], meta["origin_y"]), (100, 50))
            self.assertEqual(hide_calls, [])
            self.assertEqual(grab_calls[0], ((100, 50, 900, 650), True))

        # Multi-monitor mode uses all_screens=True
        with patch("core.win_uia.get_virtual_screen_bounds", return_value=(-1920, 0, 3840, 1080)), \
             patch("PIL.ImageGrab.grab", side_effect=_fake_grab):
            _, meta2 = capture_screen_region(
                mode="all_monitors",
                target_hwnd=12345,
                hud_hwnd=99999,
                hide_fn=lambda: hide_calls.append(1),
                show_fn=lambda: show_calls.append(1),
            )
            self.assertEqual(meta2["mode"], "all_monitors")
            self.assertEqual(meta2["origin_x"], -1920)
            self.assertEqual(len(hide_calls), 1)
            self.assertEqual(len(show_calls), 1)

        summary = format_uia_summary([
            {"type": "button", "name": "Deploy Build", "center": [512, 240]},
            {"type": "edit", "name": "API ghp_abcdefghijklmnopqrstuvwxyz123456", "center": [300, 120]},
        ])
        self.assertIn("[button] Deploy Build @(512,240)", summary)

    def test_proactive_quiet_hours_blockers_and_scheduled_briefings(self):
        clashes = detect_calendar_clashes([
            {"title": "Standup", "time": "10:00 AM", "duration_min": 45},
            {"title": "Client Call", "time": "10:30 AM", "duration_min": 30},
            {"title": "Lunch", "time": "01:00 PM", "duration_min": 30},
        ])
        self.assertEqual(len(clashes), 1)
        self.assertEqual(clashes[0][0]["title"], "Standup")

        with tempfile.TemporaryDirectory() as tmp:
            spoken = []
            logs = []
            briefings = []
            today = datetime.date.today()
            yesterday = (today - datetime.timedelta(days=1)).isoformat()
            now_dt = datetime.datetime(today.year, today.month, today.day, 10, 0)
            soon_time = (now_dt + datetime.timedelta(minutes=5)).strftime("%I:%M %p")

            settings = {
                "quiet_hours": {"enabled": True, "start": "22:00", "end": "07:00"},
                "briefing_schedule": {"morning_enabled": True, "morning_time": "09:00", "evening_enabled": False, "evening_time": "19:00"},
            }
            events = [
                {"title": "Design Sync", "time": soon_time, "duration_min": 45},
                {"title": "Overlap Review", "time": soon_time, "duration_min": 30},
            ]
            tasks_list = [
                {"text": "Submit report", "done": False, "due_date": yesterday},
            ]

            runner = BackgroundJobRunner(max_workers=1)
            try:
                def _fail_job(_ce, _lf, _sp):
                    raise RuntimeError("pytest assertion failure")

                runner.submit("Run test suite", _fail_job)
                time.sleep(0.15)

                pw = ProactiveWatcher(
                    os.path.join(tmp, "watchers.json"),
                    lambda: True,
                    lambda msg: spoken.append(msg),
                    lambda msg: logs.append(msg),
                    get_settings_fn=lambda: settings,
                    get_events_fn=lambda off=0: events if off == 0 else [],
                    get_tasks_fn=lambda: tasks_list,
                    get_jobs_fn=lambda limit=12: runner.list_jobs(limit=limit),
                    trigger_briefing_fn=lambda sp, mode="morning": briefings.append(mode),
                )

                # Quiet hours check across midnight wraparound
                self.assertTrue(pw.in_quiet_hours(datetime.datetime(today.year, today.month, today.day, 23, 30)))
                self.assertTrue(pw.in_quiet_hours(datetime.datetime(today.year, today.month, today.day, 6, 15)))
                self.assertFalse(pw.in_quiet_hours(now_dt))

                hits = pw.evaluate_blockers(now_dt=now_dt, emit=True)
                kinds = {h["kind"] for h in hits}
                self.assertTrue({"clash", "upcoming_meeting", "overdue_task", "job_failed"}.issubset(kinds))

                # Drain queued callable briefing & execute it
                brief_fns = [s for s in spoken if callable(s)]
                self.assertEqual(len(brief_fns), 1)
                brief_fns[0](lambda _t: None)
                self.assertEqual(briefings, ["morning"])

                # Repeat check does not spam duplicate spoken alerts or duplicate briefing
                spoken_before = len(spoken)
                pw.evaluate_blockers(now_dt=now_dt, emit=True)
                self.assertEqual(len(spoken), spoken_before)

                # State persisted to proactive_state.json
                pw._seen_mails.add("msg-999")
                pw._save_state()
                pw2 = ProactiveWatcher(
                    os.path.join(tmp, "watchers.json"),
                    lambda: True,
                    lambda msg: None,
                    lambda msg: None,
                )
                self.assertIn("msg-999", pw2._seen_mails)
            finally:
                runner.shutdown(wait=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
