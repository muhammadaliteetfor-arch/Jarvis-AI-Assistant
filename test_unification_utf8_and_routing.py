"""Regression tests for UTF-8 mojibake repair, STT word collapse, memory routing, and dictation gating."""
import os
import unittest

from core.intent_resolver import (
    collapse_repeated_words,
    is_explicit_dictation,
    is_memory_query,
)
from core.text_encoding import decode_http_utf8, ensure_utf8_env, fix_mojibake


class _FakeResp:
    def __init__(self, raw_bytes):
        self.content = raw_bytes


class TestUnificationUtf8AndRouting(unittest.TestCase):
    def test_fix_mojibake_repairs_urdu_and_preserves_valid_text(self):
        original_urdu = "سلام علی، آپ کیسے ہیں؟"
        mangled = original_urdu.encode("utf-8").decode("latin-1")
        self.assertNotEqual(mangled, original_urdu)
        self.assertEqual(fix_mojibake(mangled), original_urdu)
        # Valid Urdu, Hindi, and English remain untouched
        self.assertEqual(fix_mojibake(original_urdu), original_urdu)
        self.assertEqual(fix_mojibake("नमस्ते अली"), "नमस्ते अली")
        self.assertEqual(fix_mojibake("Hello Ali, everything works!"), "Hello Ali, everything works!")

    def test_decode_http_utf8_and_env(self):
        ensure_utf8_env()
        self.assertEqual(os.environ.get("PYTHONUTF8"), "1")
        self.assertEqual(os.environ.get("PYTHONIOENCODING"), "utf-8")
        sample = "آواز ٹھیک ہے"
        resp = _FakeResp(sample.encode("utf-8"))
        self.assertEqual(decode_http_utf8(resp), sample)

    def test_collapse_repeated_stt_words(self):
        self.assertEqual(collapse_repeated_words("tell me about about about python"), "tell me about python")
        self.assertEqual(collapse_repeated_words("ruko ruko ruko"), "ruko")
        self.assertEqual(collapse_repeated_words("open chrome"), "open chrome")

    def test_memory_query_routing(self):
        for q in (
            "what do you remember about my project?",
            "check in memory for my api notes",
            "yaad hai mera birthday?",
            "meri memory mein kya hai",
        ):
            self.assertTrue(is_memory_query(q), f"Expected memory query for {q!r}")
        self.assertFalse(is_memory_query("who is Albert Einstein"))

    def test_code_requests_never_trigger_typing_mode(self):
        for code_req in (
            "write code for a calculator",
            "code likh ke do python mein",
            "write a python script to sort files",
            "build me an html canvas game",
        ):
            self.assertFalse(is_explicit_dictation(code_req), f"Must NOT enter typing mode for {code_req!r}")
        for dict_req in ("type this hello world", "type into notepad meeting notes", "dictate dear sir"):
            self.assertTrue(is_explicit_dictation(dict_req), f"Expected dictation for {dict_req!r}")


if __name__ == "__main__":
    unittest.main()
