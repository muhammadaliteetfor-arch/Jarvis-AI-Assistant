"""Persistent append-only rotating JSONL audit logger and uncaught exception hook manager."""
import json
import os
import sys
import threading
import time
import traceback
import uuid

from core.privacy import redact_secrets


def _redact_obj(val, depth=0):
    if depth > 5:
        return "[DEPTH_LIMIT]"
    if isinstance(val, str):
        clean, _ = redact_secrets(val)
        return clean[:2000]
    if isinstance(val, dict):
        return {str(k)[:80]: _redact_obj(v, depth + 1) for k, v in list(val.items())[:40]}
    if isinstance(val, (list, tuple)):
        return [_redact_obj(x, depth + 1) for x in list(val)[:30]]
    return val


class AuditLogger:
    """Thread-safe rotating JSONL audit log for LLM calls, tools, files, privacy, and crashes."""

    def __init__(self, base_dir, max_bytes=2_000_000, backup_count=5):
        self.base_dir = os.path.abspath(base_dir)
        self.log_dir = os.path.join(self.base_dir, ".jarvis_logs")
        self.log_path = os.path.join(self.log_dir, "audit.jsonl")
        self.max_bytes = max(50_000, int(max_bytes))
        self.backup_count = max(1, int(backup_count))
        self.session_id = uuid.uuid4().hex[:10]
        self._lock = threading.Lock()
        self._hooks_installed = False
        os.makedirs(self.log_dir, exist_ok=True)

    def _rotate_if_needed(self):
        if not os.path.isfile(self.log_path):
            return
        try:
            if os.path.getsize(self.log_path) < self.max_bytes:
                return
        except OSError:
            return
        oldest = f"{self.log_path}.{self.backup_count}"
        if os.path.isfile(oldest):
            os.remove(oldest)
        for idx in range(self.backup_count - 1, 0, -1):
            src = f"{self.log_path}.{idx}"
            dst = f"{self.log_path}.{idx + 1}"
            if os.path.isfile(src):
                os.replace(src, dst)
        os.replace(self.log_path, f"{self.log_path}.1")

    def log_event(
        self,
        event_type,
        details=None,
        route="system",
        tier="",
        model="",
        latency_ms=None,
        tokens=None,
        tool_name="",
        tool_args=None,
        tool_outcome="",
        paths_touched=None,
        error="",
    ):
        record = {
            "ts": time.time(),
            "iso_time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "session_id": self.session_id,
            "event_type": str(event_type or "event"),
            "route": str(route or "system"),
            "tier": str(tier or ""),
            "model": str(model or ""),
            "latency_ms": round(float(latency_ms), 1) if latency_ms is not None else None,
            "tokens": _redact_obj(tokens) if tokens else None,
            "tool_name": str(tool_name or ""),
            "tool_args": _redact_obj(tool_args) if tool_args is not None else None,
            "tool_outcome": _redact_obj(str(tool_outcome)) if tool_outcome else "",
            "paths_touched": [str(p) for p in (paths_touched or [])][:20],
            "error": _redact_obj(str(error)) if error else "",
            "details": _redact_obj(details) if details is not None else None,
        }
        line = json.dumps(record, ensure_ascii=False)
        with self._lock:
            os.makedirs(self.log_dir, exist_ok=True)
            self._rotate_if_needed()
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        return record

    def _all_log_files(self):
        files = []
        if os.path.isfile(self.log_path):
            files.append(self.log_path)
        for idx in range(1, self.backup_count + 1):
            cand = f"{self.log_path}.{idx}"
            if os.path.isfile(cand):
                files.append(cand)
        return files

    def query_logs(self, limit=150, query="", event_type="", route=""):
        """Read newest-first records from rotating JSONL files matching optional filters."""
        q = (query or "").strip().lower()
        et = (event_type or "").strip().lower()
        rt = (route or "").strip().lower()
        out = []
        max_n = max(1, int(limit))
        with self._lock:
            files = self._all_log_files()
        for fpath in files:
            try:
                with open(fpath, "r", encoding="utf-8", errors="ignore") as f:
                    lines = f.read().splitlines()
            except OSError:
                continue
            for raw in reversed(lines):
                if not raw.strip():
                    continue
                try:
                    rec = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if et and rec.get("event_type", "").lower() != et:
                    continue
                if rt and rec.get("route", "").lower() != rt:
                    continue
                if q and q not in raw.lower():
                    continue
                out.append(rec)
                if len(out) >= max_n:
                    return out
        return out

    def install_exception_hooks(self, ui_log_fn=None):
        """Capture uncaught main-thread and background-thread exceptions to audit.jsonl."""
        if self._hooks_installed:
            return
        self._hooks_installed = True
        prev_sys_hook = sys.excepthook
        prev_thread_hook = getattr(threading, "excepthook", None)

        def _sys_hook(exc_type, exc_val, exc_tb):
            tb_txt = "".join(traceback.format_exception(exc_type, exc_val, exc_tb))
            self.log_event("uncaught_exception", route="system", error=tb_txt)
            if ui_log_fn:
                try:
                    ui_log_fn(f"Uncaught error logged: {exc_type.__name__}: {exc_val}")
                except Exception:
                    pass
            if callable(prev_sys_hook):
                prev_sys_hook(exc_type, exc_val, exc_tb)

        def _thread_hook(args):
            tb_txt = "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback))
            tname = getattr(args.thread, "name", "unknown")
            self.log_event(
                "thread_exception",
                details={"thread": tname},
                route="system",
                error=tb_txt,
            )
            if ui_log_fn:
                try:
                    ui_log_fn(f"Background thread '{tname}' error logged: {args.exc_type.__name__}: {args.exc_value}")
                except Exception:
                    pass
            if callable(prev_thread_hook):
                prev_thread_hook(args)

        sys.excepthook = _sys_hook
        if hasattr(threading, "excepthook"):
            threading.excepthook = _thread_hook
