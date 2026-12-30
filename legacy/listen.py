import sounddevice as sd
import numpy as np
import speech_recognition as sr

fs = 16000
seconds = 5

print("Listening for 5 seconds... speak now")
recording = sd.rec(int(seconds * fs), samplerate=fs, channels=1, dtype="int16")
sd.wait()

audio = sr.AudioData(recording.tobytes(), fs, 2)
r = sr.Recognizer()

try:
    text = r.recognize_google(audio, language="en-IN")
    print("You said:", text)
except Exception as e:
    print("Error:", e)