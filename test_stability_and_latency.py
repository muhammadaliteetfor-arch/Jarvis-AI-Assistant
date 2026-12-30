"""Deterministic regression tests for latency, tool pruning, turn cancellation, and TTS serialization."""
import asyncio
import os
import tempfile
import unittest
from unittest import mock

from core.agent_tools import BUILTIN_TOOLS, get_shared_http_session, select_relevant_tools
from core.model_router import get_tier_budget
from core.proactive import ProactiveWatcher
from core.voice_pipeline import StreamingTTSPlayer
from core.voice_turn import VoiceTurnController


class TestStabilityAndLatency(unittest.TestCase):
    def test_select_relevant_tools_prunes_simple_and_scopes_groups(self):
        # Simple chat turn gets ZERO tool schemas (fast & lean)
        simple = select_relevant_tools("how are you doing today?", BUILTIN_TOOLS)
        self.assertEqual(simple, [])

        # PC query only gets PC/window tools (not calendar/git/etc.)
        pc = select_relevant_tools("open chrome and snap window left", BUILTIN_TOOLS)
        pc_names = {t["function"]["name"] for t in pc}
        self.assertIn("app_control", pc_names)
        self.assertIn("window_control", pc_names)
        self.assertNotIn("manage_calendar", pc_names)
        self.assertNotIn("workspace_command", pc_names)

        # File query gets file tools
        files = select_relevant_tools("rename my pdf file and undo", BUILTIN_TOOLS)
        f_names = {t["function"]["name"] for t in files}
        self.assertIn("file_ops", f_names)
        self.assertIn("undo_last_action", f_names)

        # Never exceeds max_tools cap
        heavy = select_relevant_tools("open file search web task reminder calendar email mcp", BUILTIN_TOOLS, max_tools=5)
        self.assertLessEqual(len(heavy), 5)

    def test_per_tier_timeouts_and_retry_budgets(self):
        fast = get_tier_budget("fast")
        self.assertLessEqual(fast["timeout_s"], 12.0)
        self.assertLessEqual(fast["max_retries"], 1)

        reasoning = get_tier_budget("reasoning")
        self.assertLessEqual(reasoning["timeout_s"], 25.0)
        self.assertLessEqual(reasoning["max_retries"], 1)
        self.assertLessEqual(reasoning["max_tool_steps"], 3)

    def test_shared_http_session_reused(self):
        s1 = get_shared_http_session()
        s2 = get_shared_http_session()
        self.assertIs(s1, s2)

    def test_voice_turn_generation_id_invalidates_stale_turns(self):
        cancelled = {"n": 0}
        ctrl = VoiceTurnController(on_cancel_callback=lambda: cancelled.__setitem__("n", cancelled["n"] + 1))

        t1 = ctrl.begin_turn()
        self.assertFalse(ctrl.is_stale(t1))

        t2 = ctrl.begin_turn()
        self.assertTrue(ctrl.is_stale(t1))
        self.assertFalse(ctrl.is_stale(t2))

        ctrl.cancel("stop")
        self.assertTrue(ctrl.is_stale(t2))
        self.assertEqual(cancelled["n"], 1)

    def test_tts_player_has_play_lock_and_synthesis_timeout(self):
        player = StreamingTTSPlayer(sample_rate=24000)
        self.assertTrue(hasattr(player, "_play_lock"))

        class _SlowComm:
            def __init__(self, *_a, **_kw):
                pass

            async def stream(self):
                await asyncio.sleep(5.0)
                yield {"type": "audio", "data": b"\x00" * 200}

        with mock.patch("edge_tts.Communicate", _SlowComm):
            with self.assertRaises(asyncio.TimeoutError):
                player.synthesize_edge_bytes("hi", "en-GB-RyanNeural", timeout_s=1.0)

    def test_proactive_watcher_does_not_spawn_duplicate_threads(self):
        with tempfile.TemporaryDirectory() as tmp:
            w = ProactiveWatcher(
                os.path.join(tmp, "watchers.json"),
                is_running=lambda: False,
                queue_speak=lambda _m: None,
                log_fn=lambda _m: None,
            )
            w.start()
            first = w._thread
            w.start()
            second = w._thread
            self.assertIs(first, second)
            w.stop()


if __name__ == "__main__":
    unittest.main()
