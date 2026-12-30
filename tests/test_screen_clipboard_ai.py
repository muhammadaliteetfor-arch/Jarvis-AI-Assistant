"""Offline unit tests for core.screen_clipboard_ai.

Run:  python test_screen_clipboard_ai.py
"""
import unittest

from core.screen_clipboard_ai import (
    ScreenClipboardAI,
    build_clipboard_prompt,
    classify_clipboard,
)


class TestClipboardClassifier(unittest.TestCase):
    def test_classify_kinds(self):
        self.assertEqual(classify_clipboard(""), "empty")
        self.assertEqual(classify_clipboard("https://github.com/openai"), "url")
        self.assertEqual(
            classify_clipboard('Traceback (most recent call last):\n  File "app.py", line 12\nKeyError: "x"'),
            "error",
        )
        self.assertEqual(classify_clipboard("def greet(name):\n    return f'hi {name}'"), "code")
        self.assertEqual(classify_clipboard("Hi Ali,\nCan we reschedule our meeting tomorrow?\nThanks"), "message")
        self.assertEqual(classify_clipboard("Machine learning models learn patterns from historical data."), "text")

    def test_prompt_auto_and_translate(self):
        kind, act, prompt = build_clipboard_prompt("ModuleNotFoundError: No module named 'foo'", action="auto")
        self.assertEqual(kind, "error")
        self.assertEqual(act, "fix")
        self.assertIn("root cause", prompt.lower())

        _, act2, prompt2 = build_clipboard_prompt("میرا نام علی ہے", action="translate")
        self.assertEqual(act2, "translate")
        self.assertIn("English", prompt2)


class TestScreenClipboardAI(unittest.TestCase):
    def test_analyze_and_fix_screen(self):
        copied = {"val": ""}
        ai = ScreenClipboardAI(
            ask_text_fn=lambda p: "Install missing package with pip install foo.",
            ask_vision_fn=lambda p: "SyntaxError on line 4: missing colon.",
            get_clipboard_fn=lambda: "ModuleNotFoundError: No module named 'foo'",
            set_clipboard_fn=lambda t: copied.__setitem__("val", t),
        )
        res = ai.analyze_clipboard(action="auto", copy_result=True)
        self.assertTrue(res["ok"])
        self.assertEqual(res["kind"], "error")
        self.assertEqual(res["action"], "fix")
        self.assertEqual(copied["val"], "Install missing package with pip install foo.")

        s_res = ai.fix_screen_error()
        self.assertTrue(s_res["ok"])
        self.assertIn("SyntaxError", s_res["result"])

        empty_ai = ScreenClipboardAI(lambda p: "", lambda p: "", lambda: "")
        e_res = empty_ai.analyze_clipboard()
        self.assertFalse(e_res["ok"])
        self.assertEqual(e_res["kind"], "empty")


if __name__ == "__main__":
    unittest.main(verbosity=2)
