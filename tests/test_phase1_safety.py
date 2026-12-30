"""Offline unit & integration tests for Phase 1: ApprovalGate, PermissionPolicy, UndoManager, Privacy & Tool Gates."""
import json
import os
import tempfile
import threading
import time
import unittest

from core.agent_tools import _exec_tool
from core.approval_gate import ApprovalGate
from core.device_control import organize_folder
from core.laptop_ops import create_file_smart, find_on_laptop
from core.memory_rag import LocalRAG
from core.permissions import PermissionPolicy
from core.privacy import PrivacyController, is_sensitive_path, redact_messages, redact_secrets
from core.screen_clipboard_ai import ScreenClipboardAI
from core.undo_manager import UndoManager


class TestApprovalGate(unittest.TestCase):
    def test_fifo_sync_and_async_resolution_and_auto_approve_restrictions(self):
        auto = {"on": True}
        gate = ApprovalGate(is_auto_approve_fn=lambda: auto["on"])

        # Low-risk app_control can auto-approve when enabled
        r_low = gate.enqueue("close notepad", action=lambda: "closed", category="app_control", wait=True)
        self.assertEqual(r_low["status"], "approved")
        self.assertTrue(r_low["auto"])
        self.assertEqual(r_low["result"], "closed")

        # Critical categories MUST NEVER bypass via general auto_approve
        for crit_cat in ("irreversible_wipe", "credential_vault", "outbound_send", "code_push", "system_power"):
            self.assertFalse(gate.can_auto_approve(crit_cat, "some action"))

        # FIFO ordering + synchronous wait=True resolution from another thread
        results = {}

        def _worker():
            results["first"] = gate.enqueue("wipe tasks", action=lambda: "cleared", category="irreversible_wipe", timeout_s=3.0, wait=True)

        t = threading.Thread(target=_worker)
        t.start()
        time.sleep(0.08)
        gate.enqueue("send email", action=lambda: "sent", category="outbound_send", wait=False)
        self.assertEqual(gate.pending_count(), 2)
        self.assertEqual(gate.peek()["label"], "wipe tasks")

        gate.resolve(True)
        t.join(timeout=2.0)
        self.assertEqual(results["first"]["status"], "approved")
        self.assertEqual(results["first"]["result"], "cleared")
        self.assertEqual(gate.peek()["label"], "send email")

        gate.resolve(False)
        self.assertEqual(gate.pending_count(), 0)

    def test_timeout_and_scoped_session_auth(self):
        gate = ApprovalGate(is_auto_approve_fn=lambda: False)
        res = gate.enqueue("slow check", category="general", timeout_s=0.15, wait=True)
        self.assertEqual(res["status"], "timed_out")
        self.assertEqual(gate.pending_count(), 0)

        # Irreversible wipe and code_push cannot be granted blanket session scope
        self.assertFalse(gate.authorize_session_scope("irreversible_wipe"))
        self.assertFalse(gate.authorize_session_scope("code_push"))
        self.assertTrue(gate.authorize_session_scope("outbound_send", ttl_seconds=60))
        self.assertTrue(gate.can_auto_approve("outbound_send", "send email"))
        gate.revoke_session_scopes()
        self.assertFalse(gate.can_auto_approve("outbound_send", "send email"))


class TestPermissionPolicy(unittest.TestCase):
    def test_canonical_path_scoping_and_url_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = os.path.join(tmp, "workspace")
            docs = os.path.join(tmp, "docs")
            outside = os.path.join(tmp, "outside")
            os.makedirs(ws)
            os.makedirs(docs)
            os.makedirs(outside)

            st = {"permission_mode": "workspace_write", "url_allowlist": ["example.com"], "tool_flags": {"system_control": False}}
            pol = PermissionPolicy(
                ws,
                extra_read_roots=[docs],
                get_settings_fn=lambda: st,
                save_settings_fn=lambda s: st.update(s),
                is_sensitive_path_fn=is_sensitive_path,
            )

            self.assertFalse(pol.is_tool_enabled("system_control"))
            self.assertTrue(pol.is_tool_enabled("manage_tasks"))

            # Workspace write allowed
            w_ok = pol.check_path(os.path.join(ws, "app.py"), access="write")
            self.assertTrue(w_ok["allowed"])
            self.assertFalse(w_ok["requires_confirm"])

            # Path traversal outside workspace blocked
            trav = pol.check_path(os.path.join(ws, "..", "outside", "evil.txt"), access="write")
            self.assertFalse(trav["allowed"])

            # Sensitive config path blocked even inside workspace
            sens = pol.check_path(os.path.join(ws, ".env"), access="read")
            self.assertFalse(sens["allowed"])

            # Docs read allowed, write requires confirm
            d_read = pol.check_path(os.path.join(docs, "notes.txt"), access="read")
            self.assertTrue(d_read["allowed"])
            d_write = pol.check_path(os.path.join(docs, "notes.txt"), access="write")
            self.assertTrue(d_write["allowed"])
            self.assertTrue(d_write["requires_confirm"])

            # URL checks
            self.assertTrue(pol.check_url("https://sub.example.com/page")["allowed"])
            self.assertFalse(pol.check_url("https://evil.org")["allowed"])
            self.assertFalse(pol.check_url("http://127.0.0.1:8080")["allowed"])
            self.assertFalse(pol.check_url("file:///c:/windows/win.ini")["allowed"])


