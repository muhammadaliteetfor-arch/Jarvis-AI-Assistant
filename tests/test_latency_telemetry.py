"""Unit tests for lightweight per-turn voice latency telemetry."""
import json
import os
import tempfile
import unittest
from unittest.mock import patch

from core.agent_tools import run_tool_agent
from core.latency_telemetry import TurnLatencyTracker
from core.model_router import ModelRouter


class _FakeResp:
    def __init__(self, status_code: int, payload: dict):
        self.status_code = status_code
        self._payload = payload
        self.content = json.dumps(payload).encode("utf-8")
        self.headers = {}

    def json(self):
        return self._payload


class TestLatencyTelemetry(unittest.TestCase):
    def test_stage_accumulation_and_skipped_stages_default_to_zero(self):
        tracker = TurnLatencyTracker()
        tracker.record_ms("stt", 420.4)
        tracker.record_ms("llm", 300.2)
        tracker.record_ms("llm", 480.3)
        tracker.record_ms("route", 1.2)
        tracker.set_meta(route="cloud", tools_used=False)

        snap = tracker.snapshot()
        self.assertEqual(snap["route"], "cloud")
        self.assertFalse(snap["tools_used"])
        self.assertEqual(snap["stt_ms"], 420)
        self.assertEqual(snap["route_ms"], 1)
        self.assertEqual(snap["llm_ms"], 780)
        self.assertEqual(snap["tools_ms"], 0)
        self.assertEqual(snap["tts_ms"], 0)
        self.assertGreaterEqual(snap["total_ms"], 0)
        self.assertEqual(
            set(snap.keys()),
            {"ts", "route", "tools_used", "stt_ms", "route_ms", "llm_ms", "tools_ms", "tts_ms", "total_ms"},
        )

    def test_emit_writes_console_line_and_jsonl_creating_directory(self):
        lines = []
        with tempfile.TemporaryDirectory() as tmp:
            log_path = os.path.join(tmp, "nested", "logs", "voice_latency.jsonl")
            tracker = TurnLatencyTracker(route="local")
            tracker.record_ms("llm", 250)
            tracker.set_meta(tools_used=True)
            tracker.record_ms("tools", 90)
            snap = tracker.emit(log_fn=lines.append, log_path=log_path)

            self.assertEqual(len(lines), 1)
            self.assertIn("[LATENCY] route=local tools=yes", lines[0])
            self.assertIn("llm_ms=250", lines[0])
            self.assertIn("tools_ms=90", lines[0])
            self.assertTrue(os.path.isfile(log_path))
            with open(log_path, "r", encoding="utf-8") as f:
                loaded = json.loads(f.read().strip())
            self.assertEqual(loaded, snap)

    def test_emit_never_raises_on_disk_io_failure(self):
        lines = []
        tracker = TurnLatencyTracker(route="cloud")
        with patch("builtins.open", side_effect=OSError("disk full")):
            snap = tracker.emit(log_fn=lines.append, log_path="logs/voice_latency.jsonl")
        self.assertTrue(tracker.emitted)
        self.assertEqual(snap["route"], "cloud")
        self.assertEqual(len(lines), 1)

    def test_run_tool_agent_populates_latency_tracker(self):
        step1 = _FakeResp(
            200,
            {
                "choices": [
                    {
                        "message": {
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "tc_1",
                                    "type": "function",
                                    "function": {
                                        "name": "manage_tasks",
                                        "arguments": json.dumps({"action": "list"}),
                                    },
                                }
                            ],
                        }
                    }
                ]
            },
        )
        step2 = _FakeResp(200, {"choices": [{"message": {"content": "You have no pending tasks."}}]})
        tracker = TurnLatencyTracker()
        ctx = {
            "log": lambda _m: None,
            "tasks": [],
            "model_router": ModelRouter(),
            "latency_tracker": tracker,
        }
        with patch("core.agent_tools._post_with_retry", side_effect=[(step1, ""), (step2, "")]):
            reply = run_tool_agent(
                "list my tasks",
                "system",
                [],
                "openai/gpt-oss-20b",
                "fake-key-for-test",
                ctx,
                offline_llm=None,
                on_sentence=None,
                max_tool_steps=3,
            )
        self.assertEqual(reply, "You have no pending tasks.")
        snap = tracker.snapshot()
        self.assertEqual(snap["route"], "cloud")
        self.assertTrue(snap["tools_used"])
        self.assertGreaterEqual(snap["route_ms"], 0)
        self.assertGreaterEqual(snap["llm_ms"], 0)
        self.assertGreaterEqual(snap["tools_ms"], 0)

    def test_emit_is_idempotent_on_same_tracker(self):
        lines = []
        with tempfile.TemporaryDirectory() as tmp:
            log_path = os.path.join(tmp, "voice_latency.jsonl")
            tracker = TurnLatencyTracker(route="shortcut")
            tracker.record_ms("stt", 120)
            first = tracker.emit(log_fn=lines.append, log_path=log_path)
            tracker.record_ms("tts", 999)
            second = tracker.emit(log_fn=lines.append, log_path=log_path)

            self.assertEqual(first, second)
            self.assertEqual(second["tts_ms"], 0)
            self.assertEqual(len(lines), 1)
            with open(log_path, "r", encoding="utf-8") as f:
                rows = [ln for ln in f.read().splitlines() if ln.strip()]
            self.assertEqual(len(rows), 1)

    def test_shortcut_branch_emits_shortcut_route_with_stt_and_tts(self):
        lines = []
        with tempfile.TemporaryDirectory() as tmp:
            log_path = os.path.join(tmp, "voice_latency.jsonl")
            tracker = TurnLatencyTracker(route="shortcut")
            tracker.record_ms("stt", 315.0)
            try:
                with tracker.stage("tts"):
                    pass
            finally:
                tracker.emit(log_fn=lines.append, log_path=log_path)

            self.assertEqual(len(lines), 1)
            self.assertIn("route=shortcut tools=no stt_ms=315", lines[0])
            with open(log_path, "r", encoding="utf-8") as f:
                rows = [json.loads(ln) for ln in f.read().splitlines() if ln.strip()]
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["route"], "shortcut")
            self.assertFalse(rows[0]["tools_used"])
            self.assertEqual(rows[0]["stt_ms"], 315)
            self.assertGreaterEqual(rows[0]["tts_ms"], 0)

    def test_agent_branch_reuses_outer_tracker_and_emits_once(self):
        lines = []
        with tempfile.TemporaryDirectory() as tmp:
            log_path = os.path.join(tmp, "voice_latency.jsonl")
            outer_tracker = TurnLatencyTracker(route="shortcut")
            outer_tracker.record_ms("stt", 210.0)
            try:
                # Simulate answer_with_agent(..., tracker=outer_tracker): owns_tracker=False
                step = _FakeResp(200, {"choices": [{"message": {"content": "Hello Ali."}}]})
                ctx = {
                    "log": lambda _m: None,
                    "model_router": ModelRouter(),
                    "latency_tracker": outer_tracker,
                }
                with patch("core.agent_tools._post_with_retry", return_value=(step, "")):
                    reply = run_tool_agent(
                        "hello",
                        "system",
                        [],
                        "openai/gpt-oss-20b",
                        "fake-key-for-test",
                        ctx,
                        offline_llm=None,
                        on_sentence=None,
                    )
                self.assertEqual(reply, "Hello Ali.")
                # No emit happened inside run_tool_agent / inner branch
                self.assertFalse(outer_tracker.emitted)
            finally:
                outer_tracker.emit(log_fn=lines.append, log_path=log_path)

            self.assertEqual(len(lines), 1)
            with open(log_path, "r", encoding="utf-8") as f:
                rows = [json.loads(ln) for ln in f.read().splitlines() if ln.strip()]
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["route"], "cloud")
            self.assertEqual(rows[0]["stt_ms"], 210)
            self.assertGreaterEqual(rows[0]["llm_ms"], 0)


if __name__ == "__main__":
    unittest.main()
