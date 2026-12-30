"""Study companion: pomodoro timer, flashcards, quiz mode, simple explanations."""
import random
import re
import time

NAME = "study"
PRIORITY = 1  # checked first, so quiz answers are not taken by other features
HELP = ["start pomodoro", "stop pomodoro", "make flashcards on photosynthesis",
        "quiz me", "quiz me on photosynthesis", "explain recursion simply"]

quiz = {"active": False, "cards": [], "i": 0, "score": 0}


def _make_deck(api, topic):
    out = api.chat("Make 5 short study flashcards about: " + topic + ". Reply ONLY with a JSON list like "
                   '[{"q": "question", "a": "short answer under 15 words"}].')
    cards = api.json_from(out)
    if not isinstance(cards, list):
        return None
    cards = [c for c in cards if isinstance(c, dict) and c.get("q") and c.get("a")]
    return cards or None


def _is_correct(api, card, said):
    out = api.chat("Question: " + card["q"] + "\nCorrect answer: " + card["a"] + "\nStudent said: " + said +
                   "\nIs the student correct? The idea matters, not the exact words. "
                   "Reply with exactly one word: CORRECT or WRONG.")
    if out:
        return out.strip().upper().startswith("CORRECT")
    words = [w for w in re.findall(r"[a-z]+", card["a"].lower()) if len(w) > 3]
    return bool(words) and sum(w in said for w in words) >= max(1, len(words) // 2)


def _ask(speak):
    speak("Question " + str(quiz["i"] + 1) + ". " + quiz["cards"][quiz["i"]]["q"])


def _start_quiz(api, speak, topic=None):
    decks = api.load_json("flashcards.json", {})
    cards = None
    if topic:
        key = next((k for k in decks if topic in k or k in topic), None)
        if key:
            cards = decks[key]
        else:
            speak("Making flashcards on " + topic + " first.")
            cards = _make_deck(api, topic)
            if cards:
                decks[topic] = cards
                api.save_json("flashcards.json", decks)
    elif decks:
        cards = decks[list(decks)[-1]]
    else:
        speak("You have no flashcards yet. Say for example: make flashcards on photosynthesis.")
        return
    if not cards:
        speak("Sorry, I could not make the questions.")
        return
    quiz.update(active=True, cards=random.sample(cards, len(cards)), i=0, score=0)
    speak("Quiz started. Answer by saying Jarvis, then your answer. Say Jarvis skip, or Jarvis stop quiz.")
    _ask(speak)


def handle(command, speak, api):
    c = command
    if quiz["active"]:
        card = quiz["cards"][quiz["i"]]
        if c in ("stop quiz", "end quiz", "quit quiz", "cancel quiz"):
            quiz["active"] = False
            speak("Quiz stopped. You got " + str(quiz["score"]) + " correct.")
            return True
        if c in ("skip", "next", "skip question", "pass", "i do not know", "i dont know", "i don't know"):
            speak("The answer is " + card["a"] + ".")
        elif _is_correct(api, card, c):
            quiz["score"] += 1
            speak("Correct!")
        else:
            speak("Not quite. The answer is " + card["a"] + ".")
        quiz["i"] += 1
        if quiz["i"] >= len(quiz["cards"]):
            quiz["active"] = False
            speak("Quiz finished. You got " + str(quiz["score"]) + " out of " + str(len(quiz["cards"])) + ".")
        else:
            _ask(speak)
        return True

    if re.match(r"^(?:(?:start|begin|set|open|run)\s+(?:a\s+|the\s+)?)?pomodoro(?:\s+timer|\s+session)?$", c) \
            or c in ("start study session", "start a study session", "start studying"):
        api.reminders[:] = [r for r in api.reminders if r.get("kind") != "pomodoro"]
        now = time.time()
        for n in range(4):
            base = now + n * 30 * 60
            api.add_reminder(base + 25 * 60, "Focus round " + str(n + 1) + " is done. Take a 5 minute break.", kind="pomodoro")
            api.add_reminder(base + 30 * 60, "Break is over. Back to study." if n < 3 else
                             "All four rounds are done. Great work.", kind="pomodoro")
        speak("Pomodoro started: four rounds of 25 minutes with 5 minute breaks. Focus now.")
        return True
    if re.match(r"^(?:stop|end|cancel|quit|close)\s+(?:the\s+|my\s+)?pomodoro(?:\s+timer|\s+session)?$", c) \
            or c in ("stop study session", "end study session", "cancel study session"):
        api.reminders[:] = [r for r in api.reminders if r.get("kind") != "pomodoro"]
        api.save_reminders()
        speak("Pomodoro stopped")
        return True

    m = re.match(r"^(?:make|create|generate)\s+(?:some\s+)?(?:flash ?cards?|questions)\s+(?:on|about|for)\s+(.+)$", c)
    if m:
        topic = m.group(1).strip()
        api.activate("Research Agent", 10)
        cards = _make_deck(api, topic)
        if not cards:
            speak("Sorry, I could not make flashcards on that.")
            return True
        decks = api.load_json("flashcards.json", {})
        decks[topic] = cards
        api.save_json("flashcards.json", decks)
        speak("I made " + str(len(cards)) + " flashcards on " + topic + ". Say quiz me to start.")
        return True
    m = re.match(r"^quiz me(?:\s+(?:on|about)\s+(.+))?$", c)
    if m:
        _start_quiz(api, speak, m.group(1).strip() if m.group(1) else None)
        return True

    m = re.match(r"^explain\s+(.+?)\s+(?:simply|in simple words|in easy words|to a beginner|like i am a beginner)$", c)
    if m:
        api.activate("Research Agent", 8)
        out = api.chat("Explain " + m.group(1) + " to a beginner in 3 short sentences, then one tiny example. "
                       "Reply in " + api.reply_language() + ".")
        speak(out or "Sorry, I could not explain that.")
        return True
    return False