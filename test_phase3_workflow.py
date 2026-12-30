"""Phase 3 verification tests: dev context, hybrid RAG, workspace commands, MCP HTTP/SSE, calendar sync, live planner & background job runner."""
import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from core.agent_tools import BUILTIN_TOOLS, _exec_tool_inner, validate_tool_args
from core.approval_gate import ApprovalGate
from core.calendar_provider import UnifiedCalendarManager
from core.dev_context import gather_dev_context, get_git_context, should_pre_retrieve
from core.job_runner import BackgroundJobRunner
from core.mcp_client import MCPManager
from core.memory_rag import LocalRAG, ProjectMemoryNotes
from core.permissions import PermissionPolicy
from core.planner import LivePlanner
from core.undo_manager import UndoManager
from core.whatsapp_web import WhatsAppWebDriver


class Phase3WorkflowTests(unittest.TestCase):
    def test_git_and_dev_context_with_hybrid_rag(self):
        with tempfile.TemporaryDirectory() as tmp:
            doc_dir = os.path.join(tmp, "notes")
            os.makedirs(doc_dir, exist_ok=True)
            with open(os.path.join(doc_dir, "architecture.md"), "w", encoding="utf-8") as f:
                f.write("# Jarvis Architecture\n hybrid_search uses reciprocal rank fusion over FTS5 BM25 and dense cosine embeddings.\n")

            rag = LocalRAG(os.path.join(tmp, "rag.db"), [doc_dir])
            st = rag.sync()
            self.assertEqual(st["files"], 1)

            hits = rag.hybrid_search("reciprocal rank fusion embeddings", k=3)
            self.assertTrue(hits)
            self.assertEqual(hits[0]["mode"], "hybrid_rrf")

            notes = ProjectMemoryNotes(tmp)
            proj_dir = os.path.abspath(".")
            self.assertTrue(should_pre_retrieve("how does the rag pipeline work in this repo?"))
            ctx = gather_dev_context(
                "how does hybrid rag work in Assistant-hud.py?",
                active_title="Assistant-hud.py - Project.python - Copy - Visual Studio Code",
                project_dir=proj_dir,
                rag=rag,
                project_notes=notes,
                include_uia=False,
            )
            self.assertIn("Assistant-hud.py", ctx["editor_file"])
            self.assertIn("Relevant indexed project snippets:", ctx["prompt_block"])

            # Verify get_git_context against a real temporary git repo
            repo_dir = os.path.join(tmp, "repo")
            os.makedirs(repo_dir, exist_ok=True)
            subprocess.run(["git", "init"], cwd=repo_dir, check=True, capture_output=True)
            with open(os.path.join(repo_dir, "README.md"), "w", encoding="utf-8") as rf:
                rf.write("init\n")
            git_info = get_git_context(repo_dir)
            self.assertTrue(bool(git_info.get("branch")))
            self.assertIn("README.md", git_info.get("status_short", ""))

    def test_workspace_command_allowlist_scope_and_push_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "sample_mod.py"), "w", encoding="utf-8") as f:
                f.write("VALUE = 42\n")

            perm = PermissionPolicy(tmp)
            gate = ApprovalGate(is_auto_approve_fn=lambda: False)
            ctx = {"project_dir": tmp, "permission_policy": perm}

            # 1. Disallow shell chaining / unapproved binaries
            bad = json.loads(_exec_tool_inner("workspace_command", {"cmd": "git status && whoami"}, ctx))
            self.assertFalse(bad["ok"])
            self.assertIn("rejected", bad["error"].lower())

            bad_bin = json.loads(_exec_tool_inner("workspace_command", {"cmd": "rm -rf ."}, ctx))
            self.assertFalse(bad_bin["ok"])

            # 2. Disallow path escape outside workspace
            esc = json.loads(_exec_tool_inner("workspace_command", {"cmd": "python -m py_compile sample_mod.py", "cwd": ".."}, ctx))
            self.assertFalse(esc["ok"])

            # 3. Allowlisted py_compile succeeds inside workspace
            ok_res = json.loads(_exec_tool_inner("workspace_command", {"cmd": "python -m py_compile sample_mod.py"}, ctx))
            self.assertTrue(ok_res["ok"])
            self.assertEqual(ok_res["returncode"], 0)

            # 4. Mutating git push goes through ApprovalGate with code_push category and returns denied if declined
            seen = []

            def _sync_confirm(label, category, action_fn=None):
                seen.append((label, category))
                threading.Timer(0.05, lambda: gate.resolve(False)).start()
                return gate.enqueue(label, action=action_fn, category=category, wait=True, timeout_s=2.0)

            ctx["ask_confirm_sync"] = _sync_confirm
            push_res = json.loads(_exec_tool_inner("workspace_command", {"cmd": "git push origin main"}, ctx))
            self.assertEqual(push_res["status"], "denied")
            self.assertEqual(seen[0][1], "code_push")

    def test_mcp_http_sse_server_and_health_reconnect(self):
        state = {"calls": 0}

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def do_POST(self):
                ln = int(self.headers.get("Content-Length") or 0)
                req = json.loads(self.rfile.read(ln).decode("utf-8"))
                method = req.get("method")
                rid = req.get("id")
                if method == "initialize":
                    body = {"jsonrpc": "2.0", "id": rid, "result": {"protocolVersion": "2024-11-05", "capabilities": {}}}
                    self._send_json(body)
                elif method == "notifications/initialized":
                    self.send_response(202)
                    self.end_headers()
                elif method == "tools/list":
                    body = {
                        "jsonrpc": "2.0",
                        "id": rid,
                        "result": {"tools": [{"name": "ping", "description": "Ping test", "inputSchema": {"type": "object", "properties": {"msg": {"type": "string"}}}}]},
                    }
                    self._send_sse(body)
                elif method == "tools/call":
                    state["calls"] += 1
                    msg = (req.get("params") or {}).get("arguments", {}).get("msg", "")
                    body = {"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": f"pong:{msg}"}]}}
                    self._send_json(body)

            def _send_json(self, obj):
                raw = json.dumps(obj).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Mcp-Session-Id", "sess-123")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _send_sse(self, obj):
                raw = ("event: message\ndata: " + json.dumps(obj) + "\n\n").encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        srv = HTTPServer(("127.0.0.1", 0), _Handler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                cfg_p = os.path.join(tmp, "mcp_servers.json")
                with open(cfg_p, "w", encoding="utf-8") as f:
                    json.dump({"mcpServers": {"mockhttp": {"transport": "sse", "url": f"http://127.0.0.1:{port}/mcp"}}}, f)

                mgr = MCPManager(cfg_p)
                loaded = mgr.load()
                self.assertIn("mockhttp", loaded)
                self.assertIn("mcp__mockhttp__ping", mgr.tool_map)

                out = mgr.call_tool("mcp__mockhttp__ping", {"msg": "hello"})
                self.assertEqual(out, "pong:hello")

                # Simulate dropped connection and verify health_check reconnects
                mgr.servers["mockhttp"].healthy = False
                hc = mgr.health_check(reconnect=True)
                self.assertTrue(hc["mockhttp"]["ok"])
                self.assertEqual(hc["mockhttp"]["tools"], 1)
                mgr.stop_all()
        finally:
            srv.shutdown()
            srv.server_close()

    def test_calendar_provider_sync_and_undo(self):
        with tempfile.TemporaryDirectory() as tmp:
            undo = UndoManager(tmp)
            cal = UnifiedCalendarManager(tmp, undo_mgr=undo)
            today = datetime.date.today().isoformat()
            tomorrow = (datetime.date.today() + datetime.timedelta(days=1)).isoformat()

            ok, res = cal.create_event("Design Review", today, "03:00 PM", duration_min=45)
            self.assertTrue(ok)
            self.assertIn("Design Review", str(res))
            evs_today = cal.list_events(0)
            self.assertEqual(len(evs_today), 1)
            ev_id = evs_today[0]["id"]

            with open(os.path.join(tmp, "schedule.json"), "r", encoding="utf-8") as f:
                sched = json.load(f)
            self.assertEqual(sched[today][0]["title"], "Design Review")

            ok2, _ = cal.reschedule_event(ev_id, tomorrow, "11:00 AM")
            self.assertTrue(ok2)
            self.assertEqual(len(cal.list_events(0)), 0)
            self.assertEqual(len(cal.list_events(1)), 1)

            # Undo restores previous calendar state
            u = undo.undo_last()
            self.assertTrue(u["ok"])
            self.assertEqual(len(cal.list_events(0)), 1)

            ok3, _ = cal.cancel_event(ev_id)
            self.assertTrue(ok3)
            self.assertEqual(len(cal.list_events(0)), 0)

    def test_live_planner_and_background_job_runner(self):
        changes = []
        planner = LivePlanner(on_change=lambda: changes.append(1))
        ids = planner.begin_plan("Deploy check", ["Lint code", "Run tests"])
        self.assertEqual(len(ids), 2)
        s1 = planner.start_step("Lint code", tool_name="workspace_command")
        self.assertEqual(s1, ids[0])
        planner.finish_step(s1, ok=True, note="0 warnings")
        snap = planner.snapshot_for_hud()
        by_title = {c["title"]: c["state"] for c in snap}
        self.assertEqual(by_title["Lint code"], "done")
        self.assertEqual(by_title["Run tests"], "pending")

        done_ev = threading.Event()
        runner = BackgroundJobRunner(max_workers=2, on_complete=lambda j: done_ev.set())
        try:
            def _work(cancel_ev, log_fn, set_progress):
                log_fn("step 1 started")
                set_progress(40)
                time.sleep(0.05)
                log_fn("step 2 complete")
                set_progress(100)
                return {"ok": True}

            jid = runner.submit("Unit build", _work)
            self.assertTrue(done_ev.wait(timeout=3.0))
            job = runner.get_job(jid)
            self.assertEqual(job["status"], "completed")
            self.assertGreaterEqual(len(job["logs"]), 2)

            # Cancel running job
            started = threading.Event()
            def _long(cancel_ev, log_fn, set_progress):
                started.set()
                while not cancel_ev.is_set():
                    time.sleep(0.02)
                return "stopped"

            jid2 = runner.submit("Long watcher", _long)
            started.wait(timeout=2.0)
            ok_c, _ = runner.cancel(jid2)
            self.assertTrue(ok_c)
        finally:
            runner.shutdown(wait=True)

    def test_whatsapp_driver_fallback_and_validation(self):
        drv = WhatsAppWebDriver()
        self.assertIsInstance(drv.has_playwright(), bool)
        with patch.object(drv, "has_playwright", return_value=False), \
             patch.object(drv, "_fallback_open_chat", return_value={"ok": True, "mode": "hotkey_fallback", "message": "ok"}) as m_open:
            res = drv.open_chat("Ali")
            self.assertTrue(res["ok"])
            self.assertEqual(res["mode"], "hotkey_fallback")
            m_open.assert_called_once_with("Ali")

        _, err = validate_tool_args("manage_calendar", {"action": "create", "title": "Sync"}, BUILTIN_TOOLS)
        self.assertIsNotNone(err)
        self.assertEqual(err["field_errors"][0]["field"], "time_str")


if __name__ == "__main__":
    unittest.main(verbosity=2)
