"""Custom Voice Routines & Multi-Step Workflow Manager."""
import json
import os
import re
import threading
import time


DEFAULT_ROUTINES = [
    {
        "name": "coding",
        "description": "Open coding workspace and start a 25m focus sprint",
        "triggers": ["start coding routine", "coding routine", "coding mode", "dev routine"],
        "steps": ["open vs code", "open github", "start focus 25"],
        "run_count": 0,
        "last_run": "",
    },
    {
        "name": "morning",
        "description": "Morning briefing and unread email check",
        "triggers": ["morning routine", "start morning routine", "start my day"],
        "steps": ["good morning", "how many unread emails"],
        "run_count": 0,
        "last_run": "",
    },
    {
        "name": "bedtime",
        "description": "Dim screen, lower volume, and lock protected projects",
        "triggers": ["bedtime", "bedtime routine", "night routine", "sleep routine"],
        "steps": ["set brightness 20", "set volume 25", "lock all projects"],
        "run_count": 0,
        "last_run": "",
    },
    {
        "name": "study",
        "description": "Quiet volume and start a 25-minute focus timer",
        "triggers": ["study routine", "start study routine", "deep focus routine"],
        "steps": ["set volume 20", "start focus 25"],
        "run_count": 0,
        "last_run": "",
    },
]


def _clean_name(name):
    return re.sub(r"\s+", " ", (name or "").strip().lower())


def parse_steps_text(text):
    """Parse newline/comma/then-separated steps into a clean non-empty list."""
    if isinstance(text, (list, tuple)):
        raw = [str(x).strip() for x in text]
    else:
        # Split on newlines or semicolons; keep commas inside natural phrases unless single-line
        s = str(text or "")
        if "\n" in s or ";" in s:
            raw = re.split(r"[\r\n;]+", s)
        else:
            raw = re.split(r"\s*(?:,|->|\bthen\b|\band then\b)\s*", s)
    return [item.strip() for item in raw if item and item.strip()]


class RoutineManager:
    """Thread-safe CRUD, trigger matching, and sequential execution for voice routines."""

    def __init__(self, json_path):
        self.json_path = json_path
        self._lock = threading.Lock()
        self._active_stack = set()
        self._ensure_file()

    def _ensure_file(self):
        if os.path.isfile(self.json_path):
            return
        self._save_list([dict(r) for r in DEFAULT_ROUTINES])

    def _load_list(self):
        try:
            with open(self.json_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, list):
                return data
        except Exception:
            pass
        return [dict(r) for r in DEFAULT_ROUTINES]

    def _save_list(self, items):
        parent = os.path.dirname(os.path.abspath(self.json_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(self.json_path, "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False, indent=2)

    def list_routines(self):
        with self._lock:
            return [dict(r) for r in self._load_list()]

    def get_routine(self, name):
        key = _clean_name(name)
        with self._lock:
            for r in self._load_list():
                if _clean_name(r.get("name")) == key:
                    return dict(r)
        return None

    def save_routine(self, name, triggers, steps, description=""):
        cname = _clean_name(name)
        if not cname:
            return False, "Routine name is required."
        step_list = parse_steps_text(steps)
        if not step_list:
            return False, "Add at least one command step."

        if isinstance(triggers, str):
            trig_list = [t.strip().lower() for t in triggers.split(",") if t.strip()]
        else:
            trig_list = [str(t).strip().lower() for t in (triggers or []) if str(t).strip()]
        if not trig_list:
            trig_list = [f"{cname} routine", f"start {cname} routine"]

        with self._lock:
            items = self._load_list()
            updated = False
            for r in items:
                if _clean_name(r.get("name")) == cname:
                    r["triggers"] = trig_list
                    r["steps"] = step_list
                    r["description"] = (description or "").strip()
                    updated = True
                    break
            if not updated:
                items.append({
                    "name": cname,
                    "description": (description or "").strip(),
                    "triggers": trig_list,
                    "steps": step_list,
                    "run_count": 0,
                    "last_run": "",
                })
            self._save_list(items)
        return True, f"Saved routine '{cname}' with {len(step_list)} step(s)."

    def delete_routine(self, name):
        cname = _clean_name(name)
        with self._lock:
            items = self._load_list()
            kept = [r for r in items if _clean_name(r.get("name")) != cname]
            if len(kept) == len(items):
                return False, f"Routine '{cname}' not found."
            self._save_list(kept)
        return True, f"Deleted routine '{cname}'."

    def match_command(self, command):
        """Return matching routine dict if command invokes a saved routine."""
        c = _clean_name(command)
        if not c:
            return None
        items = self.list_routines()
        # 1. Exact trigger match
        for r in items:
            for trig in r.get("triggers", []):
                if c == _clean_name(trig):
                    return r
        # 2. Explicit "<verb> <name> routine" / "<name> routine"
        m = re.match(r"^(?:(?:run|start|execute|activate|trigger)\s+)?(.+?)\s+routine$", c)
        if m:
            target = _clean_name(m.group(1))
            for r in items:
                if _clean_name(r.get("name")) == target:
                    return r
        m2 = re.match(r"^(?:run|start|execute)\s+routine\s+(.+)$", c)
        if m2:
            target = _clean_name(m2.group(1))
            for r in items:
                if _clean_name(r.get("name")) == target:
                    return r
        return None

    def run_routine(self, name, execute_step_fn, speak_fn=None, delay_s=0.6):
        """Execute each command step sequentially; returns (ok, summary)."""
        r = self.get_routine(name)
        if not r:
            return False, f"Routine '{name}' was not found."
        cname = _clean_name(r["name"])
        with self._lock:
            if cname in self._active_stack:
                return False, f"Routine '{cname}' is already running."
            self._active_stack.add(cname)

        steps = list(r.get("steps") or [])
        ran = 0
        try:
            if speak_fn:
                speak_fn(f"Running {cname} routine ({len(steps)} steps).")
            for idx, step in enumerate(steps):
                execute_step_fn(step, speak_fn or (lambda _t: None))
                ran += 1
                if idx < len(steps) - 1 and delay_s > 0:
                    time.sleep(delay_s)
        finally:
            with self._lock:
                self._active_stack.discard(cname)
                items = self._load_list()
                for item in items:
                    if _clean_name(item.get("name")) == cname:
                        item["run_count"] = int(item.get("run_count", 0)) + 1
                        item["last_run"] = time.strftime("%Y-%m-%d %H:%M")
                        break
                self._save_list(items)

        return True, f"Completed '{cname}' routine ({ran}/{len(steps)} steps)."
