"""Offline unit tests for core.persona and first_win_transcribe / non-Qt decoder."""
import time
import unittest

from core.persona import build_voice_persona_prompt, polish_for_speech, select_edge_voices
from core.voice_pipeline import StreamingTTSPlayer, first_win_transcribe


class TestVoicePersonaAndSTT(unittest.TestCase):
    def test_script_aware_voice_selection(self):
        self.assertEqual(select_edge_voices("Hello Ali")[0], "en-GB-RyanNeural")
        self.assertEqual(select_edge_voices("سلام علی")[0], "ur-PK-AsadNeural")
        self.assertEqual(select_edge_voices("नमस्ते अली")[0], "hi-IN-MadhurNeural")

    def test_polish_for_speech_strips_markdown_and_emoji(self):
        raw = "**Sure!** Here is a list:\n- First item ✅\n- Second item https://example.com\n```python\nprint(1)\n```"
        clean = polish_for_speech(raw)
        self.assertNotIn("**", clean)
        self.assertNotIn("✅", clean)
        self.assertNotIn("https://", clean)
        self.assertIn("code is shown on the screen", clean)

    def test_persona_prompt_mentions_timezone_and_short_replies(self):
        p = build_voice_persona_prompt()
        self.assertIn("Asia/Karachi", p)
        self.assertIn("1 to 2 short sentences", p)

    def test_first_win_transcribe_returns_immediately_on_confident_whisper(self):
        def _fast_whisper():
            return "open vs code"

        def _slow_google():
            time.sleep(2.5)
            return ["open vis code"]

        t0 = time.monotonic()
        res = first_win_transcribe(
            [("whisper", _fast_whisper), ("en", _slow_google)],
            timeout_s=5.0,
            preferred_tag="whisper",
        )
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 0.8)
        self.assertEqual(res, [("whisper", "open vs code")])

    def test_decoder_empty_bytes_returns_empty_pcm(self):
        player = StreamingTTSPlayer(sample_rate=24000)
        pcm = player.decode_mp3_bytes(b"")
        self.assertEqual(len(pcm), 0)


if __name__ == "__main__":
    unittest.main()
