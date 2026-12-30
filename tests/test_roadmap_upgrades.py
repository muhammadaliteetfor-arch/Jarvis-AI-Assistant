"""Offline unit tests for JARVIS 360° Roadmap upgrades.

Tests:
- core.safety_policy: SafetyTier classification, MCP write auto-tagging, unknown fail-closed,
  dynamic thinking_level routing, and BoundedLoopGuard circuit breaker.
- core.context_compactor: token estimation, SessionCompactor keeping last N turns verbatim,
  extracting goals/decisions/file_refs, and load_owner_profile().
- core.orchestrator: SubAgentOrchestrator isolated delegation (Researcher, Coder, Reviewer),
  role safety tiers, error isolation, and history.

Run:  python test_roadmap_upgrades.py
"""
from __future__ import annotations

import json
import os
import unittest
from unittest.mock import MagicMock, patch

from core.agent_tools import _exec_tool
from core.context_compactor import SessionCompactor, estimate_tokens, load_owner_profile
from core.model_router import ModelRouter
from core.orchestrator import SubAgentOrchestrator, load_cron_yaml
from core.remote_bridge import TelegramBridge
from core.safety_policy import (
    BoundedLoopGuard,
    SafetyPolicy,
    SafetyTier,
    route_thinking_level,
)


class TestSafetyPolicyAndRouting(unittest.TestCase):
    def setUp(self) -> None:
        self.policy = SafetyPolicy()

    def test_builtin_tool_tiers(self):
        self.assertEqual(self.policy.classify("read_file").tier, SafetyTier.READ_ONLY)
        self.assertFalse(self.policy.classify("read_file").requires_approval)

        self.assertEqual(self.policy.classify("write_file").tier, SafetyTier.WORKSPACE_WRITE)
        self.assertFalse(self.policy.classify("write_file").requires_approval)

        send_dec = self.policy.classify("send_email")
        self.assertEqual(send_dec.tier, SafetyTier.EXTERNAL_OR_DESTRUCTIVE)
        self.assertTrue(send_dec.requires_approval)

        self.assertEqual(
            self.policy.classify("system_control", {"action": "time"}).tier,
            SafetyTier.READ_ONLY,
        )
        self.assertEqual(
            self.policy.classify("system_control", {"action": "shutdown"}).tier,
            SafetyTier.EXTERNAL_OR_DESTRUCTIVE,
        )

    def test_mcp_auto_tagging_and_unknown_fail_closed(self):
        mcp_read = self.policy.classify("mcp_github_list_issues", is_mcp=True)
        self.assertEqual(mcp_read.tier, SafetyTier.READ_ONLY)
        self.assertFalse(mcp_read.requires_approval)

        mcp_write = self.policy.classify("mcp_github_create_issue", is_mcp=True)
        self.assertEqual(mcp_write.tier, SafetyTier.EXTERNAL_OR_DESTRUCTIVE)
        self.assertTrue(mcp_write.requires_approval)

        unknown = self.policy.classify("totally_unknown_tool")
        self.assertEqual(unknown.tier, SafetyTier.EXTERNAL_OR_DESTRUCTIVE)
        self.assertTrue(unknown.requires_approval)

    def test_dynamic_thinking_level_routing(self):
        self.assertEqual(route_thinking_level("hi there"), "low")
        self.assertEqual(route_thinking_level("check my calendar", has_tools=True), "medium")
        self.assertEqual(route_thinking_level("debug this traceback and refactor architecture"), "high")
        self.assertEqual(route_thinking_level("hi", requested="high"), "high")

    def test_bounded_loop_guard_circuit_breaker(self):
        g = BoundedLoopGuard(max_iterations=3, max_tokens=100, input_cost_per_1k=0.01, output_cost_per_1k=0.02)
        self.assertTrue(g.can_continue())
        g.record_step(prompt_tokens=20, completion_tokens=10, tool_call_count=1)
        g.record_step(prompt_tokens=20, completion_tokens=10, tool_call_count=2)
        self.assertTrue(g.can_continue())
        g.record_step(prompt_tokens=20, completion_tokens=10, tool_call_count=1)
        self.assertFalse(g.can_continue())
        summary = g.summary()
        self.assertEqual(summary["iterations"], 3)
        self.assertEqual(summary["total_tokens"], 90)
        self.assertEqual(summary["tool_calls"], 4)
        self.assertIn("max_iterations_reached", summary["stopped_reason"])


