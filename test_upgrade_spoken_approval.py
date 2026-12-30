"""Offline unit tests for batch spoken approval gating, multilingual verdicts, and fail-closed safety."""
import tempfile
import unittest

from core.agent_tools import run_batch_gated_tools
from core.approval_gate import ApprovalGate
from core.audit_log import AuditLogger
from core.safety_policy import SafetyPolicy
from core.voice_turn import VoiceApprovalCoordinator, parse_approval_verdict, summarize_batch_actions


class _StubSessionMgr:
    def __init__(self, unlocked=True):
        self.unlocked = unlocked

    def authorize(self, token, action="", touch=True):
        return self.unlocked


class _StubVoiceAuth:
    def __init__(self, ok=True):
        self.ok = ok

    def has_profile(self):
        return True

    def verify(self, samples, sample_rate=16000):
        return {"ok": self.ok, "score": 0.9 if self.ok else 0.1}


class TestSpokenApproval(unittest.TestCase):
    def test_multilingual_verdict_parser(self):
        for yes_phrase in (
            "confirm", "approved", "yes", "go ahead", "do it",
            "haan", "haan kar do", "ji kar do", "theek hai kar do",
            "ہاں", "ہاں کر دو", "हाँ", "हाँ कर दो",
        ):
            self.assertEqual(parse_approval_verdict(yes_phrase), "APPROVE", f"Expected APPROVE for {yes_phrase!r}")

        for no_phrase in (
            "cancel", "no", "stop", "nahi", "mat karo", "rehne do", "ruko", "نہیں", "नहीं",
            "maybe later", "what did you say", "", "   ",
        ):
            self.assertEqual(parse_approval_verdict(no_phrase), "DENY", f"Expected DENY for {no_phrase!r}")

    def test_batch_approval_approved_denied_timeout_and_audit(self):
        with tempfile.TemporaryDirectory() as tmp:
            audit = AuditLogger(tmp)
            gate = ApprovalGate()
            coord = VoiceApprovalCoordinator(gate, audit_logger=audit, session_manager=_StubSessionMgr(True))
            spoken = []

            # Approved in Roman Urdu
            res_ok = coord.request_batch_approval(
                ["move 3 files", "send email"],
                speak_fn=spoken.append,
                listen_verdict_fn=lambda _t: "haan kar do",
                self_approved=True,  # Must be completely ignored!
            )
            self.assertTrue(res_ok["approved"])
            self.assertEqual(res_ok["verdict"], "approved_by_voice")
            self.assertEqual(len(spoken), 1)

            # Denied in Urdu
            res_no = coord.request_batch_approval(
                ["delete file"],
                speak_fn=spoken.append,
                listen_verdict_fn=lambda _t: "نہیں",
            )
            self.assertFalse(res_no["approved"])
            self.assertEqual(res_no["verdict"], "denied_by_voice")

            # Timeout / silence -> fail-closed expired
            res_exp = coord.request_batch_approval(
                ["send whatsapp"],
                speak_fn=spoken.append,
                listen_verdict_fn=lambda _t: "",
            )
            self.assertFalse(res_exp["approved"])
            self.assertEqual(res_exp["verdict"], "expired")

            events = [e["event_type"] for e in audit.query_logs(limit=10)]
            self.assertIn("approved_by_voice", events)
            self.assertIn("denied_by_voice", events)
            self.assertIn("expired", events)

    def test_locked_session_and_failed_voice_auth_fail_closed(self):
        gate = ApprovalGate()
        coord_locked = VoiceApprovalCoordinator(gate, session_manager=_StubSessionMgr(False))
        res_locked = coord_locked.request_batch_approval(
            ["delete file"],
            speak_fn=lambda _m: None,
            listen_verdict_fn=lambda _t: "yes",
        )
        self.assertFalse(res_locked["approved"])
        self.assertEqual(res_locked["verdict"], "blocked_locked")

        coord_va = VoiceApprovalCoordinator(gate, session_manager=_StubSessionMgr(True), voice_auth=_StubVoiceAuth(False))
        res_va = coord_va.request_batch_approval(
            ["send email"],
            speak_fn=lambda _m: None,
            listen_verdict_fn=lambda _t: ("yes", b"fake"),
            require_voice_auth=True,
        )
        self.assertFalse(res_va["approved"])
        self.assertEqual(res_va["verdict"], "blocked_voice_auth")

    def test_batch_gated_tools_runs_safe_immediately_and_gates_external(self):
        gate = ApprovalGate()
        coord = VoiceApprovalCoordinator(gate, session_manager=_StubSessionMgr(True))
        executed = []

        def _exec(name, args):
            executed.append(name)
            return f"ran:{name}"

        calls = [
            {"name": "get_time", "args": {}},
            {"name": "send_email", "args": {"action": "send"}},
            {"name": "mcp__gmail_send", "args": {}, "is_mcp": True},
        ]
        # Denied batch: safe action still executes, external/mcp actions do NOT
        out = run_batch_gated_tools(
            calls,
            _exec,
            safety_policy=SafetyPolicy(),
            approval_coordinator=coord,
            speak_fn=lambda _m: None,
            listen_verdict_fn=lambda _t: "cancel",
        )
        self.assertFalse(out["ok"])
        self.assertEqual(executed, ["get_time"])

        # Summary helper sanity
        summary = summarize_batch_actions(["move 3 files", "send email"], owner_name="Ali", lang="Roman Urdu")
        self.assertIn("Ali", summary)
        self.assertIn("confirm ya cancel", summary)


if __name__ == "__main__":
    unittest.main()
