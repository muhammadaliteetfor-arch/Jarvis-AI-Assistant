"""Translator: say a sentence and get it in another language, with an easy pronunciation."""
import re

NAME = "translate"
HELP = ["translate good morning to hindi", "how do you say thank you in french", "say where is the station in urdu"]

PATTERNS = [
    r"^translate\s+(.+?)\s+(?:to|into|in)\s+([a-z ]+)$",
    r"^how (?:do|would) (?:you|i) say\s+(.+?)\s+in\s+([a-z ]+)$",
    r"^say\s+(.+?)\s+in\s+(hindi|urdu|arabic|french|spanish|german|chinese|japanese|korean|turkish|persian|"
    r"punjabi|pashto|sindhi|russian|italian|english)$",
]


def handle(command, speak, api):
    for pat in PATTERNS:
        m = re.match(pat, command)
        if not m:
            continue
        text, lang = m.group(1).strip(), m.group(2).strip()
        api.activate("Research Agent", 6)
        out = api.chat("Translate this text into " + lang + ": " + text + "\nReply ONLY with JSON like "
                       '{"text": "the translation in its normal script", "roman": "the same translation written '
                       'in English letters so it is easy to pronounce"}')
        data = api.json_from(out)
        if not isinstance(data, dict) or not data.get("text"):
            speak("Sorry, I could not translate that.")
            return True
        translated, roman = str(data["text"]), str(data.get("roman") or data["text"])
        api.log(lang.title() + ": " + translated + ("  (" + roman + ")" if roman != translated else ""))
        # the normal voice cannot read other scripts, so it says the easy pronunciation instead
        speak(roman if re.search(r"[^\x00-\x7f]", translated) else translated)
        return True
    return False