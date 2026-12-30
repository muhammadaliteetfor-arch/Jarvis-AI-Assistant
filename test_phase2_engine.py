"""Offline unit & integration tests for Phase 2: Tool Schema Validation, Backoff, Offline Tools, ModelRouter, AuditLogger, Memory Dedup."""
import json
import os
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch

from core.agent_tools import BUILTIN_TOOLS, run_tool_agent, validate_tool_args
from core.audit_log import AuditLogger
from core.memory_rag import ProjectMemoryNotes, SemanticMemory, is_noisy_habit
from core.model_router import DEFAULT_FAST_MODEL, DEFAULT_REASONING_MODEL, DEFAULT_VISION_MODEL, ModelRouter
from core.offline_ai import OfflineLLM
from core.privacy import PrivacyController
from core.undo_manager import UndoManager


class TestSchemaValidationAndRetry(unittest.TestCase):
    def test_validate_tool_args_field_errors(self):
        # Missing text when action='add'
        clean, err = validate_tool_args("manage_tasks", {"action": "add"}, BUILTIN_TOOLS)
        self.assertIsNone(clean)
        self.assertEqual(err["error"], "validation_error")
        self.assertEqual(err["field_errors"][0]["field"], "text")

        # Invalid enum & unknown parameter
        clean2, err2 = validate_tool_args("system_control", {"action": "wipe_disk", "extra": 1}, BUILTIN_TOOLS)
        self.assertIsNone(clean2)
        fields = {e["field"] for e in err2["field_errors"]}
        self.assertIn("action", fields)
        self.assertIn("extra", fields)

        # Valid args pass cleanly
        ok_args, ok_err = validate_tool_args("manage_tasks", {"action": "add", "text": "Review PR"}, BUILTIN_TOOLS)
        self.assertIsNone(ok_err)
        self.assertEqual(ok_args["text"], "Review PR")

    def test_retry_backoff_and_self_correction_loop(self):
        r429 = MagicMock()
        r429.status_code = 429
        r429.headers = {"Retry-After": "0.1"}

        r_bad_call = MagicMock()
        r_bad_call.status_code = 200
        r_bad_call.json.return_value = {
            "usage": {"total_tokens": 20},
            "choices": [{
                "message": {
                    "content": "",
                    "tool_calls": [{
                        "id": "tc1",
                        "function": {"name": "manage_tasks", "arguments": '{"action":"add"}'},
                    }],
                }
            }],
        }

        r_fixed_call = MagicMock()
        r_fixed_call.status_code = 200
        r_fixed_call.json.return_value = {
            "usage": {"total_tokens": 25},
            "choices": [{
                "message": {
                    "content": "",
                    "tool_calls": [{
                        "id": "tc2",
                        "function": {"name": "manage_tasks", "arguments": '{"action":"add","text":"Buy coffee"}'},
                    }],
                }
            }],
        }

        r_final = MagicMock()
        r_final.status_code = 200
        r_final.json.return_value = {
            "usage": {"total_tokens": 15},
            "choices": [{"message": {"content": "Added Buy coffee to your tasks.", "tool_calls": []}}],
        }

        added = []
        with tempfile.TemporaryDirectory() as tmp:
            audit = AuditLogger(tmp)
            router = ModelRouter(audit_logger=audit)
            ctx = {
                "tasks": [],
                "add_task": added.append,
                "audit_logger": audit,
                "model_router": router,
                "log": lambda _m: None,
            }
            with patch("core.agent_tools.requests.post", side_effect=[r429, r_bad_call, r_fixed_call, r_final]) as m_post:
                with patch("core.agent_tools.time.sleep"):
                    out = run_tool_agent("add task buy coffee", "sys", [], DEFAULT_REASONING_MODEL, "k", ctx)
            logs = audit.query_logs(limit=20, event_type="tool_call")

        self.assertEqual(out, "Added Buy coffee to your tasks.")
        self.assertEqual(added, ["Buy coffee"])
        self.assertEqual(m_post.call_count, 4)
        self.assertEqual(len(logs), 1)
        self.assertEqual(logs[0]["tool_name"], "manage_tasks")


class TestOfflineToolCalling(unittest.TestCase):
    def test_offline_llm_tools_native_and_json_fallback(self):
        tags_resp = MagicMock()
        tags_resp.status_code = 200
        tags_resp.json.return_value = {"models": [{"name": "llama3.1:8b"}, {"name": "llava:7b"}]}

        tool_resp = MagicMock()
        tool_resp.status_code = 200
        tool_resp.json.return_value = {
            "message": {
                "content": '{"tool_calls":[{"name":"system_control","arguments":{"action":"time"}}]}',
                "tool_calls": [],
            },
            "prompt_eval_count": 10,
            "eval_count": 8,
        }

        final_resp = MagicMock()
        final_resp.status_code = 200
        final_resp.json.return_value = {"message": {"content": "It is 09:30 AM.", "tool_calls": []}}

        with tempfile.TemporaryDirectory() as tmp:
            priv = PrivacyController(get_settings_fn=lambda: {"local_only": True})
            router = ModelRouter(privacy_ctrl=priv)
            llm = OfflineLLM()
            ctx = {
                "privacy_ctrl": priv,
                "model_router": router,
                "now_time": lambda: "09:30 AM",
                "log": lambda _m: None,
            }
            with patch("core.offline_ai.requests.get", return_value=tags_resp):
                with patch("core.offline_ai.requests.post", side_effect=[tool_resp, final_resp]):
                    self.assertEqual(llm.available_vision_model(), "llava:7b")
                    ans = run_tool_agent("what time is it?", "sys", [], DEFAULT_REASONING_MODEL, "groq_key", ctx, offline_llm=llm)

        self.assertEqual(ans, "It is 09:30 AM.")


