"""Clipboard quick actions (summarize, translate, save note) and Daily Wrap-Up."""
import datetime
import os
import re

NAME = "daily_utils"
HELP = [
    "summarize what i copied",
    "translate what i copied to urdu",
    "save what i copied as a note",
    "daily wrap up",
]


def _paste():
    try:
        import pyperclip
        return (pyperclip.paste() or "").strip()
    except Exception:
        return ""


def handle(command, speak, api):
    c = command.strip().lower()

    if re.search(r"\b(summarize|summary of)\b.*\b(copied|clipboard)\b", c):
        clip = _paste()
        if not clip:
            speak("Your clipboard is empty.")
            return True
        api.activate("Research Agent", 8)
        out = api.chat("Summarize this copied text in 2 to 3 short, clear spoken sentences:\n\n" + clip[:4500])
        speak(out or "Sorry, I couldn't summarize your clipboard.")
        return True

    m = re.match(r"^translate\s+(?:what i copied|my clipboard|clipboard)\s+(?:to|into|in)\s+([a-z ]+)$", c)
    if m:
        clip = _paste()
        if not clip:
            speak("Your clipboard is empty.")
            return True
        lang = m.group(1).strip()
        api.activate("Research Agent", 8)
        out = api.chat(
            f"Translate this text into {lang}. Reply ONLY with JSON like "
            '{"text": "translation", "roman": "easy English-letter pronunciation if non-Latin script"}\n\n'
            + clip[:3000]
        )
        data = api.json_from(out)
        if not isinstance(data, dict) or not data.get("text"):
            speak("Sorry, I couldn't translate your clipboard.")
            return True
        translated, roman = str(data["text"]), str(data.get("roman") or data["text"])
        api.log(f"Clipboard ({lang.title()}): {translated}")
        speak(roman if re.search(r"[^\x00-\x7f]", translated) else translated)
        return True

    if re.search(r"\bsave\b.*\b(copied|clipboard)\b.*\bnote", c):
        clip = _paste()
        if not clip:
            speak("Your clipboard is empty.")
            return True
        os.makedirs(api.docs_dir, exist_ok=True)
        notes = os.path.join(api.docs_dir, "notes.txt")
        with open(notes, "a", encoding="utf-8") as f:
            f.write(datetime.datetime.now().strftime("%d %b %I:%M %p") + "  " + clip[:800].replace("\n", " ") + "\n")
        speak("Saved what you copied to your notes.")
        return True

    if c in ("daily wrap up", "daily wrap-up", "daily summary", "wrap up my day", "end of day summary"):
        tasks = getattr(api, "tasks", [])
        done_n = sum(1 for t in tasks if t.get("done"))
        pending_n = sum(1 for t in tasks if not t.get("done"))
        today_iso = datetime.date.today().isoformat()
        exp_data = api.load_json("expenses.json", {})
        spent_today = sum(
            float(i.get("amount", 0))
            for i in exp_data.get("items", [])
            if i.get("date") == today_iso
        )
        spent_str = str(int(spent_today)) if spent_today.is_integer() else f"{spent_today:.2f}"
        parts = [f"Today you finished {done_n} tasks with {pending_n} left pending."]
        if spent_today > 0:
            parts.append(f"You spent {spent_str} rupees today.")
        cal_fn = getattr(api, "calendar_events", None)
        if cal_fn:
            ev = cal_fn(1)
            if isinstance(ev, list):
                parts.append(f"Tomorrow you have {len(ev)} calendar events." if ev else "Tomorrow's calendar is clear.")
        speak(" ".join(parts))
        return True

    return False
