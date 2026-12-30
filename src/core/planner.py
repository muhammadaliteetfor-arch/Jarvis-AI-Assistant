"""Live multi-step execution planner tracking pending -> in_progress -> done | failed steps."""
import threading
import time
import uuid


class LivePlanner:
    """Thread-safe execution checklist powering real-time CURRENT OPERATIONS in the HUD."""

    def __init__(self, on_change=None, max_history=24):
        self._lock = threading.Lock()
        self.on_change = on_change
        self.max_history = max_history
        self.active_plan_title = ""
        self.steps = []  # list of dicts: {id, title, tool_name, status, note, started_at, finished_at}

    def _notify(self):
        if self.on_change:
            try:
                self.on_change()
            except Exception:
                pass

    def begin_plan(self, title, step_titles=None):
        with self._lock:
            self.active_plan_title = str(title or "Active Plan")[:90]
            self.steps = []
            for st in (step_titles or []):
                self.steps.append({
                    "id": uuid.uuid4().hex[:8],
                    "title": str(st)[:80],
                    "tool_name": "",
                    "status": "pending",
                    "note": "",
                    "started_at": 0.0,
                    "finished_at": 0.0,
                })
            ids = [st["id"] for st in self.steps]
        self._notify()
        return ids

    def start_step(self, title, tool_name=""):
        sid = uuid.uuid4().hex[:8]
        with self._lock:
            # Promote existing matching pending step if planned upfront
            for st in self.steps:
                if st["status"] == "pending" and (st["title"].lower() == str(title).lower() or st["tool_name"] == tool_name):
                    st["status"] = "in_progress"
                    st["tool_name"] = tool_name or st["tool_name"]
                    st["started_at"] = time.time()
                    sid = st["id"]
                    break
            else:
                self.steps.append({
                    "id": sid,
                    "title": str(title)[:80],
                    "tool_name": str(tool_name or ""),
                    "status": "in_progress",
                    "note": "",
                    "started_at": time.time(),
                    "finished_at": 0.0,
                })
                if len(self.steps) > self.max_history:
                    self.steps = self.steps[-self.max_history:]
        self._notify()
        return sid

    def finish_step(self, step_id, ok=True, note=""):
        with self._lock:
            for st in self.steps:
                if st["id"] == step_id:
                    st["status"] = "done" if ok else "failed"
                    st["note"] = str(note or "")[:120]
                    st["finished_at"] = time.time()
                    break
        self._notify()

    def clear(self):
        with self._lock:
            self.active_plan_title = ""
            self.steps = []
        self._notify()

    def get_state(self):
        with self._lock:
            return {
                "title": self.active_plan_title,
                "steps": [dict(s) for s in self.steps],
            }

    def snapshot_for_hud(self, limit=4):
        """Return live progress cards for HUD CURRENT OPERATIONS (no hardcoded percentages)."""
        with self._lock:
            if not self.steps:
                return []
            total = len(self.steps)
            done_cnt = sum(1 for s in self.steps if s["status"] in ("done", "failed"))
            pct_overall = int(round((done_cnt / max(1, total)) * 100))

            # Prioritize active/failed/recent steps
            ordered = sorted(
                self.steps,
                key=lambda s: (0 if s["status"] == "in_progress" else (1 if s["status"] == "pending" else 2), -s["started_at"]),
            )
            lbl_map = {"pending": "WAIT", "in_progress": "RUN", "done": "DONE", "failed": "FAIL"}
            cards = []
            for st in ordered[:limit]:
                stt = st["status"]
                pct = 100 if stt in ("done", "failed") else (50 if stt == "in_progress" else 0)
                sub = f"[{stt.upper()}] {st['note']}" if st["note"] else f"[{stt.upper()}] ({done_cnt}/{total} • {pct_overall}%)"
                cards.append({
                    "id": st["id"],
                    "title": st["title"],
                    "sub": sub,
                    "status": stt,
                    "state": stt,
                    "right_label": lbl_map.get(stt, stt.upper()),
                    "pct": pct,
                })
            return cards