class TestContextCompactor(unittest.TestCase):
    def test_no_compaction_under_budget(self):
        comp = SessionCompactor(max_tokens=5000, keep_recent_turns=4)
        msgs = [{"role": "user", "content": "Hello"}, {"role": "assistant", "content": "Hi!"}]
        out, state, did_compact = comp.compact(msgs)
        self.assertFalse(did_compact)
        self.assertIsNone(state)
        self.assertEqual(len(out), 2)

    def test_compacts_older_turns_and_preserves_recent_verbatim(self):
        comp = SessionCompactor(max_tokens=260, keep_recent_turns=2)
        msgs = [
            {"role": "system", "content": "Base system prompt."},
            {"role": "user", "content": "Stabilize security/biometric_auth.py " + ("x" * 200)},
            {"role": "assistant", "content": "We decided to keep w600k_r50 in security/biometric_auth.py " + ("y" * 200)},
            {"role": "user", "content": "Also check core/presence_guard.py " + ("z" * 200)},
            {"role": "assistant", "content": "Fixed duplicate sessions in core/presence_guard.py " + ("w" * 200)},
            {"role": "user", "content": "Latest question"},
            {"role": "assistant", "content": "Latest answer"},
        ]
        out, state, did_compact = comp.compact(msgs)
        self.assertTrue(did_compact)
        self.assertIsNotNone(state)
        assert state is not None
        self.assertEqual(state.compacted_turns, 4)
        self.assertIn("security/biometric_auth.py", state.file_refs)
        self.assertIn("core/presence_guard.py", state.file_refs)
        self.assertTrue(state.decisions)
        # Recent 2 messages kept verbatim at the end
        self.assertEqual(out[-2]["content"], "Latest question")
        self.assertEqual(out[-1]["content"], "Latest answer")
        self.assertGreater(estimate_tokens(out[1]["content"]), 0)

    def test_load_owner_profile(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        prof = load_owner_profile(root)
        self.assertIn("JARVIS", prof)


class TestSubAgentOrchestrator(unittest.TestCase):
    def test_delegation_roles_and_error_isolation(self):
        seen: list[tuple[str, str, str]] = []

        def _runner(spec, task, ctx):
            seen.append((spec.name, ctx["allowed_tier"], ctx["thinking_level"]))
            if "explode" in task:
                raise RuntimeError("boom")
            return f"Completed {task} as {spec.name}"

        orch = SubAgentOrchestrator(runner_fn=_runner)
        r1 = orch.delegate("researcher", "find docs")
        self.assertTrue(r1.ok)
        self.assertEqual(r1.allowed_tier, SafetyTier.READ_ONLY)
        self.assertEqual(r1.thinking_level, "low")

        r2 = orch.delegate("coder", "edit module")
        self.assertTrue(r2.ok)
        self.assertEqual(r2.allowed_tier, SafetyTier.WORKSPACE_WRITE)

        r3 = orch.delegate("reviewer", "explode check")
        self.assertFalse(r3.ok)
        self.assertIn("boom", r3.error)

        r4 = orch.delegate("invalid_role", "do something")
        self.assertFalse(r4.ok)
        self.assertEqual(len(orch.history()), 4)
        self.assertEqual(len(seen), 3)

    def test_load_cron_yaml(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        items = load_cron_yaml(os.path.join(root, "workspace", "CRON.yaml"))
        self.assertGreaterEqual(len(items), 3)
        self.assertEqual(items[0]["id"], "morning_briefing")
        self.assertFalse(items[0]["enabled"])


class TestWiredIntegrations(unittest.TestCase):
    def test_model_router_includes_thinking_level(self):
        router = ModelRouter()
        d_low = router.select_route(task_kind="chat", text="hi", has_api_key=True)
        self.assertEqual(d_low["thinking_level"], "low")
        d_high = router.select_route(task_kind="code", text="debug traceback and refactor", has_tools=True, has_api_key=True)
        self.assertEqual(d_high["thinking_level"], "high")

    def test_agent_tools_delegate_subagent_and_mcp_safety_gate(self):
        orch = SubAgentOrchestrator(runner_fn=lambda spec, task, ctx: f"{spec.name}:{task}")
        raw = _exec_tool("delegate_subagent", {"role": "reviewer", "task": "audit"}, {"orchestrator": orch})
        parsed = json.loads(raw)
        self.assertTrue(parsed["ok"])
        self.assertEqual(parsed["summary"], "Reviewer:audit")

        fake_mcp = MagicMock()
        fake_mcp.call_tool.return_value = "created"
        # Denied when no approval callback grants MCP write
        denied_raw = _exec_tool(
            "mcp__github__create_issue",
            {"title": "bug"},
            {"mcp": fake_mcp, "safety_policy": SafetyPolicy()},
        )
        denied = json.loads(denied_raw)
        self.assertFalse(denied["ok"])
        self.assertEqual(denied["error"], "approval_denied")
        fake_mcp.call_tool.assert_not_called()

    def test_telegram_inline_approval_callback_auth(self):
        resolved: list[tuple[str, bool, str]] = []
        logs: list[str] = []
        bridge = TelegramBridge(
            get_token=lambda: "fake-token",
            get_chat_id=lambda: "12345",
            on_paired=lambda _cid: None,
            on_command=lambda *_a: None,
            log_fn=logs.append,
            on_approval=lambda rid, ok, cid: resolved.append((rid, ok, cid)),
        )
        with patch("core.remote_bridge.requests.post") as mock_post:
            mock_post.return_value.status_code = 200
            mock_post.return_value.json.return_value = {"ok": True}
            self.assertTrue(bridge.send_approval_prompt("req1", "Send email?"))

            # Unauthorized chat ID must be blocked
            bridge._handle_callback_query("fake-token", {
                "id": "cb1",
                "data": "approve:req1",
                "message": {"chat": {"id": "99999"}, "message_id": 1, "text": "Send email?"},
            })
            self.assertEqual(resolved, [])

            # Authorized chat ID resolves cleanly
            bridge._handle_callback_query("fake-token", {
                "id": "cb2",
                "data": "approve:req1",
                "message": {"chat": {"id": "12345"}, "message_id": 2, "text": "Send email?"},
            })
            self.assertEqual(resolved, [("req1", True, "12345")])


if __name__ == "__main__":
    unittest.main(verbosity=2)
