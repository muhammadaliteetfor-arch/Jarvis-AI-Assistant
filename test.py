import os
import requests
from dotenv import load_dotenv

load_dotenv()
key = os.getenv("GROQ_API_KEY")

r = requests.post(
    "https://api.groq.com/openai/v1/chat/completions",
    headers={"Authorization": "Bearer " + str(key)},
    json={
        "model": "openai/gpt-oss-20b",
        "messages": [{"role": "user", "content": "Say hello in one short sentence"}],
    },
    timeout=60,
)
print("Status:", r.status_code)
print(r.text)