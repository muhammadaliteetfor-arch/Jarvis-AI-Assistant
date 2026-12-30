"""Proactive background watchers, blocker alerts, scheduled briefings, quiet hours, and persistent alert state."""
import datetime
import email
import imaplib
import json
import os
import re
import threading
import time

from core.messaging_hub import get_email_config


URGENT_RE = re.compile(r"\b(urgent|deadline|exam|assignment|quiz|professor|interview|important|asap|meeting)\b", re.I)


def _parse_hhmm(hhmm):
    m = re.match(r"^\s*(\d{1,2}):(\d{2})\s*(AM|PM)?\s*$", str(hhmm or ""), re.I)
    if not m:
        return None
    hr, mn = int(m.group(1)), int(m.group(2))
    ap = (m.group(3) or "").upper()
    if ap == "PM" and hr < 12:
        hr += 12
    elif ap == "AM" and hr == 12:
        hr = 0
    if not (0 <= hr <= 23 and 0 <= mn <= 59):
        return None
    return hr * 60 + mn


def detect_calendar_clashes(events):
    """Return list of overlapping (ev1, ev2) pairs for same-day timed events."""
    parsed = []
    for ev in (events or []):
        start_min = _parse_hhmm(ev.get("time"))
        if start_min is None:
            continue
        dur = max(10, int(ev.get("duration_min") or 30))
        parsed.append((start_min, start_min + dur, ev))
    parsed.sort(key=lambda x: x[0])
    clashes = []
    for i in range(len(parsed)):
        s1, e1, ev1 = parsed[i]
        for j in range(i + 1, len(parsed)):
            s2, e2, ev2 = parsed[j]
            if s2 < e1:
                clashes.append((ev1, ev2))
    return clashes


