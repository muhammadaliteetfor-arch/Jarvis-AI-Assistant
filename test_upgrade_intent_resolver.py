"""Offline unit tests for core.intent_resolver."""
import unittest

from core.intent_resolver import (
    format_ambiguity_question,
    is_interrupt_command,
    is_undo_command,
    match_candidates,
    normalize_transcript,
    resolve_alias,
    resolve_intent,
)


class TestIntentResolver(unittest.TestCase):
    def test_interrupt_commands_multilingual(self):
        for phrase in ("stop", "cancel", "ruko", "bas", "chhoro", "band karo", "never mind", "رکو", "بس", "रोको", "Jarvis ruko"):
            self.assertTrue(is_interrupt_command(phrase), f"Expected interrupt for {phrase!r}")
        for non in ("open chrome", "tell me a joke", "khol do whatsapp"):
            self.assertFalse(is_interrupt_command(non), f"Did not expect interrupt for {non!r}")

    def test_undo_commands_multilingual(self):
        for phrase in ("undo that", "pichla kaam wapas karo", "rollback", "پچھلا کام واپس کرو"):
            self.assertTrue(is_undo_command(phrase), f"Expected undo for {phrase!r}")
        self.assertFalse(is_undo_command("open downloads"))

    def test_typo_tolerant_aliases(self):
        cases = [
            ("vis code", "vs code"),
            ("code", "vs code"),
            ("krome", "chrome"),
            ("watsap", "whatsapp"),
            ("whatsap", "whatsapp"),
            ("kalkulator", "calculator"),
            ("spotifi", "spotify"),
        ]
        for raw, expected in cases:
            got, score = resolve_alias(raw)
            self.assertEqual(got, expected, f"Expected {raw!r} -> {expected!r}, got {got!r}")
            self.assertGreaterEqual(score, 0.78)

    def test_roman_urdu_urdu_and_hindi_intent_resolution(self):
        r1 = resolve_intent("watsap khol do")
        self.assertEqual(r1.intent, "open")
        self.assertEqual(r1.target, "whatsapp")

        r2 = resolve_intent("open vis code")
        self.assertEqual(r2.intent, "open")
        self.assertEqual(r2.target, "vs code")

        r3 = resolve_intent("krome band karo")
        self.assertEqual(r3.intent, "close")
        self.assertEqual(r3.target, "chrome")

        r4 = resolve_intent("کروم کھولو")
        self.assertEqual(r4.intent, "open")
        self.assertEqual(r4.target, "chrome")

        r5 = resolve_intent("wapas jao")
        self.assertEqual(r5.intent, "back")

        r6 = resolve_intent("ruko")
        self.assertEqual(r6.intent, "interrupt")

    def test_ambiguity_question_names_top_two_choices(self):
        res = match_candidates("report", ["report_final.pdf", "report_draft.pdf", "music.mp3"])
        self.assertTrue(res["ambiguous"])
        self.assertEqual(len(res["top_two"]), 2)
        q = format_ambiguity_question(res["top_two"])
        self.assertIn("report_final.pdf", q)
        self.assertIn("report_draft.pdf", q)
        self.assertTrue(q.endswith("?"))

    def test_normalize_preserves_urdu_and_hindi(self):
        self.assertEqual(normalize_transcript("  Café!  "), "cafe")
        self.assertEqual(normalize_transcript("رکو!"), "رکو")
        self.assertEqual(normalize_transcript("रोको!"), "रोको")


if __name__ == "__main__":
    unittest.main()
