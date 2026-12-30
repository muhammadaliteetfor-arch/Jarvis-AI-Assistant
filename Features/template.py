"""Template for your own feature. Files that start with an underscore are NOT loaded by Jarvis.

How to use it:
  1. Copy this file and rename it, for example  weather_alerts.py  (no underscore at the start).
  2. Put your commands inside handle().
  3. Restart Jarvis. To remove the feature later, just delete the file.

api gives you ready-made helpers:
  api.chat(prompt)          ask the AI, returns text or None
  api.json_from(text)       pull a JSON list or dict out of an AI answer
  api.log(text)             show a line in the live feed
  api.activate("Research Agent", 5)   light up an agent card for 5 seconds
  api.load_json(name, default) / api.save_json(name, data)   small data files in the project folder
  api.add_reminder(timestamp, text)   schedule a spoken reminder
  api.describe_screen(question)       look at the screen and answer
  api.ask_confirm(label, action, speak)   ask "are you sure" before doing something risky
  api.project_dir, api.docs_dir       folders you can save files in
"""

NAME = "example"
HELP = ["say hello example"]


def handle(command, speak, api):
    """Return True if you handled the command, False to let Jarvis try something else."""
    if command == "hello example":
        speak("This is my first custom feature")
        return True
    return False