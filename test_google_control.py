"""Offline unit tests for core.google_control (no live OAuth or network required)."""
import json
import os
import tempfile
import unittest

from core.agent_tools import BUILTIN_TOOLS, select_relevant_tools, validate_tool_args
from core.google_control import GoogleWorkspaceController, READ_ONLY_ACTIONS, WRITE_ACTIONS


class _FakeResp:
    def __init__(self, status_code=200, payload=None, raw=None):
        self.status_code = status_code
        self._payload = payload or {}
        self.content = raw if raw is not None else json.dumps(self._payload).encode("utf-8")

    def json(self):
        return self._payload


class _FakeHttp:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        return self.responses.pop(0) if self.responses else _FakeResp(200, {})

    def post(self, url, **kwargs):
        self.calls.append(("POST", url, kwargs))
        return self.responses.pop(0) if self.responses else _FakeResp(200, {})


class TestGoogleControl(unittest.TestCase):
    def test_status_fails_closed_without_token(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctrl = GoogleWorkspaceController(base_dir=tmp)
            st = ctrl.status()
            self.assertFalse(st["ok"])
            self.assertFalse(st["ready"])
            res = ctrl.drive_list()
            self.assertFalse(res["ok"])
            self.assertIn("not authenticated", res["error"].lower())

    def test_drive_sheets_docs_calendar_gmail_mocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            tok_path = os.path.join(tmp, "google_token.json")
            with open(tok_path, "w", encoding="utf-8") as f:
                json.dump({"access_token": "tok_test", "expiry_ts": 9999999999}, f)

            fake_http = _FakeHttp([
                _FakeResp(200, {"files": [{"id": "f1", "name": "Notes"}]}),
                _FakeResp(200, {"values": [["A", "B"], ["1", "2"]]}),
                _FakeResp(200, {"title": "Spec", "body": {"content": [{"paragraph": {"elements": [{"textRun": {"content": "Hello Doc"}}]}}]} }),
                _FakeResp(200, {"items": [{"id": "ev1", "summary": "Standup"}]}),
                _FakeResp(200, {"messages": [{"id": "m1"}]}),
                _FakeResp(200, {"id": "m2"}),
            ])
            ctrl = GoogleWorkspaceController(base_dir=tmp, token_file=tok_path, http_client=fake_http)

            self.assertEqual(ctrl.execute("drive_list")["files"][0]["name"], "Notes")
            self.assertEqual(ctrl.execute("sheets_read", {"id": "s1"})["values"][1], ["1", "2"])
            self.assertEqual(ctrl.execute("docs_read", {"id": "d1"})["text"], "Hello Doc")
            self.assertEqual(ctrl.execute("calendar_list")["events"][0]["summary"], "Standup")
            self.assertEqual(ctrl.execute("gmail_list")["messages"][0]["id"], "m1")
            self.assertTrue(ctrl.execute("gmail_send", {"to": "a@b.com", "subject": "Hi", "text": "Test"})["ok"])

    def test_action_classification_and_tool_schema(self):
        self.assertIn("drive_list", READ_ONLY_ACTIONS)
        self.assertIn("gmail_send", WRITE_ACTIONS)
        self.assertIn("drive_delete", WRITE_ACTIONS)

        clean, err = validate_tool_args("google_workspace", {"action": "drive_search", "query": "report"}, BUILTIN_TOOLS)
        self.assertIsNone(err)
        self.assertEqual(clean["action"], "drive_search")

        selected = select_relevant_tools("list my google drive files", BUILTIN_TOOLS)
        names = {t["function"]["name"] for t in selected}
        self.assertIn("google_workspace", names)


if __name__ == "__main__":
    unittest.main()