class TestUndoManagerAndOps(unittest.TestCase):
    def test_file_overwrite_organize_and_state_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            undo = UndoManager(tmp)
            pol = PermissionPolicy(tmp, is_sensitive_path_fn=is_sensitive_path)
            fpath = os.path.join(tmp, "hello.py")

            # Create new file -> rollback removes it
            ok, msg = create_file_smart("hello.py", "v1\n", location_hint=tmp, project_dir=tmp, permission_policy=pol, undo_mgr=undo)
            self.assertTrue(ok)
            self.assertTrue(os.path.isfile(fpath))
            rb1 = undo.undo_last()
            self.assertTrue(rb1["ok"])
            self.assertFalse(os.path.isfile(fpath))

            # Existing file overwrite denied without confirmation, allowed with approval, and rollback restores v1
            with open(fpath, "w", encoding="utf-8") as f:
                f.write("original-content")
            ok_deny, _ = create_file_smart("hello.py", "new-content", location_hint=tmp, project_dir=tmp, permission_policy=pol, undo_mgr=undo)
            self.assertFalse(ok_deny)
            self.assertEqual(open(fpath, encoding="utf-8").read(), "original-content")

            ok_yes, _ = create_file_smart(
                "hello.py",
                "new-content",
                location_hint=tmp,
                project_dir=tmp,
                permission_policy=pol,
                undo_mgr=undo,
                confirm_fn=lambda lbl, cat: {"status": "approved"},
            )
            self.assertTrue(ok_yes)
            self.assertEqual(open(fpath, encoding="utf-8").read(), "new-content")
            rb2 = undo.undo_last()
            self.assertTrue(rb2["ok"])
            self.assertEqual(open(fpath, encoding="utf-8").read(), "original-content")

            # Batch organize_folder rollback
            org_dir = os.path.join(tmp, "messy")
            os.makedirs(org_dir)
            a_png = os.path.join(org_dir, "pic.png")
            b_txt = os.path.join(org_dir, "doc.txt")
            open(a_png, "wb").write(b"PNG")
            open(b_txt, "w", encoding="utf-8").write("DOC")
            moved, _ = organize_folder(org_dir, undo_mgr=undo)
            self.assertEqual(moved, 2)
            self.assertFalse(os.path.isfile(a_png))
            rb3 = undo.undo_last()
            self.assertTrue(rb3["ok"])
            self.assertTrue(os.path.isfile(a_png))
            self.assertTrue(os.path.isfile(b_txt))
            self.assertFalse(os.path.exists(os.path.join(org_dir, "Images")))

            # State snapshot rollback
            state_file = os.path.join(tmp, "tasks.json")
            open(state_file, "w", encoding="utf-8").write('[{"text": "keep me"}]')
            undo.record_state_snapshot([state_file], label="Wipe tasks")
            open(state_file, "w", encoding="utf-8").write("[]")
            rb4 = undo.undo_last()
            self.assertTrue(rb4["ok"])
            self.assertIn("keep me", open(state_file, encoding="utf-8").read())


