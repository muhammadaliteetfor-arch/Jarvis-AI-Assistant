"""Office helper: Word documents, Excel sheets and quick notes by voice."""
import csv
import datetime
import os
import re

NAME = "office"
HELP = ["create a word document about climate change", "make an excel sheet for monthly expenses",
        "take a note buy milk", "read my notes", "open my notes"]


def _slug(text):
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:40] or "file"


def _open(path):
    try:
        os.startfile(path)
    except Exception:
        pass


def _word(api, speak, topic):
    try:
        from docx import Document
    except ImportError:
        speak("Please install python docx first.")
        return
    api.activate("Research Agent", 15)
    out = api.chat("Write a short, clear document about: " + topic + ". Reply ONLY with JSON like "
                   '{"title": "...", "sections": [{"heading": "...", "text": "..."}]} with 3 to 5 sections.')
    data = api.json_from(out)
    if not isinstance(data, dict) or not data.get("sections"):
        speak("Sorry, I could not write that document.")
        return
    doc = Document()
    doc.add_heading(str(data.get("title") or topic), 0)
    for sec in data["sections"]:
        doc.add_heading(str(sec.get("heading", "")), 1)
        doc.add_paragraph(str(sec.get("text", "")))
    path = os.path.join(api.docs_dir, _slug(topic) + ".docx")
    doc.save(path)
    _open(path)
    speak("Your Word document is ready and saved in the Jarvis folder inside Documents.")


def _excel(api, speak, topic):
    api.activate("Research Agent", 15)
    out = api.chat("Create a small spreadsheet for: " + topic + ". Reply ONLY with JSON like "
                   '{"headers": ["Col1", "Col2"], "rows": [["a", 1], ["b", 2]]} with 5 to 10 rows of realistic sample data.')
    data = api.json_from(out)
    if not isinstance(data, dict) or not data.get("headers") or not isinstance(data.get("rows"), list):
        speak("Sorry, I could not make that sheet.")
        return
    base = os.path.join(api.docs_dir, _slug(topic))
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Font
        wb = Workbook()
        ws = wb.active
        ws.append(data["headers"])
        for cell in ws[1]:
            cell.font = Font(bold=True)
        for row in data["rows"]:
            ws.append(row)
        path = base + ".xlsx"
        wb.save(path)
    except ImportError:
        path = base + ".csv"
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(data["headers"])
            w.writerows(data["rows"])
    _open(path)
    speak("Your sheet is ready and saved in the Jarvis folder inside Documents.")


def handle(command, speak, api):
    c = command
    m = re.match(r"^(?:create|make|write|generate)\s+(?:me\s+)?(?:a\s+|an\s+)?(?:word|docx?)\s*"
                 r"(?:document|file|doc)?\s+(?:about|on|for)\s+(.+)$", c)
    if m:
        _word(api, speak, m.group(1).strip())
        return True
    m = re.match(r"^(?:create|make|generate)\s+(?:me\s+)?(?:a\s+|an\s+)?(?:excel|spreadsheet|sheet)\s*"
                 r"(?:file|sheet)?\s+(?:for|of|about|on|with)\s+(.+)$", c)
    if m:
        _excel(api, speak, m.group(1).strip())
        return True
    notes = os.path.join(api.docs_dir, "notes.txt")
    m = re.match(r"^(?:take a note|make a note|write a note|note down|note that)\s*(?:that|to)?\s*(.+)$", c)
    if m:
        with open(notes, "a", encoding="utf-8") as f:
            f.write(datetime.datetime.now().strftime("%d %b %I:%M %p") + "  " + m.group(1).strip() + "\n")
        speak("Noted.")
        return True
    if c in ("read my notes", "read notes", "what are my notes"):
        try:
            lines = [ln.strip() for ln in open(notes, encoding="utf-8") if ln.strip()][-3:]
        except OSError:
            lines = []
        speak("Your latest notes: " + ". ".join(ln.split("  ", 1)[-1] for ln in lines) if lines
              else "You have no notes yet.")
        return True
    if c in ("open my notes", "open notes"):
        if os.path.exists(notes):
            _open(notes)
            speak("Opening your notes")
        else:
            speak("You have no notes yet.")
        return True
    return False