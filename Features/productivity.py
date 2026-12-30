"""All-rounder productivity: safe calculator, unit/currency/timezone converter, habits & streaks,
time-blocking schedule, focus hour tracking, quick snippets, and workspace scene modes."""
import ast
import datetime
import math
import operator
import re
import time
from zoneinfo import ZoneInfo

import requests

NAME = "productivity"
PRIORITY = 1
HELP = [
    "calculate 240 * 18",
    "convert 100 usd to pkr",
    "add habit exercise",
    "done habit exercise",
    "schedule deep work at 3 pm",
    "start work mode",
    "save snippet email: Best regards, Ali",
]

HABITS_FILE = "habits.json"
SCHEDULE_FILE = "schedule.json"
FOCUS_FILE = "focus_stats.json"
SNIPPETS_FILE = "snippets.json"

_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
    ast.USub: operator.neg,
    ast.UAdd: operator.pos,
}
_FUNCS = {
    "sqrt": math.sqrt,
    "abs": abs,
    "round": round,
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "log": math.log10,
    "ln": math.log,
    "pi": math.pi,
    "e": math.e,
}


def safe_eval_math(expr):
    """Safely evaluate arithmetic expressions like '240 * 18' or '15% of 2000'."""
    s = (expr or "").strip().lower()
    s = re.sub(r"(\d+(?:\.\d+)?)\s*%\s*of\s*(\d+(?:\.\d+)?)", r"(\1/100)*\2", s)
    s = s.replace("x", "*").replace("×", "*").replace("÷", "/").replace("^", "**")
    s = re.sub(r"\bplus\b", "+", s)
    s = re.sub(r"\bminus\b", "-", s)
    s = re.sub(r"\b(?:times|multiplied by)\b", "*", s)
    s = re.sub(r"\bdivided by\b", "/", s)
    if not re.match(r"^[0-9a-z+\-*/().%\s,_]+$", s):
        return None
    try:
        node = ast.parse(s, mode="eval").body
    except Exception:
        return None

    def _ev(n):
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
            return float(n.value)
        if isinstance(n, ast.Name) and n.id in _FUNCS and isinstance(_FUNCS[n.id], float):
            return _FUNCS[n.id]
        if isinstance(n, ast.BinOp) and type(n.op) in _OPS:
            return _OPS[type(n.op)](_ev(n.left), _ev(n.right))
        if isinstance(n, ast.UnaryOp) and type(n.op) in _OPS:
            return _OPS[type(n.op)](_ev(n.operand))
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in _FUNCS:
            fn = _FUNCS[n.func.id]
            if callable(fn) and len(n.args) == 1:
                return float(fn(_ev(n.args[0])))
        raise ValueError("unsupported")

    try:
        val = _ev(node)
        if math.isfinite(val):
            return int(val) if val.is_integer() else round(val, 4)
    except Exception:
        return None
    return None


_UNIT_FACTORS = {
    ("km", "miles"): 0.621371, ("kilometers", "miles"): 0.621371, ("kilometer", "mile"): 0.621371,
    ("miles", "km"): 1.60934, ("mile", "km"): 1.60934, ("miles", "kilometers"): 1.60934,
    ("m", "ft"): 3.28084, ("meters", "feet"): 3.28084, ("meter", "feet"): 3.28084,
    ("ft", "m"): 0.3048, ("feet", "meters"): 0.3048, ("feet", "m"): 0.3048,
    ("cm", "inch"): 0.393701, ("cm", "inches"): 0.393701, ("inches", "cm"): 2.54, ("inch", "cm"): 2.54,
    ("kg", "lbs"): 2.20462, ("kg", "pounds"): 2.20462, ("kilograms", "pounds"): 2.20462,
    ("lbs", "kg"): 0.453592, ("pounds", "kg"): 0.453592, ("pound", "kg"): 0.453592,
    ("gb", "mb"): 1024.0, ("mb", "gb"): 1 / 1024.0, ("tb", "gb"): 1024.0, ("gb", "tb"): 1 / 1024.0,
    ("liters", "gallons"): 0.264172, ("liter", "gallon"): 0.264172, ("gallons", "liters"): 3.78541,
}
_CURRENCIES = {"usd", "pkr", "eur", "gbp", "aed", "sar", "inr", "cad", "aud", "jpy", "cny", "try"}
_FALLBACK_USD = {"usd": 1.0, "pkr": 278.0, "eur": 0.92, "gbp": 0.79, "aed": 3.67, "sar": 3.75, "inr": 84.5}

