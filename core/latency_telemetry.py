"""Lightweight, zero-dependency per-turn voice latency telemetry (no sensitive payloads logged)."""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
import threading
import time
from typing import Any, Callable, Dict, Iterator, Optional

STAGES = ("stt_ms", "route_ms", "llm_ms", "tools_ms", "tts_ms")
DEFAULT_LOG_PATH = os.path.join("logs", "voice_latency.jsonl")
_FILE_LOCK = threading.Lock()


class TurnLatencyTracker:
    """Tracks monotonic per-stage durations (ms) for a single assistant turn."""

    def __init__(self, route: str = "") -> None:
        self._t0: float = time.perf_counter()
        self._active: Dict[str, float] = {}
        self._ms: Dict[str, float] = {k: 0.0 for k in STAGES}
        self._lock = threading.Lock()
        self.route: str = self._norm_route(route)
        self.tools_used: bool = False
        self.emitted: bool = False
        self._emitted_snapshot: Optional[Dict[str, Any]] = None

    @staticmethod
    def _norm_key(stage: str) -> str:
        s = (stage or "").strip().lower()
        return s if s.endswith("_ms") else f"{s}_ms"

    @staticmethod
    def _norm_route(route: str) -> str:
        r = (route or "").strip().lower()
        if r in ("cloud", "local", "shortcut"):
            return r
        return "unknown" if r else ""

    def set_meta(self, route: Optional[str] = None, tools_used: Optional[bool] = None) -> None:
        with self._lock:
            if route is not None:
                self.route = self._norm_route(route)
            if tools_used is not None:
                self.tools_used = bool(tools_used)

    def start_stage(self, stage: str) -> None:
        key = self._norm_key(stage)
        if key not in self._ms:
            return
        with self._lock:
            self._active[key] = time.perf_counter()

    def stop_stage(self, stage: str) -> int:
        key = self._norm_key(stage)
        if key not in self._ms:
            return 0
        now = time.perf_counter()
        with self._lock:
            t_start = self._active.pop(key, None)
            if t_start is None:
                return 0
            elapsed_ms = max(0.0, (now - t_start) * 1000.0)
            self._ms[key] += elapsed_ms
            return int(round(elapsed_ms))

    def record_ms(self, stage: str, elapsed_ms: float) -> None:
        key = self._norm_key(stage)
        if key not in self._ms:
            return
        with self._lock:
            self._ms[key] += max(0.0, float(elapsed_ms or 0.0))

    @contextmanager
    def stage(self, stage: str) -> Iterator[None]:
        self.start_stage(stage)
        try:
            yield
        finally:
            self.stop_stage(stage)

    def snapshot(self) -> Dict[str, Any]:
        total_ms = int(round(max(0.0, (time.perf_counter() - self._t0) * 1000.0)))
        with self._lock:
            rec: Dict[str, Any] = {
                "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "route": self.route or "unknown",
                "tools_used": self.tools_used,
            }
            for k in STAGES:
                rec[k] = int(round(self._ms[k]))
            rec["total_ms"] = total_ms
            return rec

    def format_line(self, snap: Optional[Dict[str, Any]] = None) -> str:
        s = snap if snap is not None else self.snapshot()
        tools_flag = "yes" if s["tools_used"] else "no"
        return (
            f"[LATENCY] route={s['route']} tools={tools_flag} "
            f"stt_ms={s['stt_ms']} route_ms={s['route_ms']} "
            f"llm_ms={s['llm_ms']} tools_ms={s['tools_ms']} "
            f"tts_ms={s['tts_ms']} total_ms={s['total_ms']}"
        )

    def emit(
        self,
        log_fn: Optional[Callable[[str], Any]] = None,
        log_path: str = DEFAULT_LOG_PATH,
    ) -> Dict[str, Any]:
        """Emit one concise console line and append one JSONL record once (idempotent, never raises)."""
        with self._lock:
            if self.emitted and self._emitted_snapshot is not None:
                return dict(self._emitted_snapshot)
        snap = self.snapshot()
        with self._lock:
            if self.emitted and self._emitted_snapshot is not None:
                return dict(self._emitted_snapshot)
            self.emitted = True
            self._emitted_snapshot = dict(snap)
        line = self.format_line(snap)
        try:
            if callable(log_fn):
                log_fn(line)
            else:
                print(line)
        except Exception:
            pass

        if log_path:
            try:
                parent = os.path.dirname(os.path.abspath(log_path))
                if parent:
                    os.makedirs(parent, exist_ok=True)
                encoded = json.dumps(snap, ensure_ascii=False) + "\n"
                with _FILE_LOCK:
                    with open(log_path, "a", encoding="utf-8") as f:
                        f.write(encoded)
            except Exception:
                pass
        return snap