class TestModelRouterAndAuditLog(unittest.TestCase):
    def test_tiered_routing_and_rotation_and_thread_hook(self):
        with tempfile.TemporaryDirectory() as tmp:
            audit = AuditLogger(tmp, max_bytes=51_000, backup_count=2)
            st = {"local_only": False, "model_tier_mode": "auto"}
            priv = PrivacyController(get_settings_fn=lambda: st)
            router = ModelRouter(get_settings_fn=lambda: st, save_settings_fn=lambda s: st.update(s), privacy_ctrl=priv, audit_logger=audit)

            with patch.dict(os.environ, {"GROQ_API_KEY": "gsk_test123"}):
                d_fast = router.select_route(task_kind="to_english", text="mera naam ali hai")
                self.assertEqual(d_fast["tier"], "fast")
                self.assertEqual(d_fast["model"], DEFAULT_FAST_MODEL)

                d_reason = router.select_route(task_kind="tool_agent", text="check tasks", has_tools=True)
                self.assertEqual(d_reason["tier"], "reasoning")
                self.assertEqual(d_reason["model"], DEFAULT_REASONING_MODEL)

                d_vis = router.select_route(task_kind="vision", text="describe screen", has_image=True)
                self.assertEqual(d_vis["tier"], "vision")
                self.assertEqual(d_vis["model"], DEFAULT_VISION_MODEL)

                st["local_only"] = True
                d_loc = router.select_route(task_kind="chat", text="hello")
                self.assertEqual(d_loc["route"], "local")

            # Log redaction and rotation
            for i in range(180):
                audit.log_event(
                    "llm_call",
                    route="cloud",
                    tier="fast",
                    tool_args={"api_key": "gsk_secret1234567890abcdef1234"},
                    tool_outcome=f"row {i} " + ("x" * 350),
                )
            self.assertTrue(os.path.isfile(audit.log_path + ".1"))
            rows = audit.query_logs(limit=5, route="cloud")
            self.assertEqual(len(rows), 5)
            self.assertNotIn("gsk_secret1234567890", json.dumps(rows[0]))

            # Exception hook capture
            with patch("threading.excepthook", lambda *_a: None):
                audit._hooks_installed = False
                audit.install_exception_hooks()
                t = threading.Thread(target=lambda: (_ for _ in ()).throw(RuntimeError("boom_thread")))
                t.start()
                t.join(timeout=2.0)
            err_rows = audit.query_logs(limit=10, event_type="thread_exception")
            self.assertTrue(any("boom_thread" in r.get("error", "") for r in err_rows))


class TestMemoryDedupAndProjectNotes(unittest.TestCase):
    def test_similarity_dedup_noisy_habits_inline_edit_and_project_notes(self):
        with tempfile.TemporaryDirectory() as tmp:
            mem_path = os.path.join(tmp, "memory.json")
            mem = {
                "facts": [
                    "Ali number: 03244841176",
                    "Phone number: 03244841176",
                    "03244841176",
                    "prefers communication in English",
                    "Prefers English communication",
                ],
                "habits": {
                    "open youtube": 5,
                    "þau táktum meining, erðu": 1,
                    "लिखना मैं तुझे एक बाद उतावो मेरा जितना लम्मा प्रोजेक्ट है ना": 1,
                },
                "corrections": [{"wrong": "A", "right": "B"}],
                "semantic": [],
            }
            with open(mem_path, "w", encoding="utf-8") as f:
                f.write(json.dumps(mem))

            def _save(d):
                with open(mem_path, "w", encoding="utf-8") as f:
                    json.dump(d, f, ensure_ascii=False, indent=2)

            undo = UndoManager(tmp)
            sm = SemanticMemory(mem, _save)
            stats = sm.cleanup_duplicates(undo_mgr=undo, memory_file_path=mem_path)
            self.assertLess(stats["facts_after"], stats["facts_before"])
            self.assertEqual(stats["habits_after"], 1)
            self.assertIn("open youtube", mem["habits"])
            self.assertTrue(is_noisy_habit("þau táktum meining, erðu"))

            # Inline edit
            ok, _ = sm.update_fact(0, "Ali primary mobile: +923244841176")
            self.assertTrue(ok)
            self.assertIn("Ali primary mobile", mem["facts"][0])

            # Undo restores pre-cleanup snapshot
            rb = undo.undo_last()
            self.assertTrue(rb["ok"])
            with open(mem_path, encoding="utf-8") as f:
                reloaded = json.loads(f.read())
            self.assertEqual(len(reloaded["facts"]), 5)

            # Per-project Markdown notes
            pn = ProjectMemoryNotes(tmp)
            pfile = pn.save("jarvis", "# Project Memory: jarvis\n\n## Tech Stack\n- Python 3.15 + Tkinter\n", undo_mgr=undo)
            self.assertTrue(os.path.isfile(pfile))
            self.assertIn("Python 3.15", pn.summary_for_prompt("jarvis"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
