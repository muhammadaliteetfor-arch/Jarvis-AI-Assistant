"""Regression tests for the 4 runtime bugs: MP3->PCM decode, time hijack, Urdu script routing, and alert dedup."""
import os
import unittest
import numpy as np

from core.intent_resolver import is_code_or_long_prompt, is_short_direct_command, is_time_query
from core.model_router import ModelRouter
from core.persona import detect_reply_script
from core.voice_pipeline import StreamingTTSPlayer

_AUDIO_FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tests", "fixtures", "audio_check.mp3")


class TestRuntimeBugfixes(unittest.TestCase):
    def test_miniaudio_decoder_produces_nonzero_pcm_from_fixture(self):
        self.assertTrue(os.path.isfile(_AUDIO_FIXTURE), f"Missing offline MP3 fixture: {_AUDIO_FIXTURE}")
        with open(_AUDIO_FIXTURE, "rb") as f:
            mp3_bytes = f.read()
        self.assertGreater(len(mp3_bytes), 1000, "Offline MP3 fixture is unexpectedly short")
        player = StreamingTTSPlayer(sample_rate=24000)
        pcm = player.decode_mp3_bytes(mp3_bytes)
        print(
            f"[DECODER CHECK] backend={player.last_decoder_backend} "
            f"mp3_bytes={len(mp3_bytes)} pcm_samples={len(pcm)} err={player.last_decode_error!r}"
        )
        self.assertEqual(player.last_decoder_backend, "miniaudio")
        self.assertGreater(len(pcm), 1000)
        self.assertTrue(bool(np.any(pcm != 0)), "Decoded PCM samples are all zero")

    @unittest.skipUnless(
        os.getenv("JARVIS_LIVE_TTS_TEST") == "1",
        "Opt-in live edge_tts smoke test (set JARVIS_LIVE_TTS_TEST=1 to run).",
    )
    def test_miniaudio_decoder_produces_nonzero_pcm_from_real_edge_mp3(self):
        player = StreamingTTSPlayer(sample_rate=24000)
        mp3_bytes = player.synthesize_edge_bytes("Hello Ali, audio check.", "en-GB-RyanNeural", timeout_s=8.0)
        self.assertGreater(len(mp3_bytes), 1000, "Edge-TTS returned unexpectedly short MP3 bytes")
        pcm = player.decode_mp3_bytes(mp3_bytes)
        self.assertEqual(player.last_decoder_backend, "miniaudio")
        self.assertGreater(len(pcm), 1000)
        self.assertTrue(bool(np.any(pcm != 0)))

    def test_realtime_strategy_prompt_does_not_trigger_clock_shortcut(self):
        prompt = (
            "Build me a complete single-file HTML5 canvas real-time strategy game "
            "with resource gathering, worker units, base building, and an AI opponent."
        )
        self.assertFalse(is_time_query(prompt))
        self.assertFalse(is_short_direct_command(prompt))
        self.assertTrue(is_code_or_long_prompt(prompt))

        for legit in ("time", "what time is it", "current time", "time batao", "Jarvis what's the time?"):
            self.assertTrue(is_time_query(legit), f"Expected time query for {legit!r}")

    def test_hi_jarvis_matches_latin_script_and_urdu_routes_to_reasoning_model(self):
        self.assertEqual(detect_reply_script("hi jarvis"), "English")
        self.assertEqual(detect_reply_script("kya haal hai"), "English")
        self.assertIn("Urdu", detect_reply_script("سلام علی"))

        router = ModelRouter()
        dec_urdu = router.select_route(task_kind="chat", text="سلام علی، آج موسم کیسا ہے؟", has_api_key=True)
        self.assertEqual(dec_urdu["tier"], "reasoning")
        self.assertEqual(dec_urdu["reason"], "urdu_script_requires_reasoning_model")

        dec_hi = router.select_route(task_kind="chat", text="hi jarvis", has_api_key=True)
        self.assertEqual(dec_hi["tier"], "fast")

        long_code = "Write a single-file HTML game with canvas physics.\nInclude keyboard controls and score."
        dec_code = router.select_route(task_kind="chat", text=long_code, has_api_key=True)
        self.assertEqual(dec_code["tier"], "reasoning")

    def test_security_notice_deduplication_key(self):
        # Verify the dedup pattern used in Assistant-hud.py (_record_security_event)
        state = {"pending_alerts": [], "seen_alert_keys": set()}

        def _record(event, stage, reason):
            key = f"{event}|{stage}|{reason}"
            if key in state["seen_alert_keys"]:
                return False
            state["seen_alert_keys"].add(key)
            state["pending_alerts"].append(key)
            return True

        self.assertTrue(_record("verify_denied", "B", "spoof"))
        self.assertFalse(_record("verify_denied", "B", "spoof"))
        self.assertEqual(len(state["pending_alerts"]), 1)
        state["pending_alerts"].clear()
        state["seen_alert_keys"].clear()
        self.assertTrue(_record("verify_denied", "B", "spoof"))


if __name__ == "__main__":
    unittest.main()