class ProactiveWatcher:
    """Background watcher for urgent emails, smart blockers, scheduled briefings, quiet hours, and custom timers."""

    def __init__(
        self,
        watchers_path,
        is_running,
        queue_speak,
        log_fn,
        state_path=None,
        get_settings_fn=None,
        get_events_fn=None,
        get_tasks_fn=None,
        get_jobs_fn=None,
        trigger_briefing_fn=None,
    ):
        self.watchers_path = watchers_path
        self.state_path = state_path or os.path.join(os.path.dirname(os.path.abspath(watchers_path)), "proactive_state.json")
        self.is_running = is_running
        self.queue_speak = queue_speak
        self.log_fn = log_fn
        self.get_settings_fn = get_settings_fn or (lambda: {})
        self.get_events_fn = get_events_fn
        self.get_tasks_fn = get_tasks_fn
        self.get_jobs_fn = get_jobs_fn
        self.trigger_briefing_fn = trigger_briefing_fn
        self.enabled = True
        self._thread = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._session_start = time.time()
        self._last_break = 0.0
        self._last_mail_check = 0.0
        self._last_blocker_check = 0.0

        self.watchers = self._load()
        pstate = self._load_state()
        self._seen_mails = set(pstate.get("seen_mails") or [])
        self._sent_alerts = dict(pstate.get("sent_alerts") or {})  # key -> date/timestamp marker
        self._last_briefings = dict(pstate.get("last_briefings") or {})  # "morning"|"evening" -> YYYY-MM-DD

    def _load(self):
        try:
            with open(self.watchers_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                return data if isinstance(data, list) else []
        except Exception:
            return []

    def _save(self):
        try:
            with open(self.watchers_path, "w", encoding="utf-8") as f:
                json.dump(self.watchers, f, indent=2)
        except Exception as exc:
            self.log_fn(f"Proactive watchers save warning: {exc}")

    def _load_state(self):
        try:
            with open(self.state_path, "r", encoding="utf-8") as f:
                d = json.load(f)
                return d if isinstance(d, dict) else {}
        except Exception:
            return {}

    def _save_state(self):
        with self._lock:
            payload = {
                "seen_mails": sorted(self._seen_mails)[-300:],
                "sent_alerts": dict(list(self._sent_alerts.items())[-200:]),
                "last_briefings": dict(self._last_briefings),
            }
        try:
            with open(self.state_path, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2)
        except Exception as exc:
            self.log_fn(f"Proactive state save warning: {exc}")

    def add_watcher(self, label, interval_seconds, message):
        self.watchers.append({
            "label": label,
            "interval": max(60, int(interval_seconds)),
            "message": message,
            "next_at": time.time() + max(60, int(interval_seconds)),
        })
        self._save()

    def in_quiet_hours(self, now_dt=None):
        """Return True when current local time falls inside configured quiet_hours window."""
        st = self.get_settings_fn() or {}
        qh = st.get("quiet_hours") or {}
        if not qh.get("enabled", False):
            return False
        start_m = _parse_hhmm(qh.get("start") or "22:00")
        end_m = _parse_hhmm(qh.get("end") or "07:00")
        if start_m is None or end_m is None or start_m == end_m:
            return False
        dt = now_dt or datetime.datetime.now()
        cur_m = dt.hour * 60 + dt.minute
        if start_m < end_m:
            return start_m <= cur_m < end_m
        return cur_m >= start_m or cur_m < end_m

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._session_start = time.time()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()

    def _emit_alert(self, dedup_key, message, dedup_scope=None, speak=True):
        today = dedup_scope or datetime.date.today().isoformat()
        with self._lock:
            if self._sent_alerts.get(dedup_key) == today:
                return False
            self._sent_alerts[dedup_key] = today
        self._save_state()
        self.log_fn(f"Proactive Alert: {message}")
        if speak and not self.in_quiet_hours():
            self.queue_speak(message)
        return True

    def _check_urgent_mail(self):
        cfg = get_email_config()
        user, pwd = cfg.get("email", ""), cfg.get("password", "")
        if not user or not pwd:
            return
        seen_added = False
        try:
            with imaplib.IMAP4_SSL(cfg["imap_host"], int(cfg["imap_port"]), timeout=12) as box:
                box.login(user, pwd)
                box.select(cfg.get("imap_folder") or "INBOX", readonly=True)
                _, ids = box.search(None, "UNSEEN")
                for num in (ids[0].split() if ids and ids[0] else [])[-8:]:
                    uid = num.decode(errors="ignore")
                    if uid in self._seen_mails:
                        continue
                    _, data = box.fetch(num, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT)])")
                    raw = data[0][1] if data and isinstance(data[0], tuple) else b""
                    msg = email.message_from_bytes(raw)
                    subj = str(msg.get("Subject") or "")
                    sender = str(msg.get("From") or "")
                    self._seen_mails.add(uid)
                    seen_added = True
                    if URGENT_RE.search(subj) and not self.in_quiet_hours():
                        who = sender.split("<")[0].strip(' "') or "someone"
                        self.log_fn(f"Urgent Email from {who}: {subj}")
                        self.queue_speak(f"Hey Ali, quick heads up—you got an urgent email from {who}: {subj}")
        except Exception as exc:
            self.log_fn(f"Proactive mail check warning: {exc}")
        if seen_added:
            self._save_state()

    def evaluate_blockers(self, now_dt=None, emit=True):
        """Scan calendar clashes, upcoming meetings (<=10m), overdue tasks, failed background jobs, and scheduled briefings."""
        dt = now_dt or datetime.datetime.now()
        today = dt.date().isoformat()
        cur_min = dt.hour * 60 + dt.minute
        found = []

        # 1. Calendar clashes & 10-minute pre-meeting countdowns
        events = []
        if callable(self.get_events_fn):
            try:
                events = self.get_events_fn(0) or []
            except Exception:
                events = []

        for ev1, ev2 in detect_calendar_clashes(events):
            msg = f"Calendar clash today: '{ev1.get('title')}' ({ev1.get('time')}) overlaps '{ev2.get('title')}' ({ev2.get('time')})."
            key = f"clash:{today}:{ev1.get('title')}:{ev2.get('title')}:{ev1.get('time')}"
            found.append({"kind": "clash", "key": key, "title": "Calendar Clash", "message": msg})
            if emit:
                self._emit_alert(key, msg, dedup_scope=today)

        for ev in events:
            sm = _parse_hhmm(ev.get("time"))
            if sm is None:
                continue
            mins_left = sm - cur_min
            if 1 <= mins_left <= 10:
                msg = f"Heads up Ali: '{ev.get('title', 'Meeting')}' starts in {mins_left} minute{'s' if mins_left != 1 else ''} at {ev.get('time')}."
                key = f"soon:{today}:{ev.get('title')}:{ev.get('time')}"
                found.append({"kind": "upcoming_meeting", "key": key, "title": "Starting Soon", "message": msg})
                if emit:
                    self._emit_alert(key, msg, dedup_scope=today)

        # 2. Overdue tasks
        if callable(self.get_tasks_fn):
            try:
                tlist = self.get_tasks_fn() or []
            except Exception:
                tlist = []
            overdue = [
                t for t in tlist
                if not t.get("done") and t.get("due_date") and str(t.get("due_date")) < today
            ]
            if overdue:
                first = overdue[0]
                msg = f"Overdue task alert: '{first.get('text')}' was due on {first.get('due_date')}."
                key = f"overdue:{today}:{first.get('text')}:{first.get('due_date')}"
                found.append({"kind": "overdue_task", "key": key, "title": f"{len(overdue)} Overdue Task(s)", "message": msg})
                if emit:
                    self._emit_alert(key, msg, dedup_scope=today)

        # 3. Failed background jobs (builds, tests, indexing)
        if callable(self.get_jobs_fn):
            try:
                jobs = self.get_jobs_fn(limit=12) or []
            except Exception:
                jobs = []
            for j in jobs:
                if j and j.get("status") == "failed":
                    err = (j.get("error") or "failed").strip()[:90]
                    msg = f"Blocker alert: background job '{j.get('label')}' failed ({err})."
                    key = f"job_failed:{j.get('id')}"
                    found.append({"kind": "job_failed", "key": key, "title": f"Job Failed: {j.get('label')}", "message": msg})
                    if emit:
                        self._emit_alert(key, msg, dedup_scope=j.get("id"))

        # 4. Scheduled Morning / Evening Briefings
        st = self.get_settings_fn() or {}
        b_cfg = st.get("briefing_schedule") or {}
        if callable(self.trigger_briefing_fn) and not self.in_quiet_hours(dt):
            for mode_k, def_en, def_t in (
                ("morning", False, "08:30"),
                ("evening", False, "19:00"),
            ):
                en = bool(b_cfg.get(f"{mode_k}_enabled", def_en))
                hm = _parse_hhmm(b_cfg.get(f"{mode_k}_time") or def_t)
                if en and hm is not None and 0 <= (cur_min - hm) <= 180:
                    if self._last_briefings.get(mode_k) != today:
                        self._last_briefings[mode_k] = today
                        self._save_state()
                        if emit:
                            self.queue_speak(lambda sp, m=mode_k: self.trigger_briefing_fn(sp, mode=m))

        return found

    def _loop(self):
        while not self._stop.wait(30.0):
            if not self.enabled or not self.is_running():
                continue
            now = time.time()
            # Gentle break check-in after 90 minutes continuous active session
            if now - self._session_start >= 5400 and now - self._last_break >= 5400:
                self._last_break = now
                if not self.in_quiet_hours():
                    self.queue_speak("Hey Ali, you've been locked in for about 90 minutes. Take a quick stretch and grab some water.")

            # Smart blockers + scheduled briefings check every 60 seconds
            if now - self._last_blocker_check >= 60:
                self._last_blocker_check = now
                self.evaluate_blockers(emit=True)

            # Urgent email check every 15 minutes
            if now - self._last_mail_check >= 900:
                self._last_mail_check = now
                self._check_urgent_mail()

            # Custom user watchers
            changed = False
            for w in self.watchers:
                if now >= float(w.get("next_at", 0)):
                    w["next_at"] = now + float(w.get("interval", 3600))
                    changed = True
                    if not self.in_quiet_hours():
                        self.queue_speak(str(w.get("message", "Reminder")))
            if changed:
                self._save()
