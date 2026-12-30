"""Expense tracker: say what you spent, ask how much you spent, set a monthly budget."""
import datetime
import re

NAME = "expenses"
HELP = ["i spent 500 rupees on lunch", "how much did i spend today", "how much did i spend this month on food",
        "show expenses", "set monthly budget 20000", "delete last expense"]
FILE = "expenses.json"

_CAT_MAP = {
    "food": ("lunch", "dinner", "breakfast", "food", "snack", "tea", "coffee", "pizza", "burger", "grocery", "groceries"),
    "transport": ("uber", "careem", "indrive", "bus", "petrol", "fuel", "taxi", "ride", "transport", "ticket"),
    "bills": ("bill", "electricity", "gas", "water", "internet", "wifi", "rent", "recharge", "mobile"),
    "study": ("book", "books", "course", "tuition", "notebook", "stationery", "exam", "fee"),
    "shopping": ("clothes", "shoes", "amazon", "daraz", "shopping", "gadget", "phone"),
}


def _category_for(note):
    low = (note or "").lower()
    for cat, kws in _CAT_MAP.items():
        if any(k in low for k in kws):
            return cat
    return "other"


def _fmt(n):
    return str(int(n)) if float(n).is_integer() else "%.2f" % n


def _load(api):
    data = api.load_json(FILE, {})
    data.setdefault("items", [])
    data.setdefault("budget", None)
    return data


def _in_period(date_text, period):
    d = datetime.date.fromisoformat(date_text)
    today = datetime.date.today()
    if period == "today":
        return d == today
    if period == "yesterday":
        return d == today - datetime.timedelta(days=1)
    if period == "this week":
        return d >= today - datetime.timedelta(days=today.weekday())
    return d.year == today.year and d.month == today.month


def _month_total(data):
    return sum(i["amount"] for i in data["items"] if _in_period(i["date"], "this month"))


def handle(command, speak, api):
    c = command.strip()
    if c.startswith("/expense "):
        c = "add expense " + c[9:].strip()
    m = re.match(r"^(?:add (?:an )?expense|i spent|spent|i paid|paid)\s+(?:rs\.?\s*|rupees\s*)?([\d,]+(?:\.\d+)?)"
                 r"\s*(?:rs|rupees?)?\s*(?:on|for|to)?\s*(.*)$", c)
    if m:
        amount = float(m.group(1).replace(",", ""))
        note = m.group(2).strip() or "other"
        cat = _category_for(note)
        data = _load(api)
        data["items"].append({"date": datetime.date.today().isoformat(), "amount": amount, "note": note, "category": cat})
        api.save_json(FILE, data)
        total = _month_total(data)
        msg = "Saved " + _fmt(amount) + " rupees for " + note + " (" + cat + "). This month you spent " + _fmt(total) + " so far."
        if data["budget"] and total > data["budget"]:
            msg += " Warning: you are over your budget of " + _fmt(data["budget"]) + "."
        elif data["budget"] and total > 0.8 * data["budget"]:
            msg += " You have used more than 80 percent of your budget."
        speak(msg)
        return True

    if re.search(r"\b(expense|spending|budget)\b.*\b(breakdown|categories|category|summary)\b", c):
        data = _load(api)
        totals = {}
        for i in data["items"]:
            if _in_period(i["date"], "this month"):
                cat = i.get("category") or _category_for(i.get("note", ""))
                totals[cat] = totals.get(cat, 0.0) + float(i.get("amount", 0))
        if not totals:
            speak("No expenses recorded this month yet.")
            return True
        summary = ", ".join(f"{k}: {_fmt(v)}" for k, v in sorted(totals.items(), key=lambda kv: kv[1], reverse=True))
        speak("This month's spending breakdown: " + summary + ".")
        return True

    m = re.match(r"^how much (?:did i|have i|do i)\s*(?:spend|spent)\s*(.*)$", c)
    if m:
        rest = m.group(1)
        p = re.search(r"\b(today|yesterday|this week|this month)\b", rest)
        period = p.group(1) if p else "this month"
        cat = re.search(r"\bon\s+(.+?)(?:\s+(?:today|yesterday|this week|this month))?$", rest)
        key = cat.group(1).strip() if cat else None
        data = _load(api)
        items = [
            i for i in data["items"]
            if _in_period(i["date"], period)
            and (not key or key in i["note"].lower() or key == i.get("category", "").lower())
        ]
        total = sum(i["amount"] for i in items)
        speak("You spent " + _fmt(total) + " rupees " + (("on " + key + " ") if key else "") + period + ".")
        return True

    if c in ("show expenses", "my expenses", "list expenses", "show my expenses"):
        items = _load(api)["items"][-3:]
        speak("Your latest expenses: " + ". ".join(_fmt(i["amount"]) + " for " + i["note"] for i in items)
              if items else "You have no expenses saved yet.")
        return True

    m = re.match(r"^set (?:my )?(?:monthly )?budget (?:to |for )?([\d,]+)", c)
    if m:
        data = _load(api)
        data["budget"] = float(m.group(1).replace(",", ""))
        api.save_json(FILE, data)
        speak("Monthly budget set to " + _fmt(data["budget"]) + " rupees.")
        return True
    if c in ("how much budget is left", "how much is left in my budget", "budget left"):
        data = _load(api)
        if not data["budget"]:
            speak("You have not set a budget. Say: set monthly budget 20000.")
        else:
            left = data["budget"] - _month_total(data)
            speak("You have " + _fmt(left) + " rupees left this month." if left >= 0
                  else "You are over your budget by " + _fmt(-left) + " rupees.")
        return True

    if c in ("delete last expense", "remove last expense", "undo last expense"):
        data = _load(api)
        if not data["items"]:
            speak("There is no expense to delete.")
            return True
        last = data["items"][-1]

        def do_delete():
            snap_fn = getattr(api, "record_state_snapshot", None)
            if callable(snap_fn):
                snap_fn([FILE], "Delete last expense")
            d = _load(api)
            if d["items"]:
                d["items"].pop()
                api.save_json(FILE, d)
            speak("Deleted.")
        api.ask_confirm(
            "delete the last expense, " + _fmt(last["amount"]) + " for " + last["note"],
            do_delete,
            speak,
            category="file_overwrite",
        )
        return True
    return False