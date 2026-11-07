import os
import re
import json
import datetime
import webbrowser
import threading
import requests
import tkinter as tk
from tkinter import scrolledtext
import sounddevice as sd
import speech_recognition as sr
import pyttsx3
from dotenv import load_dotenv

load_dotenv()

fs = 16000
MODEL = "openai/gpt-oss-20b"
MEMORY_FILE = "memory.json"
history = []
running = False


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


def log(text):
    def _add():
        box.configure(state="normal")
        box.insert(tk.END, text + "\n\n")
        box.see(tk.END)
        box.configure(state="disabled")
    root.after(0, _add)


def set_status(text):
    root.after(0, lambda: status.config(text=text))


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
        resp = requests.post(url, headers=headers, json=data, timeout=60)
        result = resp.json()
        if "choices" not in result:
            print("Groq error:", result)
            return "Sorry, the AI gave an error."
        reply = result["choices"][0]["message"]["content"]
        history.append({"role": "assistant", "content": reply})
        return reply
    except Exception as e:
        return "Sorry, I could not reach the AI. Error: " + str(e)


def handle(command, speak):
    global running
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
    elif command in ("stop", "top", "exit") or "stop" in command:
        speak("Goodbye")
        running = False
        root.after(0, lambda: btn.config(text="Start"))
    else:
        speak(ask_ai(command))


def worker():
    engine = pyttsx3.init()
    r = sr.Recognizer()

    def speak(text):
        log("Jarvis: " + text)
        spoken = re.sub(r"```.*?```", " The code is shown on the screen. ", text, flags=re.DOTALL)
        spoken = re.sub(r"[*`#]", "", spoken)
        engine.say(spoken)
        engine.runAndWait()

    def listen(seconds=8):
        set_status("Listening... (say Jarvis first)")
        rec = sd.rec(int(seconds * fs), samplerate=fs, channels=1, dtype="int16")
        sd.wait()
        set_status("Thinking...")
        audio = sr.AudioData(rec.tobytes(), fs, 2)
        try:
            return r.recognize_google(audio, language="en-IN").lower()
        except Exception:
            return ""

    speak("Hello Muhammad Ali, I am ready")
    while running:
        command = listen()
        if command == "" or "jarvis" not in command:
            continue
        log("You: " + command)
        command = command.replace("jarvis", "").strip()
        if command == "":
            speak("Yes, I am listening")
            continue
        handle(command, speak)
    set_status("Stopped")


def toggle():
    global running
    if not running:
        running = True
        btn.config(text="Stop")
        threading.Thread(target=worker, daemon=True).start()
    else:
        running = False
        btn.config(text="Start")
        set_status("Stopping...")


def on_close():
    global running
    running = False
    root.destroy()


root = tk.Tk()
root.title("Jarvis - Personal AI Assistant")
root.geometry("560x520")

status = tk.Label(root, text="Stopped", font=("Arial", 12))
status.pack(pady=6)

box = scrolledtext.ScrolledText(root, state="disabled", wrap="word", font=("Arial", 11))
box.pack(fill="both", expand=True, padx=10, pady=5)

btn = tk.Button(root, text="Start", font=("Arial", 13), width=14, command=toggle)
btn.pack(pady=10)

root.protocol("WM_DELETE_WINDOW", on_close)
root.mainloop()