_TZ_MAP = {
    "london": "Europe/London", "uk": "Europe/London",
    "dubai": "Asia/Dubai", "uae": "Asia/Dubai",
    "karachi": "Asia/Karachi", "lahore": "Asia/Karachi", "islamabad": "Asia/Karachi", "pakistan": "Asia/Karachi",
    "new york": "America/New_York", "ny": "America/New_York", "est": "America/New_York", "usa": "America/New_York", "america": "America/New_York",
    "california": "America/Los_Angeles", "pst": "America/Los_Angeles",
    "tokyo": "Asia/Tokyo", "japan": "Asia/Tokyo",
    "riyadh": "Asia/Riyadh", "saudi": "Asia/Riyadh",
    "delhi": "Asia/Kolkata", "india": "Asia/Kolkata",
    "beijing": "Asia/Shanghai", "singapore": "Asia/Singapore",
    "paris": "Europe/Paris", "berlin": "Europe/Berlin",
    "istanbul": "Europe/Istanbul", "turkey": "Europe/Istanbul",
    "sydney": "Australia/Sydney", "toronto": "America/Toronto",
    "utc": "UTC", "gmt": "UTC",
}


def convert_units_or_currency(val, src, dst):
    s, d = src.lower().strip(), dst.lower().strip()
    if s in ("c", "celsius") and d in ("f", "fahrenheit"):
        return round(val * 9 / 5 + 32, 2), d.upper()
    if s in ("f", "fahrenheit") and d in ("c", "celsius"):
        return round((val - 32) * 5 / 9, 2), d.upper()
    if (s, d) in _UNIT_FACTORS:
        return round(val * _UNIT_FACTORS[(s, d)], 3), d
    if s in _CURRENCIES and d in _CURRENCIES:
        rate = None
        try:
            r = requests.get(f"https://open.er-api.com/v6/latest/{s.upper()}", timeout=5)
            if r.status_code == 200:
                rate = r.json().get("rates", {}).get(d.upper())
        except Exception:
            rate = None
        if rate is None and s in _FALLBACK_USD and d in _FALLBACK_USD:
            rate = _FALLBACK_USD[d] / _FALLBACK_USD[s]
        if rate is not None:
            return round(val * float(rate), 2), d.upper()
    return None, None


def _streak(dates):
    if not dates:
        return 0
    s = set(dates)
    d = datetime.date.today()
    if d.isoformat() not in s:
        d -= datetime.timedelta(days=1)
    cnt = 0
    while d.isoformat() in s:
        cnt += 1
        d -= datetime.timedelta(days=1)
    return cnt


def _log_focus(api, minutes, label="Focus session"):
    data = api.load_json(FOCUS_FILE, {"sessions": []})
    data["sessions"].append({
        "date": datetime.date.today().isoformat(),
        "minutes": int(minutes),
        "label": label,
        "time": time.strftime("%I:%M %p"),
    })
    api.save_json(FOCUS_FILE, data)


def _today_focus_minutes(api):
    today = datetime.date.today().isoformat()
    data = api.load_json(FOCUS_FILE, {"sessions": []})
    return sum(int(s.get("minutes", 0)) for s in data.get("sessions", []) if s.get("date") == today)


def _copy_clip(text):
    try:
        import pyperclip
        pyperclip.copy(text)
        return True
    except Exception:
        return False


