"""Calendar abstraction supporting Local JSON/Schedule, Google Calendar API, and Outlook Graph API."""
import datetime
import json
import os
import re
import uuid
import requests


def _parse_iso_dt(date_str, time_str):
    d = datetime.date.fromisoformat(date_str)
    s = (time_str or "09:00").strip().upper()
    m = re.match(r"^(\d{1,2})(?::(\d{2}))?\s*(AM|PM)?$", s)
    if not m:
        raise ValueError(f"Unrecognized time format: {time_str}")
    hr = int(m.group(1))
    mn = int(m.group(2) or 0)
    ap = m.group(3)
    if ap == "PM" and hr < 12:
        hr += 12
    elif ap == "AM" and hr == 12:
        hr = 0
    return datetime.datetime(d.year, d.month, d.day, hr, mn, 0)


class CalendarProvider:
    name = "base"

    def list_events(self, day_offset=0):
        raise NotImplementedError

    def create_event(self, title, day_iso, time_str, duration_min=30, attendees=None, description=""):
        raise NotImplementedError

    def reschedule_event(self, event_id_or_title, new_day_iso, new_time_str):
        raise NotImplementedError

    def cancel_event(self, event_id_or_title):
        raise NotImplementedError


class LocalCalendarProvider(CalendarProvider):
    """Transactional local calendar stored in my_calendar.json (+ sync to schedule.json)."""

    name = "local"

    def __init__(self, base_dir, undo_mgr=None):
        self.base_dir = os.path.abspath(base_dir)
        self.cal_path = os.path.join(self.base_dir, "my_calendar.json")
        self.sched_path = os.path.join(self.base_dir, "schedule.json")
        self.undo_mgr = undo_mgr

    def _load_cal(self):
        try:
            with open(self.cal_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, list) else []
        except (OSError, json.JSONDecodeError):
            return []

    def _save_cal(self, items):
        if self.undo_mgr and os.path.isfile(self.cal_path):
            self.undo_mgr.record_state_snapshot([self.cal_path, self.sched_path], label="Calendar update")
        with open(self.cal_path, "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False, indent=2)

    def _sync_schedule_day(self, day_iso, items):
        try:
            with open(self.sched_path, "r", encoding="utf-8") as f:
                sched = json.load(f)
            if not isinstance(sched, dict):
                sched = {}
        except (OSError, json.JSONDecodeError):
            sched = {}
        day_blocks = [
            {"slot": it.get("time", "10:00 AM"), "title": it.get("title", ""), "cal_id": it.get("id", "")}
            for it in items
            if it.get("day") == day_iso and it.get("status", "active") != "cancelled"
        ]
        sched[day_iso] = day_blocks
        with open(self.sched_path, "w", encoding="utf-8") as f:
            json.dump(sched, f, ensure_ascii=False, indent=2)

    def list_events(self, day_offset=0):
        day = (datetime.date.today() + datetime.timedelta(days=int(day_offset))).isoformat()
        items = self._load_cal()
        return [
            dict(it) for it in items
            if it.get("day") == day and it.get("status", "active") != "cancelled"
        ]

    def create_event(self, title, day_iso, time_str, duration_min=30, attendees=None, description="", external_id=""):
        items = self._load_cal()
        ev = {
            "id": uuid.uuid4().hex[:10],
            "external_id": external_id,
            "day": day_iso,
            "time": time_str,
            "duration_min": int(duration_min),
            "title": str(title).strip(),
            "attendees": list(attendees or []),
            "description": str(description or ""),
            "status": "active",
        }
        items.append(ev)
        self._save_cal(items)
        self._sync_schedule_day(day_iso, items)
        return True, ev

    def reschedule_event(self, event_id_or_title, new_day_iso, new_time_str):
        items = self._load_cal()
        q = (event_id_or_title or "").strip().lower()
        target = None
        for it in items:
            if it.get("status", "active") == "cancelled":
                continue
            if q == str(it.get("id", "")).lower() or q == str(it.get("external_id", "")).lower() or q in str(it.get("title", "")).lower():
                target = it
                break
        if not target:
            return False, f"No local event found matching '{event_id_or_title}'."
        old_day = target.get("day")
        target["day"] = new_day_iso
        target["time"] = new_time_str
        self._save_cal(items)
        if old_day:
            self._sync_schedule_day(old_day, items)
        self._sync_schedule_day(new_day_iso, items)
        return True, target

    def cancel_event(self, event_id_or_title):
        items = self._load_cal()
        q = (event_id_or_title or "").strip().lower()
        target = None
        for it in items:
            if it.get("status", "active") == "cancelled":
                continue
            if q == str(it.get("id", "")).lower() or q == str(it.get("external_id", "")).lower() or q in str(it.get("title", "")).lower():
                target = it
                break
        if not target:
            return False, f"No local event found matching '{event_id_or_title}'."
        target["status"] = "cancelled"
        self._save_cal(items)
        self._sync_schedule_day(target.get("day", ""), items)
        return True, target


class GoogleCalendarProvider(CalendarProvider):
    """Google Calendar v3 provider active when OAuth token credentials are configured."""

    name = "google"

    def __init__(self, base_dir):
        self.base_dir = os.path.abspath(base_dir)
        self.token_path = os.getenv("GOOGLE_CALENDAR_TOKEN_FILE") or os.path.join(self.base_dir, "gcal_token.json")

    def is_configured(self):
        return bool(os.getenv("GOOGLE_CALENDAR_TOKEN") or os.path.isfile(self.token_path))

    def _service(self):
        from google.oauth2.credentials import Credentials
        from googleapiclient.discovery import build

        tok_env = os.getenv("GOOGLE_CALENDAR_TOKEN", "").strip()
        if tok_env:
            creds = Credentials(token=tok_env)
        elif os.path.isfile(self.token_path):
            creds = Credentials.from_authorized_user_file(self.token_path, ["https://www.googleapis.com/auth/calendar"])
        else:
            return None
        return build("calendar", "v3", credentials=creds, cache_discovery=False)

    def list_events(self, day_offset=0):
        svc = self._service()
        if not svc:
            return []
        day = datetime.date.today() + datetime.timedelta(days=int(day_offset))
        t_min = datetime.datetime.combine(day, datetime.time.min).astimezone().isoformat()
        t_max = datetime.datetime.combine(day, datetime.time.max).astimezone().isoformat()
        resp = svc.events().list(calendarId="primary", timeMin=t_min, timeMax=t_max, singleEvents=True, orderBy="startTime").execute()
        out = []
        for ev in resp.get("items", []):
            st = (ev.get("start") or {}).get("dateTime") or (ev.get("start") or {}).get("date") or ""
            t_lbl = st[11:16] if len(st) >= 16 else "ALL DAY"
            out.append({"id": ev.get("id", ""), "day": day.isoformat(), "time": t_lbl, "title": ev.get("summary", "Event"), "provider": "google"})
        return out

    def create_event(self, title, day_iso, time_str, duration_min=30, attendees=None, description=""):
        svc = self._service()
        if not svc:
            return False, "Google Calendar credentials not configured."
        start_dt = _parse_iso_dt(day_iso, time_str).astimezone()
        end_dt = start_dt + datetime.timedelta(minutes=int(duration_min))
        body = {
            "summary": title,
            "description": description or "",
            "start": {"dateTime": start_dt.isoformat()},
            "end": {"dateTime": end_dt.isoformat()},
        }
        if attendees:
            body["attendees"] = [{"email": a} for a in attendees if "@" in str(a)]
        created = svc.events().insert(calendarId="primary", body=body).execute()
        return True, {"id": created.get("id", ""), "htmlLink": created.get("htmlLink", "")}

    def reschedule_event(self, event_id_or_title, new_day_iso, new_time_str):
        svc = self._service()
        if not svc:
            return False, "Google Calendar credentials not configured."
        start_dt = _parse_iso_dt(new_day_iso, new_time_str).astimezone()
        end_dt = start_dt + datetime.timedelta(minutes=30)
        ev_id = event_id_or_title
        if " " in ev_id or len(ev_id) < 10:
            found = svc.events().list(calendarId="primary", q=event_id_or_title, maxResults=1).execute().get("items", [])
            if not found:
                return False, f"No Google Calendar event found matching '{event_id_or_title}'."
            ev_id = found[0]["id"]
        updated = svc.events().patch(
            calendarId="primary",
            eventId=ev_id,
            body={"start": {"dateTime": start_dt.isoformat()}, "end": {"dateTime": end_dt.isoformat()}},
        ).execute()
        return True, {"id": updated.get("id", ""), "title": updated.get("summary", "")}

    def cancel_event(self, event_id_or_title):
        svc = self._service()
        if not svc:
            return False, "Google Calendar credentials not configured."
        ev_id = event_id_or_title
        if " " in ev_id or len(ev_id) < 10:
            found = svc.events().list(calendarId="primary", q=event_id_or_title, maxResults=1).execute().get("items", [])
            if not found:
                return False, f"No Google Calendar event found matching '{event_id_or_title}'."
            ev_id = found[0]["id"]
        svc.events().delete(calendarId="primary", eventId=ev_id).execute()
        return True, {"id": ev_id}


class OutlookCalendarProvider(CalendarProvider):
    """Microsoft Graph Outlook Calendar provider active when MS_GRAPH_TOKEN is set."""

    name = "outlook"

    def is_configured(self):
        return bool(os.getenv("MS_GRAPH_TOKEN", "").strip())

    def _headers(self):
        return {"Authorization": "Bearer " + os.getenv("MS_GRAPH_TOKEN", "").strip(), "Content-Type": "application/json"}

    def list_events(self, day_offset=0):
        if not self.is_configured():
            return []
        day = datetime.date.today() + datetime.timedelta(days=int(day_offset))
        start_s = datetime.datetime.combine(day, datetime.time.min).isoformat()
        end_s = datetime.datetime.combine(day, datetime.time.max).isoformat()
        r = requests.get(
            f"https://graph.microsoft.com/v1.0/me/calendarView?startDateTime={start_s}&endDateTime={end_s}",
            headers=self._headers(),
            timeout=15,
        )
        if r.status_code != 200:
            return []
        out = []
        for ev in r.json().get("value", []):
            st = (ev.get("start") or {}).get("dateTime", "")
            out.append({"id": ev.get("id", ""), "day": day.isoformat(), "time": st[11:16] if len(st) >= 16 else "ALL DAY", "title": ev.get("subject", "Event"), "provider": "outlook"})
        return out

    def create_event(self, title, day_iso, time_str, duration_min=30, attendees=None, description=""):
        if not self.is_configured():
            return False, "MS_GRAPH_TOKEN not configured."
        start_dt = _parse_iso_dt(day_iso, time_str)
        end_dt = start_dt + datetime.timedelta(minutes=int(duration_min))
        body = {
            "subject": title,
            "body": {"contentType": "Text", "content": description or ""},
            "start": {"dateTime": start_dt.isoformat(), "timeZone": "UTC"},
            "end": {"dateTime": end_dt.isoformat(), "timeZone": "UTC"},
        }
        if attendees:
            body["attendees"] = [{"emailAddress": {"address": a}, "type": "required"} for a in attendees if "@" in str(a)]
        r = requests.post("https://graph.microsoft.com/v1.0/me/events", headers=self._headers(), json=body, timeout=15)
        if r.status_code in (200, 201):
            return True, r.json()
        return False, f"Outlook API error {r.status_code}: {r.text[:200]}"

    def reschedule_event(self, event_id_or_title, new_day_iso, new_time_str):
        if not self.is_configured():
            return False, "MS_GRAPH_TOKEN not configured."
        start_dt = _parse_iso_dt(new_day_iso, new_time_str)
        end_dt = start_dt + datetime.timedelta(minutes=30)
        r = requests.patch(
            f"https://graph.microsoft.com/v1.0/me/events/{event_id_or_title}",
            headers=self._headers(),
            json={"start": {"dateTime": start_dt.isoformat(), "timeZone": "UTC"}, "end": {"dateTime": end_dt.isoformat(), "timeZone": "UTC"}},
            timeout=15,
        )
        return (r.status_code == 200), (r.json() if r.status_code == 200 else r.text[:200])

    def cancel_event(self, event_id_or_title):
        if not self.is_configured():
            return False, "MS_GRAPH_TOKEN not configured."
        r = requests.delete(f"https://graph.microsoft.com/v1.0/me/events/{event_id_or_title}", headers=self._headers(), timeout=15)
        return (r.status_code in (200, 204)), ("Cancelled" if r.status_code in (200, 204) else r.text[:200])


class UnifiedCalendarManager:
    """Coordinates external calendar providers with transactional local my_calendar.json sync."""

    def __init__(self, base_dir, undo_mgr=None, ics_fn=None):
        self.local = LocalCalendarProvider(base_dir, undo_mgr=undo_mgr)
        self.google = GoogleCalendarProvider(base_dir)
        self.outlook = OutlookCalendarProvider()
        self.ics_fn = ics_fn

    def active_remote_provider(self):
        if self.google.is_configured():
            return self.google
        if self.outlook.is_configured():
            return self.outlook
        return None

    def list_events(self, day_offset=0):
        events = []
        remote = self.active_remote_provider()
        if remote:
            try:
                events.extend(remote.list_events(day_offset))
            except Exception:
                pass
        elif self.ics_fn:
            try:
                ics = self.ics_fn(day_offset)
                if isinstance(ics, list):
                    day = (datetime.date.today() + datetime.timedelta(days=int(day_offset))).isoformat()
                    for t_s, title in ics:
                        events.append({"id": "", "day": day, "time": t_s, "title": title, "provider": "ics"})
            except Exception:
                pass

        for ev in self.local.list_events(day_offset):
            if not any(e.get("title", "").lower() == ev.get("title", "").lower() and e.get("time") == ev.get("time") for e in events):
                events.append({**ev, "provider": "local"})
        return events

    def create_event(self, title, day_iso, time_str, duration_min=30, attendees=None, description=""):
        ext_id = ""
        remote_msg = ""
        remote = self.active_remote_provider()
        if remote:
            ok_r, r_res = remote.create_event(title, day_iso, time_str, duration_min, attendees, description)
            if not ok_r:
                return False, f"{remote.name.title()} calendar error: {r_res}"
            ext_id = str((r_res or {}).get("id", ""))
            remote_msg = f" (synced to {remote.name.title()})"
        ok, ev = self.local.create_event(title, day_iso, time_str, duration_min, attendees, description, external_id=ext_id)
        return ok, f"Scheduled '{title}' on {day_iso} at {time_str}{remote_msg}."

    def reschedule_event(self, event_id_or_title, new_day_iso, new_time_str):
        remote = self.active_remote_provider()
        ok_l, res_l = self.local.reschedule_event(event_id_or_title, new_day_iso, new_time_str)
        ext_target = (res_l.get("external_id") if isinstance(res_l, dict) else "") or event_id_or_title
        remote_msg = ""
        if remote:
            ok_r, r_res = remote.reschedule_event(ext_target, new_day_iso, new_time_str)
            if not ok_r and not ok_l:
                return False, str(r_res)
            if ok_r:
                remote_msg = f" (synced to {remote.name.title()})"
        if not ok_l and not remote_msg:
            return False, str(res_l)
        return True, f"Rescheduled '{event_id_or_title}' to {new_day_iso} at {new_time_str}{remote_msg}."

    def cancel_event(self, event_id_or_title):
        remote = self.active_remote_provider()
        ok_l, res_l = self.local.cancel_event(event_id_or_title)
        ext_target = (res_l.get("external_id") if isinstance(res_l, dict) else "") or event_id_or_title
        remote_msg = ""
        if remote:
            ok_r, r_res = remote.cancel_event(ext_target)
            if ok_r:
                remote_msg = f" (removed from {remote.name.title()})"
            elif not ok_l:
                return False, str(r_res)
        if not ok_l and not remote_msg:
            return False, str(res_l)
        return True, f"Cancelled event '{event_id_or_title}'{remote_msg}."
