import os
import json
import datetime
import webbrowser
import urllib.request
try:
    import requests  # type: ignore[import-not-found]
except ImportError:
    requests = None

try:
    import sounddevice as sd  # type: ignore[import-not-found]
except ImportError:
    sd = None

try:
    import speech_recognition as sr  # type: ignore[import-not-found]
except ImportError:
    sr = None
try:
    import pyttsx3  # type: ignore[import-not-found]
except ImportError:
    pyttsx3 = None
try:
    from dotenv import load_dotenv  # type: ignore[import-not-found]
except ImportError:
    def load_dotenv(*args, **kwargs):
        return False

load_dotenv()

engine = pyttsx3.init() if pyttsx3 is not None else None
r = sr.Recognizer() if sr is not None else None
fs = 16000
MODEL = "openai/gpt-oss-20b"
MEMORY_FILE = "memory.json"
history = []

def load_memory():
    try:
        with open(MEMORY_FILE, "r", encoding="utf-8") as f:
            
            return json.load(f)
    except Exception:
        return {"facts": []}

def save_memory(mem):
    with open(MEMORY_FILE, "w", encoding="utf-8") as f:
        json.dump(mem, f, ensure_ascii=False, indent=2)

memory = load_memory()

def speak(text):
    print("Assistant:", text)
    if engine is not None:
        engine.say(text)
        engine.runAndWait()

def ask_ai(question):
    global history
    facts = "; ".join(memory["facts"]) or "nothing yet"
    system = ("You are Jarvis, a helpful personal assistant. "
              "Reply in one or two short sentences. "
              "Things the user asked you to remember: " + facts)
    history.append({"role": "user", "content": question})
    history = history[-10:]
    messages = [{"role": "system", "content": system}] + history
    url = "https://api.groq.com/openai/v1/chat/completions"
    headers = {"Authorization": "Bearer " + str(os.getenv("GROQ_API_KEY"))}
    data = {"model": MODEL, "messages": messages}
    try:
        if requests is not None:
            resp = requests.post(url, headers=headers, json=data, timeout=60)
            result = resp.json()
        else:
            body = json.dumps(data).encode("utf-8")
            req = urllib.request.Request(
                url,
                data=body,
                headers={**headers, "Content-Type": "application/json"},
                method="POST"
            )
            with urllib.request.urlopen(req, timeout=60) as resp:
                result = json.loads(resp.read().decode("utf-8"))

        if "choices" not in result:
            print("Groq error:", result)
            return "Sorry, the AI gave an error."
        reply = result["choices"][0]["message"]["content"]
        history.append({"role": "assistant", "content": reply})
        return reply
    except Exception as e:
        return "Sorry, I could not reach the AI. Error: " + str(e)

def listen(seconds=8):
    if sd is None or sr is None or r is None:
        missing = []
        if sd is None:
            missing.append("sounddevice")
        if sr is None:
            missing.append("SpeechRecognition")
        print("Microphone support is unavailable because " + ", ".join(missing) + " is not installed.")
        return ""

    print("Listening...")
    rec = sd.rec(int(seconds * fs), samplerate=fs, channels=1, dtype="int16")
    sd.wait()
    audio = sr.AudioData(rec.tobytes(), fs, 2)
    try:
        return r.recognize_google(audio, language="en-IN").lower()
    except Exception:
        return ""

speak("Hello Muhammad Ali, I am ready")

while True:
    command = listen()
    print("You said:", command)
    if command == "" or "jarvis" not in command:
        continue
    command = command.replace("jarvis", "").strip()
    if command == "":
        speak("Yes, I am listening")
        continue

    if "forget everything" in command:
        memory["facts"] = []
        save_memory(memory)
        speak("Okay, I have forgotten everything")
    elif "remember" in command:
        fact = command.split("remember", 1)[1].strip()
        if fact:
            memory["facts"].append(fact)
            save_memory(memory)
            speak("Okay, I will remember that")
        else:
            speak("What should I remember?")
    elif "time" in command:
        speak("The time is " + datetime.datetime.now().strftime("%I:%M %p"))
    elif "youtube" in command:
        speak("Opening YouTube")
        webbrowser.open("https://www.youtube.com")
    elif "google" in command:
        speak("Opening Google")
        webbrowser.open("https://www.google.com")
    elif "stop" in command or "exit" in command:
        speak("Goodbye")
        break
    elif command == "":
        continue
    else:
        speak(ask_ai(command))