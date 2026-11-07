# Jarvis-AI-Assistant

A voice-controlled personal AI assistant built with Python.
It listens to your voice, answers with speech, remembers things you tell it,
and has a simple desktop window.

## Features

- Wake word: responds only when you say "Jarvis"
- Speech to text (SpeechRecognition + sounddevice)
- Text to speech (pyttsx3)
- AI answers through the Groq API
- Memory: say "Jarvis, remember ..." and it is saved in memory.json
- Commands: time, open YouTube, open Google
- Desktop interface built with tkinter

## How it works

Microphone -> Speech to text -> Wake word check -> Command or AI -> Text to speech -> Speaker

## Setup

1. Install Python and these libraries:

   pip install sounddevice SpeechRecognition pyttsx3 requests python-dotenv numpy

2. Create a free API key at console.groq.com
3. Create a file named .env in the project folder and add one line:

   GROQ_API_KEY=your_key_here

4. Run:

   python assistant_gui.py

Never share your .env file or upload it to GitHub.

## Example commands

- "Jarvis, what is the time"
- "Jarvis, remember my name is Ali"
- "Jarvis, what is my name"
- "Jarvis, open YouTube"
- "Jarvis stop"

## Author

Muhammad Ali