"""Offline unit tests for core.browser_control (no live Chrome or Playwright required)."""
import unittest

from core.agent_tools import BUILTIN_TOOLS, select_relevant_tools, validate_tool_args
from core.browser_control import BrowserController, MUTATING_BROWSER_ACTIONS, READ_ONLY_BROWSER_ACTIONS


class _FakeEl:
    def __init__(self, selector):
        self.selector = selector
        self.clicked = False
        self.filled_with = None

    @property
    def first(self):
        return self

    def click(self, timeout=5000):
        self.clicked = True

    def fill(self, value, timeout=5000):
        self.filled_with = value

    def count(self):
        return 1

    def nth(self, _i):
        return self

    def inner_text(self, timeout=500):
        return "Sign in"

    def evaluate(self, _js):
        return "button"


class _FakeKeyboard:
    def __init__(self):
        self.keys = []

    def press(self, key):
        self.keys.append(key)


class _FakePage:
    def __init__(self):
        self.url = "https://example.com"
        self.keyboard = _FakeKeyboard()
        self._els = {}

    def title(self):
        return "Example Page"

    def goto(self, url, timeout=15000, wait_until="domcontentloaded"):
        self.url = url

    def inner_text(self, _sel):
        return "Welcome to Example Page"

    def locator(self, sel):
        if sel not in self._els:
            self._els[sel] = _FakeEl(sel)
        return self._els[sel]

    def go_back(self):
        self.url = "https://example.com/back"

    def reload(self):
        pass


class TestBrowserControl(unittest.TestCase):
    def test_url_validation_rejects_non_http(self):
        ctrl = BrowserController(page_override=_FakePage())
        res = ctrl.open_url("file:///C:/Windows/System32")
        self.assertFalse(res["ok"])
        self.assertIn("http", res["error"].lower())

    def test_read_click_fill_press_and_tabs_mocked(self):
        page = _FakePage()
        ctrl = BrowserController(page_override=page)

        self.assertTrue(ctrl.execute("status")["connected"])
        self.assertEqual(ctrl.execute("open_url", {"url": "https://google.com"})["url"], "https://google.com")
        self.assertIn("Welcome", ctrl.execute("read_text")["text"])
        self.assertTrue(ctrl.execute("click", {"selector": "button#go"})["ok"])
        self.assertTrue(page._els["button#go"].clicked)
        self.assertTrue(ctrl.execute("fill", {"selector": "input[name=q]", "value": "jarvis"})["ok"])
        self.assertEqual(page._els["input[name=q]"].filled_with, "jarvis")
        self.assertTrue(ctrl.execute("press", {"key": "Enter"})["ok"])
        self.assertEqual(page.keyboard.keys, ["Enter"])
        self.assertEqual(ctrl.execute("list_tabs")["tabs"][0]["title"], "Example Page")

    def test_action_tiers_and_tool_schema(self):
        self.assertIn("read_text", READ_ONLY_BROWSER_ACTIONS)
        self.assertIn("click", MUTATING_BROWSER_ACTIONS)
        self.assertIn("fill", MUTATING_BROWSER_ACTIONS)

        clean, err = validate_tool_args("browser_control", {"action": "read_text"}, BUILTIN_TOOLS)
        self.assertIsNone(err)
        self.assertEqual(clean["action"], "read_text")

        selected = select_relevant_tools("read text from chrome browser tab", BUILTIN_TOOLS)
        names = {t["function"]["name"] for t in selected}
        self.assertIn("browser_control", names)


if __name__ == "__main__":
    unittest.main()