def handle(command, speak, api):
    c = command.strip()
    low = c.lower()

    # ---------- 1. Calculator ----------
    if low.startswith("/calc "):
        expr = c[6:].strip()
        ans = safe_eval_math(expr)
        if ans is not None:
            speak(f"{expr} equals {ans}.")
            return True
    m = re.match(r"^(?:calculate|compute|what is|solve)\s+(.+)$", low)
    if m:
        ans = safe_eval_math(m.group(1))
        if ans is not None:
            speak(f"The answer is {ans}.")
            return True
    if re.match(r"^[\d\s().+\-*/^%]+$", low) and any(op in low for op in "+-*/^%"):
        ans = safe_eval_math(low)
        if ans is not None:
            speak(f"The answer is {ans}.")
            return True

    # ---------- 2. Unit & Currency Converter ----------
    if low.startswith("/convert "):
        low = "convert " + low[9:].strip()
    m = re.match(r"^(?:convert\s+)?(\d+(?:\.\d+)?)\s*([a-z]+)\s+(?:to|into|in)\s+([a-z]+)$", low)
    if m:
        val, src, dst = float(m.group(1)), m.group(2), m.group(3)
        res, unit = convert_units_or_currency(val, src, dst)
        if res is not None:
            speak(f"{val:g} {src} is {res} {unit}.")
            return True

    # ---------- 3. World Time / Timezone ----------
    m = re.search(r"\btime\s+(?:in|at|according to|of)\s+([a-z ]+)$", low)
    if m:
        place = m.group(1).strip()
        for key, tz in _TZ_MAP.items():
            if key in place:
                try:
                    now_tz = datetime.datetime.now(ZoneInfo(tz))
                    speak(f"The time in {key.title()} is {now_tz.strftime('%I:%M %p on %A')}.")
                    return True
                except Exception:
                    pass

    # ---------- 4. Habit Tracker & Streaks ----------
    if low.startswith("/habit "):
        low = "habit " + low[7:].strip()
    m = re.match(r"^(?:add|create|new|start)\s+(?:a\s+)?habit\s+(.+)$", low)
    if m:
        name = m.group(1).strip()
        habits = api.load_json(HABITS_FILE, {})
        habits.setdefault(name, [])
        api.save_json(HABITS_FILE, habits)
        speak(f"Added habit: {name}. Say 'done habit {name}' whenever you complete it.")
        return True
    m = re.match(r"^(?:done|complete|finished|log|checked|did)\s+(?:my\s+)?habit\s+(.+)$|^habit\s+(?:done|log)\s+(.+)$", low)
    if m:
        q = (m.group(1) or m.group(2) or "").strip()
        habits = api.load_json(HABITS_FILE, {})
        match = next((k for k in habits if q in k.lower() or k.lower() in q), None)
        if not match:
            habits[q] = []
            match = q
        today = datetime.date.today().isoformat()
        if today not in habits[match]:
            habits[match].append(today)
            api.save_json(HABITS_FILE, habits)
        st = _streak(habits[match])
        speak(f"Logged {match} for today. Current streak: {st} day{'s' if st != 1 else ''}.")
        return True
    if low in ("my habits", "show habits", "list habits", "habit streak", "habit streaks", "/habit", "/habits"):
        habits = api.load_json(HABITS_FILE, {})
        if not habits:
            speak("You have no habits yet. Say: add habit exercise.")
            return True
        today = datetime.date.today().isoformat()
        parts = []
        for k, dates in habits.items():
            done = "done today" if today in dates else "pending"
            parts.append(f"{k}: {_streak(dates)} day streak ({done})")
        speak("Your habits: " + "; ".join(parts) + ".")
        return True
    m = re.match(r"^(?:delete|remove)\s+habit\s+(.+)$", low)
    if m:
        q = m.group(1).strip()
        habits = api.load_json(HABITS_FILE, {})
        match = next((k for k in habits if q in k.lower()), None)
        if match:
            del habits[match]
            api.save_json(HABITS_FILE, habits)
            speak(f"Removed habit {match}.")
        else:
            speak("I couldn't find that habit.")
        return True

    # ---------- 5. Daily Schedule / Time-Blocking ----------
    if low.startswith("/schedule "):
        low = "schedule " + low[10:].strip()
    m = re.match(r"^(?:schedule|time ?block|block)\s+(.+?)\s+(?:at|for)\s+(\d{1,2}(?::\d{2})?\s*(?:am|pm|a\.m\.|p\.m\.)?)$", low)
    if m:
        title, slot = m.group(1).strip(), m.group(2).strip().upper()
        sched = api.load_json(SCHEDULE_FILE, {})
        today = datetime.date.today().isoformat()
        sched.setdefault(today, []).append({"slot": slot, "title": title})
        api.save_json(SCHEDULE_FILE, sched)
        speak(f"Scheduled {title} at {slot}.")
        return True
    if low in ("show schedule", "show my schedule", "my schedule", "daily schedule", "today's schedule", "/schedule"):
        sched = api.load_json(SCHEDULE_FILE, {})
        today = datetime.date.today().isoformat()
        items = sched.get(today, [])
        if not items:
            speak("Your local time-block schedule is empty today. Say: schedule coding at 3 pm.")
        else:
            speak("Today's schedule: " + "; ".join(f"{x['slot']} {x['title']}" for x in items) + ".")
        return True
    if low in ("clear schedule", "clear my schedule"):
        sched = api.load_json(SCHEDULE_FILE, {})
        sched[datetime.date.today().isoformat()] = []
        api.save_json(SCHEDULE_FILE, sched)
        speak("Cleared today's schedule.")
        return True

    # ---------- 6. Focus Timer & Focus Hours Tracking ----------
    if low.startswith("/focus "):
        low = "start focus timer for " + low[7:].strip()
    m = re.match(r"^(?:start|set)\s+(?:a\s+)?focus\s+(?:timer|session)\s+(?:for\s+)?(\d+)\s*(?:mins?|minutes?)$", low)
    if m:
        mins = max(1, int(m.group(1)))
        api.add_reminder(time.time() + mins * 60, f"Focus timer ({mins} min) complete. Great work!", kind="focus")
        _log_focus(api, mins, f"{mins}m focus timer")
        speak(f"Started a {mins} minute focus timer and logged it to today's focus stats.")
        return True
    m = re.match(r"^log\s+focus\s+(\d+)\s*(?:mins?|minutes?)$", low)
    if m:
        mins = max(1, int(m.group(1)))
        _log_focus(api, mins, "Manual focus log")
        total = _today_focus_minutes(api)
        speak(f"Logged {mins} focus minutes. Total today: {total} minutes.")
        return True
    if re.search(r"\b(focus hours|focus stats|focus time|how much did i focus)\b", low) or low == "/focus":
        mins = _today_focus_minutes(api)
        hrs = round(mins / 60.0, 2)
        speak(f"Today you logged {mins} minutes ({hrs} hours) of focus time.")
        return True

    # ---------- 7. Quick Snippets & Templates ----------
    if low.startswith("/snippet "):
        low = "copy snippet " + low[9:].strip()
    m = re.match(r"^(?:save|add)\s+snippet\s+([^:]+):\s*(.+)$", c, flags=re.IGNORECASE)
    if m:
        key = m.group(1).strip().lower()
        val = m.group(2).strip()
        snips = api.load_json(SNIPPETS_FILE, {})
        snips[key] = val
        api.save_json(SNIPPETS_FILE, snips)
        speak(f"Saved snippet {key}.")
        return True
    m = re.match(r"^(?:copy|use|get)\s+snippet\s+(.+)$", low)
    if m:
        key = m.group(1).strip()
        snips = api.load_json(SNIPPETS_FILE, {})
        match = next((k for k in snips if key in k or k in key), None)
        if not match:
            speak("Snippet not found.")
            return True
        ok = _copy_clip(snips[match])
        api.log(f"Snippet [{match}]: {snips[match]}")
        speak(f"Copied snippet {match} to your clipboard." if ok else f"Snippet {match}: {snips[match]}")
        return True
    if low in ("list snippets", "show snippets", "my snippets", "/snippets"):
        snips = api.load_json(SNIPPETS_FILE, {})
        speak("Saved snippets: " + (", ".join(snips.keys()) if snips else "none yet."))
        return True

    # ---------- 8. Workspace Scene Modes / Routines ----------
    if re.search(r"\b(start|activate|enable)\s+(?:work|deep work|coding)\s+mode\b|^work mode$", low):
        api.add_reminder(time.time() + 25 * 60, "Work mode focus round complete! Take a short break.", kind="focus")
        _log_focus(api, 25, "Work mode")
        pending = [t["text"] for t in getattr(api, "tasks", []) if not t.get("done")]
        top = ", ".join(pending[:3]) if pending else "no pending tasks"
        speak(f"Work mode activated. 25 minute focus timer started. Top tasks: {top}.")
        return True
    if re.search(r"\b(start|activate|enable)\s+study\s+mode\b|^study mode$", low):
        api.add_reminder(time.time() + 25 * 60, "Study round done. Take a 5 minute break.", kind="pomodoro")
        _log_focus(api, 25, "Study mode")
        speak("Study mode activated. 25 minute Pomodoro started. Stay focused Ali!")
        return True
    if re.search(r"\b(start|activate|enable)\s+(?:night|relax)\s+mode\b|^night mode$", low):
        try:
            from core.device_control import set_brightness_percent
            set_brightness_percent(35)
        except Exception:
            pass
        speak("Night mode activated. Lowered screen brightness for your eyes.")
        return True

    return False
