"""Regression tests for agent tool-loop guards, friendly HTTP errors, and Ollama probe caching."""
import json
import unittest
from unittest.mock import patch

from core.agent_tools import (
    _run_tool_calls_batch,
    _trim_history,
    format_groq_http_error,
    run_tool_agent,
)
from core.model_router import ModelRouter
from core.offline_ai import OfflineLLM


class _FakeResp:
    def __init__(self, status_code: int, payload: dict):
        self.status_code = status_code
        self._payload = payload
        self.content = json.dumps(payload).encode("utf-8")
        self.headers = {}

    def json(self):
        return self._payload


class _CountingOfflineLLM:
    def __init__(self):
        self.calls = 0

    def available_model(self):
        self.calls += 1
        return "llama3"

    def available_vision_model(self):
        self.calls += 1
        return None


class TestAgentLoopGuards(unittest.TestCase):
    def test_router_skips_local_probe_on_cloud_route(self):
        off = _CountingOfflineLLM()
        router = ModelRouter(offline_llm=off)
        dec = router.select_route(task_kind="chat", text="hi there", has_api_key=True)
        self.assertEqual(dec["route"], "cloud")
        self.assertEqual(off.calls, 0)
        self.assertIsNone(dec["local_model"])

        dec_local = router.select_route(task_kind="chat", text="hi there", has_api_key=False)
        self.assertEqual(dec_local["route"], "local")
        self.assertEqual(off.calls, 1)

    def test_offline_llm_caches_tags_and_records_last_error(self):
        off = OfflineLLM(base_url="http://127.0.0.1:19999", tags_cache_ttl=15.0)
        with patch("core.offline_ai.requests.get", side_effect=OSError("connection refused")) as mock_get:
            self.assertEqual(off.list_models(), [])
            self.assertEqual(off.list_models(), [])
            self.assertEqual(mock_get.call_count, 1)
            self.assertIn("unreachable", off.last_error.lower())
            # force_refresh bypasses the TTL cache
            self.assertEqual(off.list_models(force_refresh=True), [])
            self.assertEqual(mock_get.call_count, 2)

    def test_run_tool_calls_batch_survives_malformed_entries(self):
        logs = []
        msgs = []
        ctx = {"log": logs.append}
        tcalls = [
            "not-a-dict",
            {"id": "tc_1", "function": {}},
            {"function": {"name": "manage_tasks", "arguments": "{bad json"}},
        ]
        _run_tool_calls_batch(tcalls, [], msgs, ctx)
        self.assertEqual(len(msgs), 2)
        self.assertIn("malformed_tool_call", msgs[0]["content"])
        self.assertEqual(msgs[1]["tool_call_id"], "missing_id")
        self.assertIn("invalid_json_arguments", msgs[1]["content"])

    def test_format_groq_http_error_and_trim_history(self):
        self.assertIn("not found", format_groq_http_error(404, "bad-model").lower())
        self.assertIn("too large", format_groq_http_error(413, "big-model").lower())
        self.assertEqual(format_groq_http_error(500, "x"), "")

        hist = [{"role": "user", "content": f"msg {i} " + ("a" * 1200)} for i in range(6)]
        trimmed = _trim_history(hist, max_turns=4, max_chars=1000)
        self.assertEqual(len(trimmed), 4)
        self.assertTrue(trimmed[0]["content"].startswith("msg 2 "))
        self.assertTrue(trimmed[0]["content"].endswith("..."))
        self.assertEqual(len(trimmed[0]["content"]), 1003)

    def test_run_tool_agent_413_after_tool_step_returns_friendly_error_without_streaming_retry(self):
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
        step2 = _FakeResp(413, {"error": {"message": "Request too large"}})
        spoken = []
        logs = []
        ctx = {"log": logs.append, "tasks": []}
        with patch("core.agent_tools._post_with_retry", side_effect=[(step1, ""), (step2, "HTTP 413")]), \
             patch("core.agent_tools.stream_chat_sentences") as mock_stream:
            reply = run_tool_agent(
                "list my tasks",
                "system",
                [],
                "openai/gpt-oss-20b",
                "fake-key-for-test",
                ctx,
                offline_llm=None,
                on_sentence=spoken.append,
                max_tool_steps=3,
            )
        mock_stream.assert_not_called()
        self.assertIn("too large", reply.lower())
        self.assertEqual(spoken, [reply])

    def test_run_tool_agent_missing_choices_fails_cleanly(self):
        bad_ok = _FakeResp(200, {"unexpected": True})
        logs = []
        ctx = {"log": logs.append}
        with patch("core.agent_tools._post_with_retry", return_value=(bad_ok, "")):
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
        self.assertIsNone(reply)
        self.assertTrue(any("missing choices" in line.lower() for line in logs))


if __name__ == "__main__":
    unittest.main()
