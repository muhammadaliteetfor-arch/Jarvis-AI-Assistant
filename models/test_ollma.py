import ollama

r = ollama.chat(
    model="qwen2.5:1.5b",
    messages=[{"role": "user", "content": "I want to open the calculator. Reply with one word only: open_calculator or open_browser."}]
)
print(r["message"]["content"])