class TestPrivacyAndRagExclusions(unittest.TestCase):
    def test_secret_redaction_and_local_only_and_rag_exclusion(self):
        raw = (
            "GROQ_API_KEY=gsk_1234567890abcdefghij123456\n"
            "Authorization: Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U\n"
            "Bot: 123456789:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw\n"
        )
        scrubbed, cnt = redact_secrets(raw)
        self.assertGreaterEqual(cnt, 3)
        self.assertNotIn("gsk_1234567890", scrubbed)
        self.assertNotIn("AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw", scrubbed)

        msgs, m_cnt = redact_messages([{"role": "user", "content": "key is sk-abcdefghijklmnopqrstuvwx1234"}])
        self.assertGreaterEqual(m_cnt, 1)
        self.assertNotIn("sk-abcdefghijklmnopqrstuvwx1234", msgs[0]["content"])

        st = {"local_only": True}
        priv = PrivacyController(get_settings_fn=lambda: st, save_settings_fn=lambda s: st.update(s))
        self.assertFalse(priv.can_use_cloud("llm"))
        self.assertTrue(priv.is_sensitive_screen(".env - Visual Studio Code"))

        # ScreenClipboardAI scrubs clipboard before calling ask_text_fn
        seen_prompts = []
        clip_ai = ScreenClipboardAI(
            ask_text_fn=lambda p: (seen_prompts.append(p), "ok")[1],
            ask_vision_fn=lambda p: "ok",
            get_clipboard_fn=lambda: "API_KEY=sk-testsecretkey1234567890abcd",
        )
        clip_ai.analyze_clipboard(action="explain")
        self.assertNotIn("sk-testsecretkey1234567890abcd", seen_prompts[0])

        # LocalRAG skips .env, settings.json, contacts.json, memory.json
        with tempfile.TemporaryDirectory() as tmp:
            open(os.path.join(tmp, ".env"), "w").write("GROQ_API_KEY=secret123")
            open(os.path.join(tmp, "settings.json"), "w").write('{"phone_token": "tok123"}')
            open(os.path.join(tmp, "contacts.json"), "w").write('{"ali": {"phone": "03001234567"}}')
            open(os.path.join(tmp, "study_notes.md"), "w").write("Binary search runs in logarithmic time.")

            rag = LocalRAG(os.path.join(tmp, "rag.db"), [tmp])
            stats = rag.sync()
            self.assertEqual(stats["files"], 1)
            hits = rag.search("logarithmic")
            self.assertEqual(len(hits), 1)
            self.assertEqual(hits[0]["name"], "study_notes.md")
            self.assertEqual(rag.search("tok123"), [])
            scoped_pol = PermissionPolicy(tmp, is_sensitive_path_fn=is_sensitive_path)
            self.assertEqual(find_on_laptop("settings", project_dir=tmp, permission_policy=scoped_pol), [])
            self.assertEqual(find_on_laptop("study_notes", project_dir=tmp, permission_policy=scoped_pol)[0]["name"], "study_notes.md")


class TestToolAgentGates(unittest.TestCase):
    def test_tool_gates_sync_approval_and_undo_tool(self):
        with tempfile.TemporaryDirectory() as tmp:
            tasks = [{"text": "item1", "done": False}]
            tasks_file = os.path.join(tmp, "tasks.json")
            open(tasks_file, "w", encoding="utf-8").write(json.dumps(tasks))
            undo = UndoManager(tmp)
            gate = ApprovalGate()
            pol = PermissionPolicy(tmp, get_settings_fn=lambda: {"tool_flags": {"system_control": False}}, is_sensitive_path_fn=is_sensitive_path)

            def _clear_tasks():
                tasks.clear()
                open(tasks_file, "w", encoding="utf-8").write("[]")

            ctx = {
                "tasks": tasks,
                "tasks_file": tasks_file,
                "clear_tasks": _clear_tasks,
                "undo_mgr": undo,
                "permission_policy": pol,
                "ask_confirm_sync": lambda lbl, cat, act=None: gate.enqueue(lbl, action=act, category=cat, timeout_s=2.0, wait=True),
                "open_url": lambda u: None,
                "log": lambda m: None,
            }

            # Disabled tool blocked
            dis = json.loads(_exec_tool("system_control", {"action": "time"}, ctx))
            self.assertEqual(dis["error"], "tool_disabled")

            # Blocked URL scheme
            bad_u = json.loads(_exec_tool("app_control", {"action": "open_url", "target": "file:///c:/x"}, ctx))
            self.assertEqual(bad_u["error"], "url_blocked")

            # Clear tasks synchronously awaits FIFO approval
            out_box = {}
            t = threading.Thread(target=lambda: out_box.__setitem__("res", _exec_tool("manage_tasks", {"action": "clear"}, ctx)))
            t.start()
            time.sleep(0.08)
            gate.resolve(True)
            t.join(timeout=2.0)
            parsed = json.loads(out_box["res"])
            self.assertEqual(parsed["status"], "approved")
            self.assertEqual(tasks, [])

            # Undo via tool restores tasks.json
            undo_res = json.loads(_exec_tool("undo_last_action", {"action": "undo"}, ctx))
            self.assertTrue(undo_res["ok"])
            self.assertIn("item1", open(tasks_file, encoding="utf-8").read())


if __name__ == "__main__":
    unittest.main(verbosity=2)
