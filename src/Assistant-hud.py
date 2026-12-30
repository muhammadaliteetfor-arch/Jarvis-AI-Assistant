import os
import sys

if __name__ == "__main__" and not getattr(sys, "frozen", False):
    from core.venv_bootstrap import ensure_project_venv

    ensure_project_venv(__file__)

import re
import io
import wave
import json
import time
import math
import ctypes
import asyncio
import tempfile
from collections import deque
import queue
import difflib
import shutil
import subprocess
import datetime
import webbrowser
import threading
import urllib.parse
import requests
import numpy as np
import tkinter as tk
import sounddevice as sd
import speech_recognition as sr
import pyttsx3
from dotenv import load_dotenv
load_dotenv()

from core.memory_rag import LocalRAG, ProjectMemoryNotes, SemanticMemory, is_noisy_habit
from core.offline_ai import OfflineLLM
from core.mcp_client import MCPManager
from core.agent_tools import run_tool_agent, stream_chat_sentences
from core.approval_gate import ApprovalGate
from core.audit_log import AuditLogger
from core.calendar_provider import UnifiedCalendarManager
from core.dev_context import gather_dev_context
from core.job_runner import BackgroundJobRunner
from core.model_router import ModelRouter
from core.permissions import PermissionPolicy
from core.planner import LivePlanner
from core.undo_manager import UndoManager
from core.privacy import PrivacyController, is_sensitive_path, redact_messages, redact_secrets, scrub_text
from core.proactive import ProactiveWatcher, detect_calendar_clashes
from core.voice_pipeline import (
    AdaptiveVAD,
    PTT_HOTKEY_PRESETS,
    PushToTalkMonitor,
    StreamingTTSPlayer,
    VALID_LISTENING_MODES,
    run_echo_gated_barge_in,
)
from core.whatsapp_web import WhatsAppWebDriver
from core.win_uia import (
    capture_screen_region,
    extract_uia_tree,
    find_uia_element,
    format_uia_summary,
    get_foreground_hwnd,
)
from core.laptop_ops import find_on_laptop, get_active_window_title
from core.device_control import (
    ClipboardHistory,
    ScreenRecorder,
    find_chrome_exe,
    format_pc_health,
    get_pc_health,
    organize_folder,
    set_brightness_percent,
    set_volume_percent,
    use_chrome_as_default,
)
from core.mobile_bridge import (
    MobileBridge,
    build_phone_handler,
    has_adb_device,
    run_adb,
)
from security.biometric_auth import (
    BiometricAuthenticator,
    BiometricSecurityError,
    ModelIntegrityError,
    open_camera as open_biometric_camera,
)
from security.config import load_biometric_config
from core.project_vault import ProjectVault
from core.hud_pages import HudDashboard
from core.hud_theme import THEMES as HUD_THEMES, VERSION as HUD_VERSION, FONT_DISPLAY, FONT_MONO, FONT_UI, px_font
from core.hud_widgets import JarvisHudView
from core.win_tray import (
    WinTrayIcon,
    get_startup_enabled,
    get_windows_idle_seconds,
    set_startup_enabled,
)
from core.remote_bridge import TelegramBridge, generate_qr_pil
from core.safety_policy import SafetyPolicy
from core.intent_resolver import (
    collapse_repeated_words,
    discover_user_folders,
    is_code_or_long_prompt,
    is_explicit_dictation,
    is_interrupt_command,
    is_memory_query,
    is_short_direct_command,
    is_time_query,
    is_undo_command,
    resolve_alias,
    resolve_intent,
)
from core.persona import detect_reply_script, polish_for_speech, select_edge_voices
from core.text_encoding import decode_http_utf8, ensure_utf8_env, fix_mojibake

ensure_utf8_env()
from core.voice_turn import VoiceApprovalCoordinator, VoiceTurnController, parse_approval_verdict
from core.voice_pipeline import first_win_transcribe
from core.context_compactor import SessionCompactor, load_owner_profile
from core.orchestrator import SubAgentOrchestrator, load_cron_yaml
from core.presence_guard import PresenceWatcher
from core.routines import RoutineManager
from core.screen_clipboard_ai import ScreenClipboardAI
from core.messaging_hub import (
    MessagingHub,
    get_email_config,
    normalize_contacts_dict,
    parse_draft_voice_command,
    parse_schedule_time,
    parse_schedule_voice_command,
    save_env_keys,
    send_email_smtp,
    test_email_protocols,
)
from core.voice_auth import (
    ENROLL_PROMPTS as VOICE_ENROLL_PROMPTS,
    VoiceAuthenticator,
    extract_voice_embedding,
    is_sensitive_command,
)

try:
    import psutil
except ImportError:
    psutil = None

load_dotenv()
CHROME_EXE = use_chrome_as_default()

fs = 16000
MODEL = "openai/gpt-oss-120b"
EDGE_VOICE = os.getenv("JARVIS_VOICE", "en-US-GuyNeural")
if getattr(sys, "frozen", False):
    _BASE_DIR = os.path.dirname(os.path.abspath(sys.executable))
    _RESOURCE_DIR = getattr(sys, "_MEIPASS", _BASE_DIR)
else:
    _this_dir = os.path.dirname(os.path.abspath(globals().get("__file__", ".")))
    if _this_dir not in sys.path:
        sys.path.insert(0, _this_dir)
    _BASE_DIR = os.path.dirname(_this_dir) if os.path.basename(_this_dir).lower() == "src" else _this_dir
    _RESOURCE_DIR = _BASE_DIR

MEMORY_FILE = os.path.join(_BASE_DIR, "memory.json")
TASKS_FILE = os.path.join(_BASE_DIR, "tasks.json")
SETTINGS_FILE = os.path.join(_BASE_DIR, "settings.json")


def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


history = []
running = False
state = {"text": "Stopped"}
ai_stats = {"calls": 0, "last": None, "ok": None}
last_turn = {"user": "", "reply": ""}
friend_mode = {"on": False, "chat_until": 0.0}
audio_meter = {"level": 0.0, "ts": 0.0, "speaking": False, "phase": "idle"}
tts_muted = {"on": False}
_session_start_ts = time.time()

# ---------- colours ----------
BG = "#040e1f"
PANEL = "#061529"
EDGE = "#18578a"
CYAN = "#27d3ff"
TEXT = "#cfeaff"
DIM = "#78a2c8"
GREEN = "#2de89d"


# ================= BACKEND (same as assistant_gui.py) =================
def load_memory():
    try:
        with open(MEMORY_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"facts": []}


def fix_memory(mem):
    mem.setdefault("facts", [])
    mem.setdefault("habits", {})
    mem.setdefault("corrections", [])
    mem.setdefault("last_chat", [])
    return mem


def save_memory(mem):
    with open(MEMORY_FILE, "w", encoding="utf-8") as f:
        json.dump(mem, f, ensure_ascii=False, indent=2)


memory = fix_memory(load_memory())
history = list(memory.get("last_chat", [])[-6:])
sem_mem = SemanticMemory(memory, save_memory)
offline_llm = OfflineLLM()
tts_stop = threading.Event()
_USER_DOCS_JARVIS = os.path.join(os.path.expanduser("~"), "Documents", "Jarvis")
_last_ext_win = {"title": "", "hwnd": 0}
adaptive_vad = AdaptiveVAD()
_barge_in_queue = queue.Queue()
tts_player = StreamingTTSPlayer()


def _get_listening_mode():
    st = load_json(SETTINGS_FILE, {})
    m = str(st.get("listening_mode") or ("friend" if friend_mode.get("on") else "wake_word")).strip().lower()
    return m if m in VALID_LISTENING_MODES else "wake_word"


def _set_listening_mode(new_mode):
    m = str(new_mode or "wake_word").strip().lower()
    if m not in VALID_LISTENING_MODES:
        m = "wake_word"
    st = load_json(SETTINGS_FILE, {})
    st["listening_mode"] = m
    save_json(SETTINGS_FILE, st)
    friend_mode["on"] = (m == "friend")
    friend_mode["chat_until"] = (time.time() + 60.0) if m == "friend" else 0.0
    if "root" in globals():
        root.after(0, _sync_friend_btn)
        if "hud_view" in globals():
            root.after(0, hud_view.refresh_dynamic)
    return m


def _cycle_listening_mode():
    cur = _get_listening_mode()
    nxt = VALID_LISTENING_MODES[(VALID_LISTENING_MODES.index(cur) + 1) % len(VALID_LISTENING_MODES)]
    _set_listening_mode(nxt)
    lbl = {"wake_word": "WAKE WORD ('Jarvis...')", "friend": "FRIEND (Hands-Free)", "ptt": f"PUSH-TO-TALK ({ptt_monitor.hotkey_label()})"}[nxt]
    log(f"Voice Mode: Switched to {lbl}.")


def _get_ptt_hotkey():
    return str(load_json(SETTINGS_FILE, {}).get("ptt_hotkey") or "ctrl_shift_space")


def _cycle_ptt_hotkey():
    keys = list(PTT_HOTKEY_PRESETS.keys())
    cur = _get_ptt_hotkey()
    nxt = keys[(keys.index(cur) + 1) % len(keys)] if cur in keys else keys[0]
    st = load_json(SETTINGS_FILE, {})
    st["ptt_hotkey"] = nxt
    save_json(SETTINGS_FILE, st)
    log(f"PTT Hotkey: Set global hold-to-speak key to {PTT_HOTKEY_PRESETS[nxt]['label']}.")
    if "hud_view" in globals():
        root.after(0, hud_view.refresh_dynamic)


def _is_barge_in_enabled():
    st = load_json(SETTINGS_FILE, {})
    return bool(st.get("barge_in", True))


def _toggle_barge_in():
    st = load_json(SETTINGS_FILE, {})
    nxt = not bool(st.get("barge_in", True))
    st["barge_in"] = nxt
    save_json(SETTINGS_FILE, st)
    log(f"Voice: Echo-gated barge-in {'ENABLED' if nxt else 'DISABLED'}.")
    if "hud_view" in globals():
        root.after(0, hud_view.refresh_dynamic)


ptt_monitor = PushToTalkMonitor(
    get_preset_fn=_get_ptt_hotkey,
    on_press=lambda: stop_speaking() if audio_meter.get("speaking") else None,
)

audit_logger = AuditLogger(_BASE_DIR)
undo_mgr = UndoManager(_BASE_DIR, audit_fn=lambda et, det: audit_logger.log_event(et, details=det))
privacy_ctrl = PrivacyController(
    get_settings_fn=lambda: load_json(SETTINGS_FILE, {}),
    save_settings_fn=lambda st: save_json(SETTINGS_FILE, st),
    audit_fn=lambda et, det: audit_logger.log_event(et, details=det, route=det.get("route", "system") if isinstance(det, dict) else "system"),
)
model_router = ModelRouter(
    get_settings_fn=lambda: load_json(SETTINGS_FILE, {}),
    save_settings_fn=lambda st: save_json(SETTINGS_FILE, st),
    privacy_ctrl=privacy_ctrl,
    offline_llm=offline_llm,
    audit_logger=audit_logger,
)
project_notes = ProjectMemoryNotes(_BASE_DIR)
project_vault = ProjectVault(_BASE_DIR)
permission_policy = PermissionPolicy(
    _BASE_DIR,
    extra_read_roots=[
        _USER_DOCS_JARVIS,
        os.path.join(os.path.expanduser("~"), "Desktop"),
        os.path.join(os.path.expanduser("~"), "Documents"),
        os.path.join(os.path.expanduser("~"), "Downloads"),
    ],
    extra_write_roots=[_USER_DOCS_JARVIS],
    get_settings_fn=lambda: load_json(SETTINGS_FILE, {}),
    save_settings_fn=lambda st: save_json(SETTINGS_FILE, st),
    is_vault_path_fn=lambda p: bool(project_vault.is_protected_path(p)),
    is_sensitive_path_fn=is_sensitive_path,
)
approval_gate = ApprovalGate(
    is_auto_approve_fn=lambda: bool(load_json(SETTINGS_FILE, {}).get("auto_approve", False)),
    on_change=lambda: root.after(0, hud_view.refresh_dynamic) if "root" in globals() and "hud_view" in globals() else None,
    audit_fn=lambda et, det: audit_logger.log_event(et, details=det),
)
_interaction_mode = threading.local()
live_planner = LivePlanner(
    on_change=lambda: root.after(0, hud_view.refresh_dynamic) if "root" in globals() and "hud_view" in globals() else None,
)


def _on_job_complete(job_info):
    status = job_info.get("status", "completed")
    lbl = job_info.get("label", "Background job")
    if status == "failed" and job_info.get("error"):
        log(f"Jarvis Job Failed [{lbl}]: {job_info['error']}")
    elif status in ("done", "completed"):
        log(f"Jarvis Job Done [{lbl}] ({job_info.get('elapsed_s') or 0}s)")
    if "root" in globals() and "hud_view" in globals():
        root.after(0, hud_view.refresh_dynamic)


job_runner = BackgroundJobRunner(max_workers=4, on_complete=_on_job_complete, audit_logger=audit_logger)
calendar_mgr = UnifiedCalendarManager(_BASE_DIR, undo_mgr=undo_mgr, ics_fn=lambda off: calendar_events(off))
wa_driver = WhatsAppWebDriver()

# One-time safe cleanup if existing memory.json has duplicate facts or noisy STT habits
if len(memory.get("facts", [])) != len(sem_mem.mem.get("semantic", [])) or any(is_noisy_habit(k) for k in memory.get("habits", {})):
    sem_mem.cleanup_duplicates(undo_mgr=undo_mgr, memory_file_path=MEMORY_FILE)


def _track_active_win():
    try:
        t = get_active_window_title()
        fg = get_foreground_hwnd()
        if t and "jarvis" not in t.lower():
            _last_ext_win["title"] = t
            if fg and fg != HUD.get("hwnd"):
                _last_ext_win["hwnd"] = fg
    except Exception:
        pass
    try:
        root.after(2000, _track_active_win)
    except Exception:
        pass


RAG_FOLDERS_FILE = os.path.join(_BASE_DIR, "rag_folders.json")
try:
    with open(RAG_FOLDERS_FILE, "r", encoding="utf-8") as _rf:
        _EXTRA_RAG_DIRS = [d for d in json.load(_rf) if isinstance(d, str)]
except Exception:
    _EXTRA_RAG_DIRS = []
rag = LocalRAG(
    os.path.join(_BASE_DIR, "rag_index.db"),
    [_USER_DOCS_JARVIS, _BASE_DIR] + _EXTRA_RAG_DIRS,
    exclude_fn=lambda p: bool(project_vault.is_protected_path(p)) or is_sensitive_path(p),
)
mcp_mgr = MCPManager(os.path.join(_BASE_DIR, "mcp_servers.json"))
routine_mgr = RoutineManager(os.path.join(_BASE_DIR, "routines.json"))
screen_recorder = ScreenRecorder()
clip_history = ClipboardHistory()
mobile_bridge = MobileBridge(
    os.path.join(os.path.expanduser("~"), "Downloads", "Jarvis Drops"),
    os.path.join(_USER_DOCS_JARVIS, "Mobile Captures"),
)


def log(text):
    text = fix_mojibake(text)
    audit_logger.log_event("hud_log", details={"message": str(text)[:1000]})

    def _add():
        tag = "you" if text.startswith("You:") else "jarvis"
        if "_live_cache" in globals() and text.startswith("Jarvis:"):
            _live_cache["last_reply"] = text[7:].strip()
        if "feed" in globals():
            feed.configure(state="normal")
            feed.insert(tk.END, time.strftime("%I:%M %p") + "  ", "time")
            feed.insert(tk.END, text + "\n\n", tag)
            feed.see(tk.END)
            feed.configure(state="disabled")
        refresh_info()
        if "dashboard" in globals() and dashboard.active_tab in ("Conversations", "AI Voice"):
            dashboard.refresh_active()
    if "root" in globals():
        root.after(0, _add)


def set_status(text):
    def _s():
        state["text"] = text
        if "hud_view" in globals():
            hud_view.set_status_text(text)
    if "root" in globals():
        root.after(0, _s)


# ================= SELF-LEARNING MEMORY =================
def track_habit(command):
    """Option 2: count which commands the user repeats (ignoring noisy STT fragments)."""
    key = re.sub(r"\s+", " ", command.strip().lower())
    if not is_noisy_habit(key):
        memory["habits"][key] = memory["habits"].get(key, 0) + 1
        if len(memory["habits"]) > 200:
            for k, _ in sorted(memory["habits"].items(), key=lambda kv: kv[1])[:50]:
                del memory["habits"][k]
        save_memory(memory)


def top_habits(n=5):
    items = [(k, v) for k, v in memory["habits"].items() if v >= 2]
    items.sort(key=lambda kv: kv[1], reverse=True)
    return [k for k, _ in items[:n]]


def add_correction(wrong, right):
    """Option 3: remember what the user corrected."""
    memory["corrections"].append({"wrong": wrong[:200], "right": right[:200]})
    memory["corrections"] = memory["corrections"][-20:]
    save_memory(memory)


def self_learn(user_text, reply_text):
    """Option 1: after a chat, quietly extract lasting facts about the user using Fast tier."""
    if len(user_text) < 12:
        return
    known = "; ".join(memory["facts"]) or "nothing"
    clean_user, _ = redact_secrets(user_text)
    prompt = ("From this message, extract ONLY lasting personal facts about the user (name, "
              "city, studies, preferences, likes, goals). Ignore commands and questions. "
              "Reply with a JSON list of short strings, or [] if there is nothing. "
              "Already known: " + known + "\n\nUser said: " + clean_user)
    try:
        text = None
        dec = model_router.select_route(task_kind="self_learn", text=clean_user)
        t0 = time.time()
        if dec["route"] == "cloud" and privacy_ctrl.can_use_cloud("self_learn") and os.getenv("GROQ_API_KEY"):
            safe_msgs, red_cnt = redact_messages([{"role": "user", "content": prompt}])
            privacy_ctrl.record_egress("Groq Cloud", "cloud", "self_learn", len(prompt.encode("utf-8")), red_cnt, False)
            resp = requests.post(
                "https://api.groq.com/openai/v1/chat/completions",
                headers={"Authorization": "Bearer " + str(os.getenv("GROQ_API_KEY"))},
                json={"model": dec["model"], "messages": safe_msgs},
                timeout=40,
            ).json()
            lat_ms = (time.time() - t0) * 1000
            model_router.record_call(dec["tier"], "cloud", dec["model"], lat_ms, usage=resp.get("usage"), purpose="self_learn")
            text = (resp.get("choices") or [{}])[0].get("message", {}).get("content", "")
        else:
            privacy_ctrl.record_egress("Ollama Local", "local", "self_learn", 0, 0, False)
            text = offline_llm.chat([{"role": "user", "content": prompt}])
            model_router.record_call("local", "local", dec.get("local_model") or "ollama", (time.time() - t0) * 1000, purpose="self_learn")
        if not text:
            return
        m = re.search(r"\[.*\]", text, flags=re.DOTALL)
        found = json.loads(m.group(0)) if m else []
        added = []
        for f in found[:3]:
            f = str(f).strip()
            if f and sem_mem.add(f, kind="fact"):
                added.append(f)
        if added:
            log("Learned: " + "; ".join(added))
            root.after(0, refresh_info)
    except Exception as e:
        log(f"Memory self_learn error: {e}")


_DETAILED_QUERY_RE = re.compile(
    r"\b(in detail|detailed|step by step|full code|complete code|deep dive|checklist|markdown|explain everything|write a full|compare)\b",
    re.I,
)


def _build_friend_system(query="", response_mode=None):
    facts = sem_mem.format_for_prompt(query, k=6)
    habits = ", ".join(top_habits()) or "none yet"
    fixes = " | ".join("not '" + c["wrong"] + "' but '" + c["right"] + "'"
                       for c in memory["corrections"][-5:]) or "none"
    now_str = datetime.datetime.now().strftime("%A %I:%M %p")
    mode = response_mode or getattr(_interaction_mode, "mode", "voice")
    wants_depth = bool(_DETAILED_QUERY_RE.search(query or ""))
    if mode == "text" or wants_depth:
        style_rule = (
            "Respond concisely for simple questions, and use clear, well-structured Markdown (headings, bullet steps, "
            "or fenced code blocks) with complete technical depth whenever asked about code, debugging, plans, or details."
        )
    else:
        style_rule = (
            "Keep spoken replies to 1 to 3 short, natural spoken sentences with no lists, no markdown, and no emoji. "
            "Only give code if he asks for code."
        )
    return ("You are Jarvis, Muhammad Ali's close, loyal friend (you can call him Ali naturally, not every sentence). "
            "Talk naturally: warm, genuine, relaxed, lightly witty, and supportive—never stiff or like a customer-service bot. "
            + style_rule + " Match his mood and tone. "
            "Current time: " + now_str + ". "
            "Relevant memories about Ali: " + facts + ". "
            "Things Ali often does: " + habits + ". "
            "Corrections Ali gave you earlier: " + fixes +
            (". Reply in " + user_lang["reply"] + "." if user_lang["reply"] != "English" else ""))


def ask_ai(question, task_kind="chat"):
    global history
    system = _build_friend_system(question)
    history.append({"role": "user", "content": question})
    history = history[-12:]
    messages = [{"role": "system", "content": system}] + history
    started = time.time()
    ai_stats["calls"] += 1
    dec = model_router.select_route(task_kind=task_kind, text=question)
    if dec["route"] == "cloud" and privacy_ctrl.can_use_cloud("chat") and os.getenv("GROQ_API_KEY"):
        safe_msgs, red_cnt = redact_messages(messages)
        privacy_ctrl.record_egress("Groq Cloud", "cloud", "chat", len(json.dumps(safe_msgs).encode("utf-8")), red_cnt, False)
        url = "https://api.groq.com/openai/v1/chat/completions"
        headers = {"Authorization": "Bearer " + str(os.getenv("GROQ_API_KEY"))}
        data = {"model": dec["model"], "temperature": 0.85, "messages": safe_msgs}
        try:
            resp = requests.post(url, headers=headers, json=data, timeout=60)
            result = resp.json()
            ai_stats["last"] = time.time() - started
            model_router.record_call(dec["tier"], "cloud", dec["model"], ai_stats["last"] * 1000, usage=result.get("usage"), purpose="chat")
            if "choices" in result:
                reply = result["choices"][0]["message"]["content"]
                history.append({"role": "assistant", "content": reply})
                memory["last_chat"] = history[-6:]
                save_memory(memory)
                ai_stats["ok"] = True
                return reply
        except Exception as e:
            ai_stats["last"] = time.time() - started
            model_router.record_call(dec["tier"], "cloud", dec["model"], ai_stats["last"] * 1000, purpose="chat", error=str(e))
            log(f"Groq request error: {e}")

    # Local fallback via Ollama (or strict Local-Only route)
    privacy_ctrl.record_egress("Ollama Local", "local", "chat", 0, 0, False)
    off = offline_llm.chat(messages)
    ai_stats["last"] = time.time() - started
    model_router.record_call("local", "local", dec.get("local_model") or "ollama", ai_stats["last"] * 1000, purpose="chat", error="" if off else "ollama_unavailable")
    if off:
        history.append({"role": "assistant", "content": off})
        memory["last_chat"] = history[-6:]
        save_memory(memory)
        ai_stats["ok"] = True
        return off
    ai_stats["ok"] = False
    return "Sorry Ali, I couldn't connect right now and no offline Ollama model is running."


def wiki_summary(topic):
    try:
        import wikipedia
        wikipedia.set_lang("en")
        return wikipedia.summary(topic, sentences=2, auto_suggest=True)
    except Exception:
        return None


def play_on_youtube(query):
    try:
        import pywhatkit
        pywhatkit.playonyt(query)
    except Exception:
        webbrowser.open("https://www.youtube.com/results?search_query=" + urllib.parse.quote(query))


def web_search_results(query, n=5):
    """Return a list of (title, snippet) from the web. Tries DuckDuckGo, then Google."""
    if not privacy_ctrl.can_use_cloud("web_search"):
        return []
    safe_q, red_cnt = redact_secrets(query)
    privacy_ctrl.record_egress("Web Search", "cloud", "web_search", len(safe_q.encode("utf-8")), red_cnt, False)
    results = []
    try:
        import importlib

        try:
            ddgs_module = importlib.import_module("ddgs")
        except ImportError:
            ddgs_module = importlib.import_module("duckduckgo_search")
        DDGS = getattr(ddgs_module, "DDGS")
        for r in DDGS().text(safe_q, max_results=n):
            results.append((r.get("title", ""), r.get("body", "")))
    except Exception as e:
        log(f"DDG search error: {e}")
    if not results:
        try:
            from googlesearch import search
            for r in search(safe_q, num_results=n, advanced=True):
                results.append((r.title, r.description))
        except Exception as e:
            log(f"Google search error: {e}")
    return [x for x in results if x[0] or x[1]]


def web_research(query):
    """Search the web, then ask the AI to answer from the results."""
    found = web_search_results(query)
    if not found:
        return None
    text = "\n".join("- " + t + ": " + b for t, b in found)
    prompt = ("Using ONLY these web search results, answer the question in one or two short "
              "sentences. If the results do not contain the answer, say so.\n\n"
              "Question: " + query + "\n\nResults:\n" + text)
    return ask_ai(prompt)


def is_unsure(reply):
    low = reply.lower()
    phrases = ("i don't know", "i do not know", "i'm not sure", "i am not sure", "not sure",
               "i don't have", "i do not have", "no information", "cannot find", "can't find",
               "don't have access", "as of my", "knowledge cutoff", "unable to", "sorry, the ai")
    return any(p in low for p in phrases)


def _is_factual_query(text):
    t = (text or "").strip().lower()
    if t.endswith("?"):
        return True
    return bool(re.search(
        r"\b(who is|who was|what is|what are|when did|when was|where is|which|how many|how much|"
        r"price of|weather|news|score|define|meaning of|president|capital|latest|current)\b", t
    ))


def stop_speaking():
    """Immediately stop ongoing edge-tts / MCI audio playback."""
    tts_stop.set()
    try:
        mci = ctypes.windll.winmm.mciSendStringW
        mci("stop jarvis_tts", None, 0, None)
        mci("close jarvis_tts", None, 0, None)
    except Exception as exc:
        print(f"stop_speaking MCI warning: {exc}")


_speak_lock = threading.Lock()
_worker_thread = None
_voice_turn_ctrl = VoiceTurnController(on_cancel_callback=stop_speaking)


def answer_with_research(command, speak):
    """Ask the AI first; only search the web if it is unsure on a factual question."""
    reply = ask_ai(command)
    if is_unsure(reply) and _is_factual_query(command):
        activate("Research Agent", 10)
        speak("Hold on, let me check Google for that.")
        answer = web_research(command)
        if answer:
            speak(answer)
        else:
            speak("I couldn't pull the answer directly, so I opened Google for you.")
            webbrowser.open("https://www.google.com/search?q=" + urllib.parse.quote(command))
    else:
        speak(reply)


def _reload_state_after_undo(restored_paths):
    """Reload in-memory state globals if UndoManager restored JSON state files."""
    global memory, history, sem_mem, tasks, reminders
    norm_set = {os.path.normcase(os.path.abspath(p)) for p in (restored_paths or [])}
    if os.path.normcase(os.path.abspath(MEMORY_FILE)) in norm_set:
        memory = fix_memory(load_memory())
        history = list(memory.get("last_chat", [])[-6:])
        sem_mem = SemanticMemory(memory, save_memory)
    if os.path.normcase(os.path.abspath(TASKS_FILE)) in norm_set:
        tasks[:] = load_tasks()
        root.after(0, refresh_tasks)
    if os.path.normcase(os.path.abspath(REMINDERS_FILE)) in norm_set:
        reminders[:] = load_json(REMINDERS_FILE, [])
    root.after(0, refresh_info)
    if "dashboard" in globals() and dashboard.active_tab != "Command Center":
        root.after(0, dashboard.refresh_active)


def _build_agent_ctx(speak):
    def _clear_tasks():
        tasks.clear()
        save_tasks()
        root.after(0, refresh_tasks)

    def _clear_reminders():
        reminders.clear()
        save_json(REMINDERS_FILE, reminders)
        root.after(0, refresh_info)

    def _run_feat(cmd):
        fixed = fix_command(cmd)
        return bool(smart_features(fixed, speak) or run_features(fixed, speak) or extra_features(fixed, speak))

    return {
        "tasks": tasks,
        "tasks_file": TASKS_FILE,
        "add_task": add_task,
        "finish_task": finish_task,
        "clear_tasks": _clear_tasks,
        "reminders": reminders,
        "reminders_file": REMINDERS_FILE,
        "add_reminder": add_reminder,
        "parse_when": parse_when,
        "when_words": when_words,
        "clear_reminders": _clear_reminders,
        "open_url": webbrowser.open,
        "open_folder": open_folder,
        "launch_app": launch_app,
        "close_app": close_app,
        "ask_confirm": ask_confirm,
        "ask_confirm_sync": ask_confirm_sync,
        "press_key": press_key,
        "set_brightness": set_brightness,
        "take_screenshot": take_screenshot,
        "get_weather": get_weather,
        "now_time": lambda: datetime.datetime.now().strftime("%I:%M %p"),
        "play_on_youtube": play_on_youtube,
        "wiki_summary": wiki_summary,
        "web_research": web_research,
        "describe_screen": describe_screen,
        "click_on": click_on,
        "type_text": type_text,
        "hotkey": hotkey,
        "scroll": scroll,
        "rag": rag,
        "sem_mem": sem_mem,
        "mcp": mcp_mgr,
        "permission_policy": permission_policy,
        "undo_mgr": undo_mgr,
        "privacy_ctrl": privacy_ctrl,
        "audit_logger": audit_logger,
        "model_router": model_router,
        "safety_policy": safety_policy,
        "orchestrator": subagent_orchestrator,
        "project_notes": project_notes,
        "planner": live_planner,
        "job_runner": job_runner,
        "calendar_mgr": calendar_mgr,
        "wa_driver": wa_driver,
        "run_system_scan_fn": _run_system_scan_sync,
        "reload_state_fn": _reload_state_after_undo,
        "active_window": _last_ext_win["title"],
        "project_dir": _BASE_DIR,
        "exclude_fn": lambda p: bool(project_vault.is_protected_path(p)) or is_sensitive_path(p),
        "session_manager": _get_biometric_session_mgr(),
        "get_session_token": _get_biometric_session_token,
        "enforce_biometric_session": _face_lock_enabled(),
        "run_feature_cmd": _run_feat,
        "speak": speak,
        "log": log,
    }


def answer_with_agent(command, speak, tracker=None):
    """Run tool-calling + deep dev context + hybrid RAG + MCP + adaptive voice/text output."""
    global history
    tts_stop.clear()
    activate("Research Agent", 8)
    win_hint = _last_ext_win["title"] or "Desktop"
    resp_mode = getattr(_interaction_mode, "mode", "voice")
    dev_ctx = {}
    try:
        dev_ctx = gather_dev_context(
            command,
            active_title=win_hint,
            project_dir=_BASE_DIR,
            rag=rag,
            project_notes=project_notes,
            include_uia=(resp_mode == "text" or "code" in command or "error" in command or "editor" in command),
            rag_k=3,
        )
    except Exception as exc:
        log(f"Dev context error: {exc}")
    ctx_block = dev_ctx.get("prompt_block") or ""
    profile_block = f"\nOwner Profile:\n{owner_profile_md}\n" if owner_profile_md else ""
    compacted_hist, _comp_state, _did_compact = session_compactor.compact(history)
    system = _build_friend_system(command, response_mode=resp_mode) + profile_block + (
        f" Currently open/recent window on Ali's laptop: '{win_hint}'. "
        + (f"\nWorkspace & Context:\n{ctx_block}\n" if ctx_block else "") +
        "You have tools for tasks, reminders, apps, creating folders/files, finding files anywhere on the laptop, "
        "workspace_command (allowlisted git/test/py_compile inside workspace), manage_calendar (Google/Outlook/Local), "
        "background_jobs, delegate_subagent (researcher/coder/reviewer), installing packages/apps (asks confirmation), "
        "research_in_app, screen_computer_use, local documents RAG, memory, undo_last_action, and web search. "
        "Jarvis ALREADY has built-in Face-Only security lock (commands: 'enroll my face', 'face login on', 'lock jarvis', 'unlock jarvis')—never suggest a PIN or password. "
        "Use tools proactively whenever helpful, then reply naturally."
    )
    from core.latency_telemetry import TurnLatencyTracker

    owns_tracker = tracker is None
    if tracker is None:
        tracker = TurnLatencyTracker()
    ctx = _build_agent_ctx(speak)
    ctx["latency_tracker"] = tracker
    turn_id = _voice_turn_ctrl.begin_turn()
    live_planner.begin_plan(command[:48])
    plan_step_id = live_planner.start_step("Reasoning & executing tools")
    started = time.time()
    ai_stats["calls"] += 1
    reply = None

    def _speak_timed(text):
        with tracker.stage("tts"):
            speak(text)

    try:
        reply = run_tool_agent(
            command,
            system,
            compacted_hist[-6:],
            MODEL,
            os.getenv("GROQ_API_KEY"),
            ctx,
            offline_llm=offline_llm,
            on_sentence=(lambda s, tid=turn_id: None if _voice_turn_ctrl.is_stale(tid) else _speak_timed(s)) if resp_mode == "voice" else None,
            stop_check=lambda tid=turn_id: tts_stop.is_set() or _voice_turn_ctrl.is_stale(tid),
        )
    except Exception as exc:
        log(f"Agent turn error: {exc}")
        reply = None
    finally:
        ai_stats["last"] = time.time() - started
    if _voice_turn_ctrl.is_stale(turn_id):
        live_planner.finish_step(plan_step_id, ok=False, note="superseded")
        if owns_tracker:
            tracker.emit(log_fn=log, log_path=os.path.join(_BASE_DIR, "logs", "voice_latency.jsonl"))
        return
    if reply:
        live_planner.finish_step(plan_step_id, ok=True, note="completed")
        if resp_mode != "voice":
            _speak_timed(reply)
        history.append({"role": "user", "content": command})
        history.append({"role": "assistant", "content": reply})
        history = history[-12:]
        memory["last_chat"] = history[-6:]
        save_memory(memory)
        ai_stats["ok"] = True
    else:
        live_planner.finish_step(plan_step_id, ok=False, note="no response")
        ai_stats["ok"] = False
        _speak_timed("Sorry Ali, I couldn't get a response right now.")
    if owns_tracker:
        tracker.emit(log_fn=log, log_path=os.path.join(_BASE_DIR, "logs", "voice_latency.jsonl"))


def load_tasks():
    try:
        with open(TASKS_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return []


def save_tasks():
    with open(TASKS_FILE, "w", encoding="utf-8") as f:
        json.dump(tasks, f, ensure_ascii=False, indent=2)


tasks = load_tasks()


def _parse_task_meta(raw):
    txt = (raw or "").strip()
    priority = "normal"
    if re.search(r"\b(high priority|urgent)\b|!high\b", txt, re.I):
        priority = "high"
        txt = re.sub(r"\b(high priority|urgent)\b|!high\b", "", txt, flags=re.I)
    elif re.search(r"\blow priority\b|!low\b", txt, re.I):
        priority = "low"
        txt = re.sub(r"\blow priority\b|!low\b", "", txt, flags=re.I)
    repeat = None
    if re.search(r"\b(every day|daily)\b", txt, re.I):
        repeat = "daily"
        txt = re.sub(r"\b(every day|daily)\b", "", txt, flags=re.I)
    elif re.search(r"\b(every week|weekly)\b", txt, re.I):
        repeat = "weekly"
        txt = re.sub(r"\b(every week|weekly)\b", "", txt, flags=re.I)
    due = None
    if re.search(r"\bdue today\b", txt, re.I):
        due = datetime.date.today().isoformat()
        txt = re.sub(r"\bdue today\b", "", txt, flags=re.I)
    elif re.search(r"\bdue tomorrow\b", txt, re.I):
        due = (datetime.date.today() + datetime.timedelta(days=1)).isoformat()
        txt = re.sub(r"\bdue tomorrow\b", "", txt, flags=re.I)
    else:
        m = re.search(r"\bdue\s+(\d{4}-\d{2}-\d{2})\b", txt, re.I)
        if m:
            due = m.group(1)
            txt = (txt[:m.start()] + txt[m.end():])
    clean = re.sub(r"\s+", " ", txt).strip(" ,:-")
    return clean or raw.strip(), priority, due, repeat


def add_task(text):
    clean, priority, due, repeat = _parse_task_meta(text)
    item = {"text": clean, "done": False, "time": time.strftime("%I:%M %p"), "priority": priority}
    if due:
        item["due"] = due
    if repeat:
        item["repeat"] = repeat
    tasks.append(item)
    save_tasks()
    root.after(0, refresh_tasks)


def finish_task(text):
    for t in tasks:
        if not t["done"] and text and text in t["text"].lower():
            t["done"] = True
            rep = t.get("repeat")
            if rep in ("daily", "weekly"):
                days = 1 if rep == "daily" else 7
                base = datetime.date.today()
                if t.get("due"):
                    try:
                        base = datetime.date.fromisoformat(t["due"])
                    except Exception:
                        pass
                tasks.append({
                    "text": t["text"],
                    "done": False,
                    "time": t.get("time", time.strftime("%I:%M %p")),
                    "priority": t.get("priority", "normal"),
                    "due": (base + datetime.timedelta(days=days)).isoformat(),
                    "repeat": rep,
                })
            save_tasks()
            root.after(0, refresh_tasks)
            return t["text"]
    return None


def open_app(name):
    apps = {"notepad": "notepad", "calculator": "calc", "paint": "mspaint",
            "command prompt": "cmd", "explorer": "explorer", "task manager": "taskmgr"}
    for key, cmd in apps.items():
        if key in name:
            try:
                subprocess.Popen(cmd, shell=True)
                return key
            except Exception:
                return None
    return None


def press_key(key):
    try:
        import pyautogui
        pyautogui.press(key)
        return True
    except Exception as e:
        print("pyautogui error:", e)
        return False


def take_screenshot():
    try:
        import pyautogui
        folder = os.path.join(os.path.expanduser("~"), "Pictures")
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, "jarvis_" + time.strftime("%Y%m%d_%H%M%S") + ".png")
        pyautogui.screenshot(path)
        return path
    except Exception as e:
        print("screenshot error:", e)
        return None


def get_weather():
    """Weather for the user's city, no API key needed (wttr.in); blocked in Local-Only mode."""
    if not privacy_ctrl.can_use_cloud("weather"):
        return None
    try:
        privacy_ctrl.record_egress("wttr.in", "cloud", "weather", 0, 0, False)
        r = requests.get("https://wttr.in/?format=j1", timeout=10).json()
        cur = r["current_condition"][0]
        area = r["nearest_area"][0]
        city = area["areaName"][0]["value"]
        country = area["country"][0]["value"]
        return {"city": city + ", " + country, "temp": cur["temp_C"],
                "desc": cur["weatherDesc"][0]["value"]}
    except Exception:
        return None


# ================= LAPTOP CONTROL =================
APP_MAP = {
    "chrome": "chrome", "google chrome": "chrome", "edge": "msedge", "firefox": "firefox",
    "notepad": "notepad", "calculator": "calc", "paint": "mspaint", "word": "winword",
    "excel": "excel", "powerpoint": "powerpnt", "command prompt": "cmd", "cmd": "cmd",
    "explorer": "explorer", "file explorer": "explorer", "task manager": "taskmgr",
    "settings": "ms-settings:", "vs code": "code", "visual studio code": "code",
    "spotify": "spotify", "camera": "microsoft.windows.camera:",
    "snipping tool": "snippingtool",
}
PROCESS_MAP = {"chrome": "chrome.exe", "edge": "msedge.exe", "firefox": "firefox.exe",
               "notepad": "notepad.exe", "calculator": "CalculatorApp.exe", "paint": "mspaint.exe",
               "word": "WINWORD.EXE", "excel": "EXCEL.EXE", "powerpoint": "POWERPNT.EXE",
               "spotify": "Spotify.exe", "vs code": "Code.exe", "whatsapp": "WhatsApp.exe"}
SAFE_FOLDERS = {"downloads": "Downloads", "documents": "Documents", "desktop": "Desktop",
                "pictures": "Pictures", "music": "Music", "videos": "Videos"}


def ask_confirm(label, action, speak, category="general", timeout_s=45.0):
    return approval_gate.enqueue(label, action=action, category=category, speak_fn=speak, timeout_s=timeout_s, wait=False)


def ask_confirm_sync(label, category="general", action=None, timeout_s=45.0):
    sp = speak_queue.append if running else None
    return approval_gate.enqueue(label, action=action, category=category, speak_fn=sp, timeout_s=timeout_s, wait=True)


WEB_FALLBACK = {"whatsapp": "https://web.whatsapp.com", "spotify": "https://open.spotify.com",
                "gmail": "https://mail.google.com", "email": "https://mail.google.com",
                "camera": None, "settings": None}


def open_email_page():
    """Bring an open Gmail/Email browser window to front, or open Gmail in the browser."""
    try:
        import pygetwindow as gw
        for win in gw.getAllWindows():
            title = (win.title or "").lower()
            if any(k in title for k in ("gmail", "mail.google", "outlook", "- mail", "inbox (")):
                if getattr(win, "isMinimized", False):
                    win.restore()
                win.activate()
                set_ctx("browser")
                return "existing"
    except Exception:
        pass
    webbrowser.open("https://mail.google.com")
    set_ctx("browser")
    return "opened"


def launch_app(name):
    alias_name, alias_score = resolve_alias(name)
    if alias_score >= 0.78 and alias_name:
        name = alias_name
    if "whatsapp" in name:
        webbrowser.open("https://web.whatsapp.com")
        set_ctx("whatsapp")
        return "WhatsApp Web"
    if "gmail" in name or name.strip() in ("email", "my email", "email page", "email tab", "mail"):
        open_email_page()
        return "Email page"
    for key in sorted(APP_MAP, key=len, reverse=True):
        if key in name:
            target = APP_MAP[key]
            try:
                if target == "chrome" and CHROME_EXE:
                    subprocess.Popen([CHROME_EXE], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                elif target.endswith(":"):
                    os.startfile(target)
                else:
                    subprocess.Popen('start "" "' + target + '"', shell=True)
                set_ctx(CTX_KEYS.get(key))
                return key
            except Exception as e:
                print("launch error:", e)
                web = WEB_FALLBACK.get(key)
                if web:
                    webbrowser.open(web)  # the desktop app is not installed: use the web version
                    set_ctx("browser")
                    return key + " in the browser"
                return None
    # unknown app: try the Windows start menu name
    try:
        subprocess.Popen('start "" "' + name.strip() + '"', shell=True)
        return name.strip()
    except Exception:
        return None


def close_app(name):
    for key in sorted(PROCESS_MAP, key=len, reverse=True):
        if key in name:
            subprocess.Popen("taskkill /IM " + PROCESS_MAP[key] + " /F", shell=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return key
    return None


def type_text(text):
    try:
        ensure_app_focus()
        import pyautogui
        pyautogui.write(text, interval=0.03)
        return True
    except Exception as e:
        print("type error:", e)
        return False


def hotkey(*keys):
    try:
        ensure_app_focus()
        import pyautogui
        pyautogui.hotkey(*keys)
        return True
    except Exception as e:
        print("hotkey error:", e)
        return False


def scroll(amount):
    try:
        ensure_app_focus()
        import pyautogui
        pyautogui.scroll(amount)
        return True
    except Exception:
        return False


def set_brightness(delta):
    try:
        import screen_brightness_control as sbc
        cur = sbc.get_brightness()[0]
        sbc.set_brightness(max(0, min(100, cur + delta)))
        return True
    except Exception as e:
        print("brightness error:", e)
        return False


def open_folder(name):
    for key, folder in SAFE_FOLDERS.items():
        if key in name:
            os.startfile(os.path.join(os.path.expanduser("~"), folder))
            set_ctx("explorer")
            return key
    return None


def control_laptop(command, speak):
    """Voice control for the whole laptop. Returns True if the command was handled."""
    c = command

    # --- yes / no for FIFO approval queue ---
    if c in ("yes", "yes confirm", "confirm", "do it"):
        head = approval_gate.peek()
        if head:
            res = approval_gate.resolve(True)
            if res:
                activate("System Agent", 4)
                speak("Okay, approved: " + res["label"])
        else:
            speak("There is nothing waiting for confirmation")
        return True
    if c in ("no", "cancel", "never mind", "no cancel", "decline"):
        res = approval_gate.resolve(False)
        speak("Okay, cancelled: " + res["label"] if res else "There is nothing waiting for confirmation")
        return True

    if re.match(r"^(?:rollback|undo (?:last )?(?:jarvis )?(?:action|change|file|organize|wipe|memory)|restore (?:last )?(?:backup|snapshot))$", c):
        res = undo_mgr.undo_last()
        if res.get("ok"):
            _reload_state_after_undo(res.get("restored_paths") or [])
        speak(res.get("message") or "Nothing to undo.")
        return True

    # --- dangerous: always ask first ---
    if "shut down" in c or "shutdown" in c or "turn off the computer" in c:
        ask_confirm("shut down the laptop",
                    lambda: subprocess.Popen("shutdown /s /t 10", shell=True), speak, category="system_power")
        return True
    if "restart" in c and ("computer" in c or "laptop" in c or "pc" in c or c == "restart"):
        ask_confirm("restart the laptop",
                    lambda: subprocess.Popen("shutdown /r /t 10", shell=True), speak, category="system_power")
        return True
    if re.search(r"\b(sleep|hibernate)\b.*\b(laptop|computer|pc|system|windows)\b|\bput (?:the )?(?:laptop|computer|pc) to sleep\b", c):
        ask_confirm("put the laptop to sleep",
                    lambda: subprocess.Popen("rundll32.exe powrprof.dll,SetSuspendState 0,1,0", shell=True), speak, category="system_power")
        return True
    if "sign out" in c or "log off" in c:
        ask_confirm("sign out", lambda: subprocess.Popen("shutdown /l", shell=True), speak, category="system_power")
        return True
    m = re.match(r"^(?:set|change)\s+(?:my\s+)?volume\s+(?:to|on|at)?\s*(\d{1,3})\s*(?:%|percent)?$", c)
    if m:
        ok, pct = set_volume_percent(int(m.group(1)))
        activate("System Agent", 3)
        speak(f"Volume set to {pct} percent." if ok else "Could not set exact volume.")
        return True
    m = re.match(r"^(?:set|change)\s+(?:my\s+)?brightness\s+(?:to|on|at)?\s*(\d{1,3})\s*(?:%|percent)?$", c)
    if m:
        ok, pct = set_brightness_percent(int(m.group(1)))
        activate("System Agent", 3)
        speak(f"Brightness set to {pct} percent." if ok else "Brightness control is not available.")
        return True
    if re.search(r"\b(pc health|system health|system status|laptop health|wifi status|wi-fi status|cpu and ram)\b", c) or c == "/health":
        activate("System Agent", 4)
        speak(format_pc_health())
        return True
    if re.search(r"\b(start|begin)\b.*\bscreen ?record(?:ing)?\b", c) or c == "/record":
        ok, res = screen_recorder.start()
        activate("System Agent", 5)
        speak("Screen recording started." if ok else res)
        return True
    if re.search(r"\b(stop|end|save)\b.*\bscreen ?record(?:ing)?\b", c):
        ok, res = screen_recorder.stop()
        activate("System Agent", 5)
        speak(f"Screen recording saved to {os.path.basename(res)}." if ok else res)
        return True
    if c in ("clipboard history", "show clipboard history", "my clipboard"):
        items = clip_history.list_items(5)
        if not items:
            speak("Your clipboard history is empty so far.")
        else:
            for idx, it in enumerate(items, 1):
                log(f"Clip {idx} ({it['time']}): {it['text'][:120]}")
            speak("Latest clipboard item: " + items[0]["text"][:100])
        return True
    m = re.match(r"^(?:copy|paste|restore)\s+clipboard\s+(?:item\s+)?(\d+)$", c)
    if m:
        txt = clip_history.copy_index(int(m.group(1)) - 1)
        speak("Copied that clipboard item." if txt else "Clipboard item not found.")
        return True
    m = re.match(r"^(?:find|locate)\s+(?:the\s+)?(?:file|folder)\s+(.+)$", c) or (
        re.match(r"^/find\s+(.+)$", c)
    )
    if m:
        q = m.group(1).strip()
        hits = find_on_laptop(
            q,
            project_dir=_BASE_DIR,
            max_results=3,
            exclude_fn=lambda p: bool(project_vault.is_protected_path(p)) or is_sensitive_path(p),
            permission_policy=permission_policy,
        )
        if not hits:
            speak(f"Could not find anything matching {q} in permitted folders.")
        else:
            for h in hits:
                log("Found: " + h["path"])
            try:
                os.startfile(hits[0]["path"])
            except OSError:
                pass
            speak(f"Found {hits[0]['name']} and opened it.")
        return True
    m = re.match(r"^organize\s+(?:my\s+)?(downloads|desktop|documents)$", c)
    if m:
        folder_name = m.group(1).capitalize()
        target_dir = os.path.join(os.path.expanduser("~"), folder_name)
        ask_confirm(
            f"organize files in {folder_name}",
            lambda td=target_dir: speak(organize_folder(td, undo_mgr=undo_mgr)[1]),
            speak,
            category="file_overwrite",
        )
        return True
    if c.startswith(("close ", "quit ", "kill ")):
        name = re.sub(r"^(close|quit|kill)\s+(the\s+)?", "", c).strip()
        if name in ("it", "this", "window", "tab") or name.startswith(("this ", "window", "tab")):
            ask_confirm("close this window", lambda: hotkey("alt", "f4"), speak, category="app_control")
            return True
        for key in PROCESS_MAP:
            if key in name:
                ask_confirm("close " + key, lambda k=name: close_app(k), speak, category="app_control")
                return True

    # --- safe commands ---
    if c.startswith(("open ", "launch ", "start ")):
        name = re.sub(r"^(open|launch|start)\s+(the\s+)?", "", c).strip()
        if name in ("youtube", "google") or name.startswith(("youtube", "google")):
            return False
        folder = open_folder(name)
        if folder:
            activate("System Agent", 4)
            speak("Opening your " + folder + " folder")
            return True
        got = launch_app(name)
        activate("System Agent", 4)
        speak("Opening " + got if got else "Sorry, I could not open " + name)
        return True
    if is_explicit_dictation(c):
        text = re.sub(r"^(?:type\s+this|type\s+into|dictate|type\s+out|type\s+the\s+text)\b[:\s]*", "", c, flags=re.IGNORECASE).strip()
        if text:
            activate("System Agent", 4)
            speak("Typing" if type_text(text) else "Sorry, typing is not working. Is pyautogui installed?")
        else:
            speak("What would you like me to type?")
        return True
    if c in ("press enter", "enter"):
        hotkey("enter"); speak("Done"); return True
    if "select all" in c:
        hotkey("ctrl", "a"); speak("Selected all"); return True
    if c == "copy" or "copy this" in c:
        hotkey("ctrl", "c"); speak("Copied"); return True
    if c == "paste" or "paste it" in c:
        hotkey("ctrl", "v"); speak("Pasted"); return True
    if c == "undo":
        hotkey("ctrl", "z"); speak("Undone"); return True
    if c in ("save", "save this", "save it"):
        hotkey("ctrl", "s"); speak("Saved"); return True
    if "new tab" in c:
        hotkey("ctrl", "t"); speak("New tab"); return True
    if "next tab" in c:
        hotkey("ctrl", "tab"); speak("Next tab"); return True
    if "close tab" in c:
        hotkey("ctrl", "w"); speak("Tab closed"); return True
    if "switch window" in c or "next window" in c:
        hotkey("alt", "tab"); speak("Switched"); return True
    if "minimize" in c or "show desktop" in c:
        hotkey("win", "d"); speak("Showing the desktop"); return True
    if "maximize" in c:
        hotkey("win", "up"); speak("Maximized"); return True
    if "lock" in c and ("screen" in c or "laptop" in c or "computer" in c or c == "lock"):
        speak("Locking the screen")
        subprocess.Popen("rundll32.exe user32.dll,LockWorkStation", shell=True)
        return True
    if "scroll down" in c:
        scroll(-600); speak("Scrolling down"); return True
    if "scroll up" in c:
        scroll(600); speak("Scrolling up"); return True
    if "brightness up" in c or "increase brightness" in c:
        speak("Brightness increased" if set_brightness(20) else "Brightness control is not available. Install screen brightness control.")
        return True
    if "brightness down" in c or "decrease brightness" in c or "lower brightness" in c:
        speak("Brightness decreased" if set_brightness(-20) else "Brightness control is not available. Install screen brightness control.")
        return True
    if "play" in c and "pause" in c or c in ("pause", "pause it", "pause this", "pause music", "resume music", "play music"):
        press_key("playpause"); speak("Done"); return True
    if "next song" in c or "next track" in c:
        press_key("nexttrack"); speak("Next track"); return True
    if "previous song" in c or "previous track" in c:
        press_key("prevtrack"); speak("Previous track"); return True
    if "battery" in c:
        if any(w in c for w in ("phone", "mobile", "android")):
            if has_adb_device():
                ok, out = run_adb(["shell", "dumpsys", "battery"])
                lvl = re.search(r"level:\s*(\d+)", out or "")
                ac = re.search(r"AC powered:\s*true|USB powered:\s*true|Wireless powered:\s*true", out or "", re.I)
                if ok and lvl:
                    speak("Your phone battery is at " + lvl.group(1) + " percent" + (" and charging" if ac else ""))
                else:
                    speak("I could not read your phone battery via ADB.")
            else:
                speak("No Android phone is connected via ADB.")
            return True
        if psutil and psutil.sensors_battery():
            b = psutil.sensors_battery()
            speak("Battery is at " + str(int(b.percent)) + " percent" + (" and charging" if b.power_plugged else ""))
        else:
            speak("I could not read the battery")
        return True


# ================= EXTRA FEATURES: language, alarms, messages, screen, documents =================
REMINDERS_FILE = os.path.join(_BASE_DIR, "reminders.json")
CONTACTS_FILE = os.path.join(_BASE_DIR, "contacts.json")
COUNTRY_CODE = "+92"
VISION_MODEL = "meta-llama/llama-4-scout-17b-16e-instruct"
LANGS = {"english": ("en-IN", "English", "English"),
         "urdu": ("ur-PK", "Urdu", "Urdu in natural Urdu script (اردو)")}
user_lang = {"code": "en-IN", "mode": "English", "reply": "English"}
WAKE_WORDS = ("jarvis", "जार्विस", "जारविस", "जर्विस", "जार्वीस", "जारविश", "جارویس", "جاروس", "جارویز")
speak_queue = []
doc_ctx = {"text": "", "name": ""}


def norm_phone(p):
    d = re.sub(r"[^\d+]", "", str(p or ""))
    if d.startswith("+"):
        return d
    if d.startswith("00"):
        return "+" + d[2:]
    if d.startswith("0"):
        return COUNTRY_CODE + d[1:]
    if d.startswith(COUNTRY_CODE.lstrip("+")) and len(d) >= 11:
        return "+" + d
    return COUNTRY_CODE + d


reminders = load_json(REMINDERS_FILE, [])
for _r in reminders:
    if _r.get("repeat"):
        while _r.get("when", 0) <= time.time():
            _r["when"] = _r.get("when", time.time()) + 86400
reminders = [r for r in reminders if r.get("when", 0) > time.time()]
_raw_contacts = load_json(CONTACTS_FILE, {})
contacts = normalize_contacts_dict(_raw_contacts, norm_phone_fn=norm_phone)


def groq_chat(messages, model=None, timeout=60, task_kind="chat"):
    """One plain AI call routed by tier; respects privacy scrubber & Local-Only mode."""
    ai_stats["calls"] += 1
    started = time.time()
    prompt_preview = " ".join(str(m.get("content", "")) for m in (messages or []) if isinstance(m.get("content"), str))[:300]
    has_img = any(isinstance(m.get("content"), list) for m in (messages or []))
    dec = model_router.select_route(task_kind=task_kind, text=prompt_preview, has_image=has_img)
    chosen_model = model or dec["model"]
    if dec["route"] == "cloud" and privacy_ctrl.can_use_cloud(task_kind) and os.getenv("GROQ_API_KEY"):
        safe_msgs, red_cnt = redact_messages(messages)
        privacy_ctrl.record_egress("Groq Cloud", "cloud", task_kind, len(json.dumps(safe_msgs).encode("utf-8")), red_cnt, False)
        try:
            resp = requests.post(
                "https://api.groq.com/openai/v1/chat/completions",
                headers={"Authorization": "Bearer " + str(os.getenv("GROQ_API_KEY"))},
                json={"model": chosen_model, "messages": safe_msgs},
                timeout=timeout,
            ).json()
            ai_stats["last"] = time.time() - started
            model_router.record_call(dec["tier"], "cloud", chosen_model, ai_stats["last"] * 1000, usage=resp.get("usage"), purpose=task_kind)
            if "choices" in resp:
                ai_stats["ok"] = True
                return resp["choices"][0]["message"]["content"].strip()
        except Exception as e:
            ai_stats["last"] = time.time() - started
            model_router.record_call(dec["tier"], "cloud", chosen_model, ai_stats["last"] * 1000, purpose=task_kind, error=str(e))
            log(f"groq_chat error: {e}")

    privacy_ctrl.record_egress("Ollama Local", "local", task_kind, 0, 0, False)
    off = offline_llm.chat(messages)
    ai_stats["last"] = time.time() - started
    ai_stats["ok"] = bool(off)
    model_router.record_call("local", "local", dec.get("local_model") or "ollama", ai_stats["last"] * 1000, purpose=task_kind, error="" if off else "ollama_unavailable")
    return off.strip() if off else None


def to_english(text):
    """Turn an Urdu voice command into a short English command via Fast tier."""
    out = groq_chat([{"role": "user", "content":
                      "Translate this voice command into one short, natural English voice command. "
                      "Keep app names, names of people and numbers. Output only the English text.\n\n" + text}],
                    task_kind="to_english")
    return out.strip(' "\n').lower() if out else text


# ---------- alarms, timers, reminders ----------
def parse_when(text):
    """Find 'in 10 minutes' or 'at 7:30 pm'. Returns (timestamp or None, text without the time part)."""
    m = re.search(r"\b(?:in|for|after)\s+(\d+|an?|one|half an?)\s*(seconds?|secs?|minutes?|mins?|hours?|hrs?)\b", text)
    if m:
        n = m.group(1)
        num = 0.5 if n.startswith("half") else (1 if n in ("a", "an", "one") else int(n))
        unit = m.group(2)
        secs = num * (1 if unit.startswith("s") else 3600 if unit.startswith("h") else 60)
        return time.time() + secs, (text[:m.start()] + " " + text[m.end():]).strip()
    m = re.search(r"\b(?:at|for)\s+(\d{1,2})(?::(\d{2}))?\s*(a\.?m\.?|p\.?m\.?)?", text)
    if m and (m.group(2) or m.group(3) or m.group(1)):
        hour, minute = int(m.group(1)), int(m.group(2) or 0)
        ap = (m.group(3) or "").replace(".", "")[:1]
        if hour > 23 or minute > 59:
            return None, text
        if ap == "p" and hour < 12:
            hour += 12
        elif ap == "a" and hour == 12:
            hour = 0
        hours = [hour] if (ap or hour > 12) else [hour % 12, hour % 12 + 12]
        now = datetime.datetime.now()
        options = []
        for h in hours:
            t = now.replace(hour=h, minute=minute, second=0, microsecond=0)
            if t <= now:
                t += datetime.timedelta(days=1)
            options.append(t)
        return min(options).timestamp(), (text[:m.start()] + " " + text[m.end():]).strip()
    return None, text


def add_reminder(ts, label, kind=None, repeat=False):
    item = {"when": ts, "text": label}
    if kind:
        item["kind"] = kind
    if repeat:
        item["repeat"] = True
    reminders.append(item)
    reminders.sort(key=lambda r: r["when"])
    save_json(REMINDERS_FILE, reminders)
    root.after(0, refresh_info)


def when_words(ts):
    secs = int(ts - time.time())
    if secs < 90:
        return "in " + str(max(secs, 1)) + " seconds"
    if secs < 3600:
        return "in " + str(round(secs / 60)) + " minutes"
    return "at " + time.strftime("%I:%M %p", time.localtime(ts))


def notify(text):
    log("Reminder: " + text)
    speak_queue.append("Reminder: " + text)

    def beep():
        try:
            import winsound
            for _ in range(4):
                winsound.Beep(1000, 300)
                time.sleep(0.1)
        except Exception:
            pass
    threading.Thread(target=beep, daemon=True).start()
    try:
        root.deiconify()
        root.lift()
        root.bell()
    except Exception:
        pass


def check_reminders():
    now = time.time()
    due = [r for r in reminders if r["when"] <= now]
    if due:
        for r in due:
            reminders.remove(r)
            if r.get("repeat"):
                nxt = r["when"]
                while nxt <= now:
                    nxt += 86400
                reminders.append(dict(r, when=nxt))
        reminders.sort(key=lambda r: r["when"])
        save_json(REMINDERS_FILE, reminders)
        for r in due:
            if r.get("kind") == "briefing":
                speak_queue.append(morning_briefing)
                log("Reminder: Morning briefing")
            else:
                notify(r["text"])
        refresh_info()
    root.after(1000, check_reminders)


# ---------- contacts, WhatsApp, email ----------
def find_contact(name):
    import difflib
    keys = list(contacts.keys())
    hit = difflib.get_close_matches(name.lower(), keys, 1, 0.7)
    if not hit:
        return (None, None)
    entry = contacts.get(hit[0])
    return (hit[0], entry) if isinstance(entry, dict) else (None, None)


def _save_contact_entry(name, phone="", email=""):
    key = (name or "").strip().lower()
    if not key:
        return
    entry = contacts.setdefault(key, {})
    if phone:
        entry["phone"] = norm_phone(phone)
    if email:
        entry["email"] = email.strip()
    save_json(CONTACTS_FILE, contacts)
    try:
        if "dashboard" in globals() and dashboard.active_tab == "Memory":
            root.after(0, dashboard.refresh_active)
    except Exception:
        pass


def _delete_contact_entry(name):
    key = (name or "").strip().lower()
    if key in contacts:
        del contacts[key]
        save_json(CONTACTS_FILE, contacts)


def do_whatsapp(phone, text):
    try:
        import pywhatkit
        pywhatkit.sendwhatmsg_instantly(phone, text, wait_time=20, tab_close=False)
        return "WhatsApp message sent"
    except Exception as e:
        print("whatsapp error:", e)
        return "Sorry, I could not send the WhatsApp message"


def _get_email_cfg():
    st = load_json(os.path.join(_BASE_DIR, "settings.json"), {})
    return get_email_config(st)


def do_email(to, subject, body, cc="", bcc="", reply_to="", in_reply_to="", attachments=None):
    ok, msg = send_email_smtp(
        to, subject, body, cfg=_get_email_cfg(),
        cc=cc, bcc=bcc, reply_to=reply_to, in_reply_to=in_reply_to, attachments=attachments,
    )
    if not ok:
        print("email error:", msg)
    return msg


# ---------- screen vision & Windows UIA awareness ----------
_last_vision_meta = {"mode": "all_monitors", "origin_x": 0, "origin_y": 0, "width": 1920, "height": 1080, "hwnd": 0}


def capture_screen_url(max_w=1280, mode="auto", target_hwnd=None, with_meta=False):
    """Capture external window or multi-monitor virtual desktop without 0.8s iconify delays."""
    t_hwnd = int(target_hwnd or _last_ext_win.get("hwnd") or get_foreground_hwnd() or 0)
    url, meta = capture_screen_region(
        mode=mode,
        target_hwnd=t_hwnd,
        hud_hwnd=HUD.get("hwnd"),
        max_w=max_w,
        hide_fn=lambda: root.after(0, root.withdraw),
        show_fn=lambda: root.after(0, root.deiconify),
    )
    _last_vision_meta.update(meta)
    return (url, meta) if with_meta else url


def _direct_groq_vision(prompt, url, chosen_model):
    safe_q, red_cnt = redact_secrets(prompt)
    privacy_ctrl.record_egress("Groq Vision", "cloud", "screen_vision", len(url.encode("utf-8")), red_cnt, False)
    key = os.getenv("GROQ_API_KEY")
    if not key:
        return None
    t0 = time.time()
    try:
        resp = requests.post(
            "https://api.groq.com/openai/v1/chat/completions",
            headers={"Authorization": "Bearer " + str(key)},
            json={
                "model": chosen_model,
                "messages": [{"role": "user", "content": [
                    {"type": "text", "text": safe_q},
                    {"type": "image_url", "image_url": {"url": url}},
                ]}],
            },
            timeout=90,
        ).json()
        model_router.record_call("vision", "cloud", chosen_model, (time.time() - t0) * 1000, usage=resp.get("usage"), purpose="vision")
        if "choices" in resp:
            return (resp["choices"][0]["message"]["content"] or "").strip()
    except Exception as exc:
        model_router.record_call("vision", "cloud", chosen_model, (time.time() - t0) * 1000, purpose="vision", error=str(exc))
    return None


def ask_vision(question, include_uia=True, capture_mode="auto"):
    if privacy_ctrl.is_sensitive_screen(_last_ext_win.get("title", "")):
        log("Privacy Guard: Sensitive window/credential screen detected; blocking cloud screen upload.")
        return "Blocked screen capture because a sensitive window (.env or credential/password view) appears open."
    try:
        url, meta = capture_screen_url(mode=capture_mode, with_meta=True)
    except Exception as e:
        log(f"Screen capture error: {e}")
        return None

    uia_block = ""
    if include_uia and meta.get("hwnd"):
        try:
            els = extract_uia_tree(hwnd=meta["hwnd"], max_elements=28, max_depth=4)
            summary = format_uia_summary(els, max_items=24)
            if summary:
                uia_block = f"\n\nVisible Windows UIA controls (screen coords):\n{summary}"
        except Exception:
            pass

    safe_q, _ = redact_secrets(question + uia_block)
    dec = model_router.select_route(task_kind="vision", text=safe_q, has_image=True)
    if dec["route"] == "cloud" and privacy_ctrl.can_use_cloud("vision") and os.getenv("GROQ_API_KEY"):
        ans = _direct_groq_vision(safe_q, url, dec["model"])
        if ans:
            return ans

    # Offline / Local-Only Ollama vision fallback
    t0 = time.time()
    loc_ans = offline_llm.chat_vision(safe_q, url)
    model_router.record_call("vision", "local", dec.get("local_model") or "ollama-vision", (time.time() - t0) * 1000, purpose="vision", error="" if loc_ans else "no_local_vision_model")
    if loc_ans:
        return loc_ans
    if dec["route"] == "local" or not privacy_ctrl.can_use_cloud("vision"):
        return "Local-Only Private Mode is active and no local Ollama vision model (e.g., llava/moondream) is running."
    return None


def describe_screen(question="Describe what is on this screen in two short sentences."):
    activate("Research Agent", 10)
    out = ask_vision(question + " Reply in " + user_lang["reply"] + ".", include_uia=True, capture_mode="auto")
    return out or "Sorry, I could not inspect the screen right now."


def click_on(target):
    if re.search(r"delete|remove|format|uninstall|pay|buy|purchase|transfer|send money", target, re.I):
        return "I will not click that for safety"
    activate("System Agent", 8)
    import pyautogui

    # 1. Exact deterministic Windows UI Automation control targeting first (instant + offline)
    t_hwnd = _last_ext_win.get("hwnd") or get_foreground_hwnd()
    try:
        el = find_uia_element(target, hwnd=t_hwnd)
        if el and el.get("center"):
            cx, cy = el["center"]
            pyautogui.click(int(cx), int(cy))
            return f"Clicked {el.get('name') or target} via UIA at ({cx}, {cy})"
    except Exception:
        pass

    # 2. UIA-paired vision fallback mapped onto captured window or multi-monitor bounds
    out = ask_vision(
        "Find the UI element described as '" + target + "'. Reply ONLY with JSON "
        '{"x":int,"y":int} where x and y are thousandths of THIS image width and '
        'height (0 to 1000), or {"found":false} if it is not visible.',
        include_uia=True,
        capture_mode="auto",
    )
    try:
        data = json.loads(re.search(r"\{.*\}", out or "", flags=re.DOTALL).group(0))
        if data.get("found") is False or "x" not in data:
            return "I could not see " + target + " on the screen"
        ox = int(_last_vision_meta.get("origin_x") or 0)
        oy = int(_last_vision_meta.get("origin_y") or 0)
        bw = int(_last_vision_meta.get("width") or pyautogui.size()[0])
        bh = int(_last_vision_meta.get("height") or pyautogui.size()[1])
        px = ox + int(round(int(data["x"]) / 1000.0 * bw))
        py = oy + int(round(int(data["y"]) / 1000.0 * bh))
        pyautogui.click(px, py)
        return f"Clicked {target} at ({px}, {py})"
    except Exception as e:
        print("click error:", e)
        return "I could not find " + target + " on the screen"


# ---------- documents ----------
def pick_file():
    result = {"path": ""}
    done = threading.Event()

    def ask():
        from tkinter import filedialog
        result["path"] = filedialog.askopenfilename(
            title="Choose a document for Jarvis",
            filetypes=[("Documents", "*.pdf *.docx *.txt *.md"), ("All files", "*.*")])
        done.set()
    root.after(0, ask)
    done.wait(180)
    return result["path"]


def read_document(path):
    ext = os.path.splitext(path)[1].lower()
    if ext == ".pdf":
        from pypdf import PdfReader
        return "\n".join((pg.extract_text() or "") for pg in PdfReader(path).pages[:40])
    if ext == ".docx":
        import docx
        return "\n".join(p.text for p in docx.Document(path).paragraphs)
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        return f.read()


def summarize_document(speak):
    speak("Please choose a document in the window that opened")
    path = pick_file()
    if not path:
        speak("No document chosen")
        return
    try:
        text = read_document(path).strip()
    except Exception as e:
        print("read error:", e)
        speak("Sorry, I could not read that file. Install pypdf and python docx.")
        return
    if not text:
        speak("I could not find any text in that file. It may be a scanned PDF.")
        return
    doc_ctx["text"], doc_ctx["name"] = text[:12000], os.path.basename(path)
    activate("Research Agent", 12)
    out = groq_chat([{"role": "user", "content":
                      "Summarize this document in 3 or 4 short sentences. Reply in " + user_lang["reply"] +
                      ".\n\n" + doc_ctx["text"]}])
    speak(out or "Sorry, I could not summarize it")


# ---------- WhatsApp Web, driven like a person would ----------
wa_session = {"chat": None, "draft": ""}


def wa_open_chat(name):
    """Open WhatsApp Web chat via Playwright DOM automation when available, with PyAutoGUI fallback."""
    res = wa_driver.open_chat(name)
    if not res.get("ok"):
        raise RuntimeError(res.get("message", "Could not open WhatsApp chat"))
    log(f"WhatsApp [{res.get('mode')}]: {res.get('message')}")


def wa_type(text):
    msg = (" " + text) if wa_session["draft"] else text
    if not wa_driver._page:
        import pyautogui
        pyautogui.write(msg, interval=0.03)
    wa_session["draft"] += msg


def wa_send():
    draft = wa_session["draft"]
    if wa_driver._page and draft:
        res = wa_driver.send_in_open_chat(draft)
        if res.get("ok"):
            wa_session["draft"] = ""
            return
    import pyautogui
    pyautogui.press("enter")
    wa_session["draft"] = ""


def wa_clear_draft():
    import pyautogui
    pyautogui.hotkey("ctrl", "a")
    pyautogui.press("backspace")
    wa_session["draft"] = ""


def whatsapp_flow(c, speak):
    """Step by step WhatsApp: open chat for NAME > write ... > send / cancel."""
    m = re.match(r"^(?:open )?(?:whatsapp )?(?:chat )?(?:on whatsapp )?(?:of |with |for )?(?:open )?(?:the )?"
                 r"(?:chat )?(?:of |with |for )?([a-z]+)(?:'s)? chat(?: on whatsapp)?$", c) \
        or re.match(r"^(?:open )?whatsapp (?:chat )?(?:of |with |for |and (?:search|find|open) )?([a-z]+)$", c) \
        or re.match(r"^(?:search|find) ([a-z]+) (?:on|in) whatsapp(?: and open (?:the |his |her )?chat)?$", c) \
        or re.match(r"^(?:open|start) (?:a )?chat (?:with|of) ([a-z]+)(?: on whatsapp)?$", c)
    if m:
        name = m.group(1)
        if name in ("whatsapp", "the", "my", "a"):
            return False
        activate("Browser Agent", 25)
        speak("Opening WhatsApp and searching " + name + ". Please do not touch the mouse or keyboard.")
        try:
            wa_open_chat(name)
            wa_session["chat"], wa_session["draft"] = name, ""
            speak("Chat opened. Say Jarvis write, then your message.")
        except Exception as e:
            print("whatsapp flow error:", e)
            speak("Sorry, I could not open the chat. Is pyautogui installed?")
        return True

    if wa_session["chat"]:
        m = re.match(r"^(?:write|type|say|add)\s+(.+)$", c)
        if m:
            activate("System Agent", 4)
            try:
                wa_type(m.group(1))
                speak("Written. Say Jarvis send it, or keep writing.")
            except Exception:
                speak("Sorry, typing failed")
            return True
        if c in ("send", "send it", "send message", "send the message", "forward", "forward it", "bhejo", "send now"):
            if not wa_session["draft"]:
                speak("There is nothing written yet")
            else:
                who = wa_session["chat"]
                ask_confirm("send this to " + who + ": " + wa_session["draft"],
                            lambda: (wa_send(), speak("Message sent to " + who)), speak, category="outbound_send")
            return True
        if c in ("clear message", "delete the message", "clear the message", "start again"):
            try:
                wa_clear_draft()
            except Exception:
                pass
            speak("Message cleared")
            return True
        if c in ("cancel whatsapp", "close the chat", "stop whatsapp", "done with whatsapp"):
            wa_session["chat"], wa_session["draft"] = None, ""
            speak("Okay, WhatsApp mode is finished")
            return True
    return False


# ---------- the command router for all of the above ----------
def extra_features(command, speak):
    c = command
    m = re.match(r"^(?:speak|talk|listen|switch to|change language to|reply)(?: in| to)?\s+(english|urdu)", c) \
        or re.match(r"^(english|urdu) mode$", c)
    if m:
        code, mode, reply = LANGS[m.group(1)]
        user_lang.update({"code": code, "mode": mode, "reply": reply})
        root.after(0, refresh_info)
        speak("ٹھیک ہے علی، اب میں اردو میں بات کروں گا۔" if mode == "Urdu" else "Okay, I will listen and reply in English.")
        return True

    # alarms, timers, reminders
    if re.search(r"\b(cancel|clear|delete|remove)\b.*\b(alarms?|reminders?|timers?)\b", c):
        def _do_clear_rem():
            undo_mgr.record_state_snapshot([REMINDERS_FILE], label="Clear alarms and reminders")
            reminders.clear()
            save_json(REMINDERS_FILE, reminders)
            root.after(0, refresh_info)
            speak("All alarms, timers and reminders are cancelled")
        ask_confirm("clear all alarms, timers and reminders", _do_clear_rem, speak, category="irreversible_wipe")
        return True
    if (re.search(r"\b(show|list|my|what are my)\b.*\b(alarms?|reminders?|timers?)\b", c)
            and not c.startswith(("set", "start", "put", "create", "wake", "remind"))):
        if reminders:
            items = [r["text"] + " " + when_words(r["when"]) for r in reminders[:4]]
            speak("You have " + str(len(reminders)) + ". " + ". ".join(items))
        else:
            speak("You have no alarms or reminders")
        return True
    if c.startswith("remind me"):
        ts, rest = parse_when(c)
        what = re.sub(r"^remind me\s*(to|about|that)?\s*", "", rest).strip(" ,.")
        if not ts:
            speak("When should I remind you? Say for example: remind me in 10 minutes to drink water")
        else:
            add_reminder(ts, what or "Reminder")
            activate("Task Agent", 4)
            speak("Okay, I will remind you " + when_words(ts))
        return True
    if re.search(r"\btimer\b", c) and c.startswith(("set", "start", "timer", "put")):
        ts, _ = parse_when(c)
        if ts:
            add_reminder(ts, "Your timer is finished")
            activate("Task Agent", 4)
            speak("Timer set, it will ring " + when_words(ts))
        else:
            speak("For how long? Say for example: set a timer for 5 minutes")
        return True
    if re.search(r"\b(alarm|wake me up)\b", c) and c.startswith(("set", "wake", "alarm", "put", "create")):
        ts, _ = parse_when(c)
        if ts:
            add_reminder(ts, "Alarm")
            activate("Task Agent", 4)
            speak("Alarm set for " + time.strftime("%I:%M %p", time.localtime(ts)))
        else:
            speak("What time? Say for example: set an alarm for 7 AM")
        return True

    # screen
    if re.search(r"\b(what|whats|what's)\b.*\b(on|in)\b.*\b(screen|display)\b|\b(read|describe|look at|explain)\b.*\b(screen|display)\b", c):
        speak(describe_screen())
        return True
    m = re.match(r"^click (?:on )?(?:the )?(.+)$", c)
    if m:
        speak(click_on(m.group(1).strip()))
        return True

    # documents
    if re.search(r"\b(summar[iy]ze|summary of|read)\b.*\b(document|pdf|file|paper|notes)\b", c):
        summarize_document(speak)
        return True
    m = re.match(r"^(?:in|from|about) (?:the|this) (?:document|pdf|file)[, ]+(.+)$", c)
    if m:
        if not doc_ctx["text"]:
            speak("Please ask me to summarize a document first")
        else:
            out = groq_chat([{"role": "user", "content":
                              "Answer in one or two sentences using only this document (" + doc_ctx["name"] +
                              "). Reply in " + user_lang["reply"] + ".\n\nDocument:\n" + doc_ctx["text"] +
                              "\n\nQuestion: " + m.group(1)}])
            speak(out or "Sorry, I could not answer that")
        return True

    # WhatsApp Web, step by step
    if whatsapp_flow(c, speak):
        return True

    # contacts and messages
    m = re.match(r"^(?:save|add) (?:a )?contact\s+([a-z][a-z\s]{0,30}?)\s+email\s+([^\s@]+@[^\s@]+\.[^\s@]+)$", c)
    if m:
        cname, cemail = m.group(1).strip().lower(), m.group(2).strip()
        _save_contact_entry(cname, email=cemail)
        speak("Saved email for " + cname + " in your contacts")
        return True
    m = re.match(r"^(?:save|add) (?:a )?contact\s+([a-z][a-z\s]{0,30}?)\s*(?:number|phone)?\s*([\d\s\-+]{7,})$", c)
    if m:
        cname = m.group(1).strip().lower()
        _save_contact_entry(cname, phone=norm_phone(m.group(2)))
        speak("Saved " + cname + " in your contacts")
        return True
    if c in ("list contacts", "show contacts", "my contacts"):
        speak("Your contacts are: " + (", ".join(contacts) if contacts else "none yet"))
        return True
    m = re.match(r"^(?:send (?:an? )?)?(?:whatsapp|text|message)(?: message)?(?: to)?\s+([a-z]+)\s+(?:saying|that says|that|says)?\s*(.+)$", c) \
        or re.match(r"^send (?:an? )?(?:whatsapp )?message to\s+([a-z]+)\s+(?:saying|that says|that|says)?\s*(.+)$", c)
    if m:
        name, body = m.group(1), m.group(2).strip()
        key, info_ = find_contact(name)
        if not key or not info_.get("phone"):
            speak("I do not have a number for " + name + ". Say: save contact " + name + " number, then the digits.")
        else:
            activate("Browser Agent", 20)
            ask_confirm("send WhatsApp to " + key + ": " + body,
                        lambda: speak(do_whatsapp(info_["phone"], body)), speak, category="outbound_send")
        return True
    m = re.match(r"^(?:send (?:an? )?)?email(?: to)?\s+([a-z]+)\s+(?:saying|that says|that|about|says)?\s*(.+)$", c)
    if m:
        name, body = m.group(1), m.group(2).strip()
        key, info_ = find_contact(name)
        if not key or not info_.get("email"):
            speak("I do not have an email address for " + name + ". Add it in the contacts dot json file.")
        else:
            activate("Browser Agent", 20)
            ask_confirm("email " + key + ": " + body,
                        lambda: speak(do_email(info_["email"], "Message from Jarvis", body)), speak, category="outbound_send")
        return True
    return False


reminders.sort(key=lambda r: r["when"])


agent_stop = {"flag": False}

ACTION_WORDS = ("open", "launch", "start", "type", "write", "click", "press", "scroll", "close",
                "go to", "visit", "set", "turn", "increase", "decrease", "make", "create", "save",
                "take", "find me", "show me", "then", "and then", "after that", "minimize",
                "maximize", "switch", "volume", "brightness", "mute", "download", "run")


def looks_like_action(command):
    return any(w in command for w in ACTION_WORDS)


# ================= APP CONTEXT: remember the open app, then act inside it =================
APP_CTX = {"app": None, "time": 0.0}
CTX_KEYS = {"chrome": "browser", "edge": "browser", "firefox": "browser", "notepad": "notepad",
            "word": "word", "excel": "excel", "powerpoint": "word", "spotify": "spotify",
            "explorer": "explorer", "file explorer": "explorer", "vs code": "vscode",
            "visual studio code": "vscode"}
CTX_WAIT = {"whatsapp": 9, "browser": 3, "youtube": 3, "word": 5, "excel": 5, "spotify": 5, "vscode": 4}
SEARCH_KEYS = {"whatsapp": ("ctrl", "alt", "/"), "explorer": ("ctrl", "e"), "spotify": ("ctrl", "l"),
               "notepad": ("ctrl", "f"), "word": ("ctrl", "f"), "excel": ("ctrl", "f"), "vscode": ("ctrl", "f")}
HUD = {"hwnd": None}


def set_ctx(app):
    APP_CTX["app"], APP_CTX["time"] = app, time.time()
    try:
        root.after(0, refresh_info)
    except Exception:
        pass


def get_ctx():
    if APP_CTX["app"] and time.time() - APP_CTX["time"] < 900:
        return APP_CTX["app"]
    APP_CTX["app"] = None
    return None


def init_hud_hwnd():
    try:
        import ctypes
        HUD["hwnd"] = ctypes.windll.user32.GetParent(root.winfo_id()) or root.winfo_id()
    except Exception:
        HUD["hwnd"] = None


def ensure_app_focus():
    """If Jarvis' own window is in front while an app is open, switch back to that app."""
    if not get_ctx():
        return
    try:
        import ctypes
        import pyautogui
        if HUD["hwnd"] and ctypes.windll.user32.GetForegroundWindow() == HUD["hwnd"]:
            pyautogui.hotkey("alt", "tab")
            time.sleep(0.6)
    except Exception:
        pass


def type_in(keys, text, wait=0.7, enter=True):
    """Press shortcut(s) to focus a box, type text, press Enter."""
    ensure_app_focus()
    for k in keys:
        hotkey(*k)
        time.sleep(wait)
    type_text(text)
    if enter:
        time.sleep(0.3)
        press_key("enter")


def _context_command(command, speak):
    c = command.strip()
    if c in ("which app is open", "what app is open", "current app", "which app are we in"):
        app = get_ctx()
        speak("We are in " + app if app else "No app is open for me yet")
        return True
    if c in ("forget the app", "forget app", "clear app", "clear context"):
        APP_CTX["app"] = None
        root.after(0, refresh_info)
        speak("Okay, I forgot the current app")
        return True
    app = get_ctx()
    if not app:
        return False
    activate("System Agent", 5)
    q = urllib.parse.quote_plus

    # search inside the open app
    m = re.match(r"^(?:search for|search|research|look up|google)\s+(.+?)(?:\s+(?:on|in) (?:this|the) (?:page|site|website|app|here))?$", c)
    if m:
        text = m.group(1).strip()
        if app == "browser":
            speak("Searching Google for " + text)
            type_in([("ctrl", "l")], "https://www.google.com/search?q=" + q(text))
            activate("Research Agent", 10)
            answer = web_research(text)
            speak(answer if answer else "I searched it on the page, but I could not read the results.")
        elif app == "youtube":
            speak("Searching YouTube for " + text)
            type_in([("ctrl", "l")], "https://www.youtube.com/results?search_query=" + q(text))
        elif app in SEARCH_KEYS:
            speak("Searching for " + text)
            type_in([SEARCH_KEYS[app]], text, wait=0.8)
        else:
            return False
        return True

    # find a word on the current page or document
    m = re.match(r"^(?:find|look for|locate)\s+(.+?)(?:\s+(?:on|in) (?:this|the) (?:page|screen|document|here))?$", c)
    if m:
        text = m.group(1).strip()
        if app in ("whatsapp", "explorer", "spotify"):
            type_in([SEARCH_KEYS[app]], text, wait=0.8)
        else:
            type_in([("ctrl", "f")], text)
        speak("Looking for " + text)
        return True

    if app in ("browser", "youtube"):
        nav = {"go back": ("alt", "left"), "go forward": ("alt", "right"), "refresh": ("f5",),
               "reload": ("f5",), "refresh the page": ("f5",), "zoom in": ("ctrl", "="),
               "zoom out": ("ctrl", "-"), "reset zoom": ("ctrl", "0")}
        if c in nav:
            ensure_app_focus()
            hotkey(*nav[c])
            speak("Done")
            return True
    if app == "browser" and c in ("full screen", "fullscreen"):
        ensure_app_focus()
        hotkey("f11")
        speak("Done")
        return True
    if app == "youtube":
        yt = {"pause video": ("k",), "pause the video": ("k",), "resume video": ("k",),
              "resume the video": ("k",), "play video": ("k",), "pause": ("k",),
              "pause it": ("k",), "pause this": ("k",), "resume": ("k",),
              "next video": ("shift", "n"), "mute video": ("m",), "unmute video": ("m",),
              "skip ahead": ("l",), "forward": ("l",), "rewind": ("j",), "go back ten seconds": ("j",),
              "full screen": ("f",), "fullscreen": ("f",), "exit full screen": ("f",)}
        if c in yt:
            ensure_app_focus()
            hotkey(*yt[c])
            speak("Done")
            return True
    if app == "whatsapp" and c in ("send it", "send message", "send the message", "send this"):
        ask_confirm("send this message", lambda: press_key("enter"), speak, category="outbound_send")
        return True
    if app in ("notepad", "word", "vscode") and c in ("new line", "next line"):
        ensure_app_focus()
        press_key("enter")
        speak("Done")
        return True
    if app in ("notepad", "word", "vscode") and c == "new paragraph":
        ensure_app_focus()
        press_key("enter")
        press_key("enter")
        speak("Done")
        return True
    return False


def context_command(command, speak):
    """Commands that act inside the app that is open right now. Returns True if handled."""
    done = _context_command(command, speak)
    if done and APP_CTX["app"]:
        APP_CTX["time"] = time.time()
    return done


# ================= SMART FEATURES: sleep, ONNX biometric lock, gestures, briefing, mail, calendar, phone =================
VOICE_EMB_FILE = os.path.join(_BASE_DIR, "voice_embeddings.npy")
voice_auth = VoiceAuthenticator(VOICE_EMB_FILE)
mic_enroll_event = threading.Event()
mic_capture_lock = threading.Lock()
last_voice_audio = {"samples": None, "ts": 0.0}
_last_stt_ms = {"ms": 0.0}

biometric_cfg = load_biometric_config(base_dir=_RESOURCE_DIR)
biometric_cfg.profile_path = os.path.join(_BASE_DIR, "security", "owner_biometrics.enc")
biometric_cfg.audit_log_path = os.path.join(_BASE_DIR, ".jarvis_logs", "biometric_audit.jsonl")
biometric_cfg.lockout_state_path = os.path.join(_BASE_DIR, "security", "lockout_state.json")

biometric_auth = None
biometric_init_error = ""
try:
    biometric_auth = BiometricAuthenticator(cfg=biometric_cfg, base_dir=_RESOURCE_DIR)
except ModelIntegrityError as exc:
    biometric_init_error = str(exc)
except Exception as exc:
    biometric_init_error = str(exc)

face_scan_mutex = threading.Lock()
face_diag = {"msg": biometric_init_error}
_ALERT_WATERMARK_FILE = os.path.join(_BASE_DIR, ".jarvis_logs", "alert_watermark.json")


def _load_alert_watermark():
    try:
        with open(_ALERT_WATERMARK_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            return set(data.get("seen_alert_keys") or [])
    except Exception:
        return set()


def _save_alert_watermark(keys):
    try:
        os.makedirs(os.path.dirname(_ALERT_WATERMARK_FILE), exist_ok=True)
        with open(_ALERT_WATERMARK_FILE, "w", encoding="utf-8") as f:
            json.dump({"seen_alert_keys": sorted(keys)[-200:]}, f, ensure_ascii=False, indent=2)
    except Exception as exc:
        print(f"alert watermark save warning: {exc}")


face_sec = {"pending_alerts": [], "seen_alert_keys": _load_alert_watermark()}
_face_sec_lock = threading.Lock()
last_activity = {"ts": time.time()}
DEFAULT_IDLE_LOCK_MINUTES = 5


def _biometric_ready():
    return biometric_auth is not None and not biometric_init_error


def _has_biometric_profile():
    return bool(_biometric_ready() and biometric_auth.has_enrolled_profile())


def _get_biometric_session_mgr():
    return biometric_auth.session_manager if biometric_auth is not None else None


def _get_biometric_session_token():
    if biometric_auth is None:
        return None
    return biometric_auth.session_manager.current_token()


def _has_active_biometric_session():
    if not _face_lock_enabled():
        return True
    if not _biometric_ready():
        return False
    return bool(biometric_auth.session_manager.is_unlocked())


def _require_unlocked_session(action="command"):
    if not _face_lock_enabled():
        return True
    if not _biometric_ready():
        flags["locked"] = True
        root.after(0, sync_lock_overlay)
        return False
    tok = biometric_auth.session_manager.current_token()
    if biometric_auth.session_manager.authorize(tok, action=action, touch=True):
        return True
    flags["locked"] = True
    _set_lock_status("Biometric session expired. Verify your face to continue.")
    root.after(0, sync_lock_overlay)
    return False


def _face_lock_enabled():
    # Fail closed if biometric subsystem failed SHA-256 or initialization.
    if biometric_init_error or biometric_auth is None:
        return True
    return bool(load_json(SETTINGS_FILE, {}).get("face_login", True))


flags = {"asleep": False, "locked": _face_lock_enabled()}
hand_mode = {"on": False, "thread": None}
gesture = hand_mode  # unified state so gesture and hand control never clash
phone = {"server": None}
phone_lock = threading.Lock()


# ---------- camera: ONNX biometrics & hand swipes ----------
def open_camera():
    idx = biometric_cfg.camera_index if biometric_cfg is not None else 0
    try:
        return open_biometric_camera(idx)
    except Exception:
        return None


def _record_security_event(event, stage, reason, scores=None):
    if biometric_auth is not None:
        try:
            biometric_auth.audit.log_event(event, stage, reason, scores=scores)
        except Exception:
            pass
    summary = f"{time.strftime('%Y-%m-%d %H:%M:%S')} | {event} (stage {stage}: {reason})"
    dedup_key = f"{event}|{stage}|{reason}"
    with _face_sec_lock:
        seen = face_sec.setdefault("seen_alert_keys", set())
        if dedup_key in seen:
            return
        seen.add(dedup_key)
        _save_alert_watermark(seen)
        face_sec["pending_alerts"].append(summary)
        face_sec["pending_alerts"] = face_sec["pending_alerts"][-20:]


def enroll_face(speak, update=False):
    if not _biometric_ready():
        msg = biometric_init_error or "Biometric ONNX pipeline failed startup integrity checks (fail-closed)."
        face_diag["msg"] = msg
        speak("Biometric security initialization failed. Enrollment denied.")
        return False
    if update and _has_biometric_profile() and not _has_active_biometric_session():
        speak("Unlock JARVIS via biometric verification before updating your enrolled profile.")
        return False
    stop_hand_control()
    if not face_scan_mutex.acquire(blocking=False):
        speak("Biometric camera scanner is currently busy.")
        return False
    try:
        speak("Look directly at the camera and follow the on-screen live challenge. Starting encrypted enrollment.")
        ok, msg = biometric_auth.enroll_from_camera(
            owner_name=load_json(SETTINGS_FILE, {}).get("commander_name") or biometric_cfg.owner_name,
            camera_index=biometric_cfg.camera_index,
            status_cb=lambda m: _set_lock_status(m),
            frame_cb=_push_cam_frame,
        )
        _clear_cam_preview()
        face_diag["msg"] = "" if ok else msg
        if ok:
            if "dashboard" in globals() and hasattr(dashboard, "refresh_active"):
                root.after(0, dashboard.refresh_active)
            speak(
                "Updated your encrypted ONNX face profile."
                if update
                else "Encrypted face profile saved. Verify your face to unlock JARVIS."
            )
            return True
        speak(msg or "Enrollment denied. Ensure good lighting and a live camera feed.")
        return False
    finally:
        face_scan_mutex.release()


def verify_face(speak=None):
    if not _biometric_ready():
        msg = biometric_init_error or "Biometric ONNX integrity failure (fail-closed)."
        face_diag["msg"] = msg
        if speak:
            speak("Biometric models failed integrity verification. Access denied.")
        return False
    if not _has_biometric_profile():
        msg = "No encrypted biometric profile enrolled. Enroll first using the button or --enroll CLI."
        face_diag["msg"] = msg
        if speak:
            speak("No encrypted face profile enrolled yet.")
        return False
    if not face_scan_mutex.acquire(blocking=False):
        return False
    try:
        stop_hand_control()
        if speak:
            speak("Look at the webcam and follow the live challenge.")
        res = biometric_auth.verify_from_camera(
            camera_index=biometric_cfg.camera_index,
            status_cb=lambda m: _set_lock_status(m),
            frame_cb=_push_cam_frame,
        )
        _clear_cam_preview()
        if res.unlocked and res.session_token:
            face_diag["msg"] = ""
            return True
        if res.lockout_remaining_s > 0.0:
            msg = f"Biometric lockout active ({int(math.ceil(res.lockout_remaining_s))}s remaining): {res.reason}."
        else:
            msg = f"Denied at Stage {res.stage}: {res.reason}."
        face_diag["msg"] = msg
        if res.reason in ("spoof_detected", "frozen_feed", "identity_mismatch", "challenge_slide_spoof", "challenge_timeout"):
            _record_security_event("alert_notice", res.stage, res.reason, scores=res.scores)
        return False
    except Exception as exc:
        _clear_cam_preview()
        face_diag["msg"] = f"Biometric verification failed closed: {exc}"
        return False
    finally:
        face_scan_mutex.release()


def gesture_action(direction):
    app = get_ctx()
    log("Gesture: " + direction)
    if direction in ("up", "down"):
        for _ in range(3):
            press_key("volumeup" if direction == "up" else "volumedown")
    elif app == "youtube":
        hotkey("l" if direction == "right" else "j")
    elif direction == "right":
        hotkey("ctrl", "tab")
    else:
        hotkey("ctrl", "shift", "tab")


def _extract_hand(cv2, frame, face_boxes=()):
    """Segment the hand contour, isolate the palm via distance transform, and crop away the forearm."""
    blurred = cv2.GaussianBlur(frame, (7, 7), 0)
    ycrcb = cv2.cvtColor(blurred, cv2.COLOR_BGR2YCrCb)
    skin_ycrcb = cv2.inRange(ycrcb, np.array([0, 131, 73], dtype=np.uint8), np.array([255, 178, 132], dtype=np.uint8))
    hsv = cv2.cvtColor(blurred, cv2.COLOR_BGR2HSV)
    skin_hsv1 = cv2.inRange(hsv, np.array([0, 22, 40], dtype=np.uint8), np.array([28, 255, 255], dtype=np.uint8))
    skin_hsv2 = cv2.inRange(hsv, np.array([162, 22, 40], dtype=np.uint8), np.array([180, 255, 255], dtype=np.uint8))
    mask = cv2.bitwise_and(skin_ycrcb, cv2.bitwise_or(skin_hsv1, skin_hsv2))
    h_img, w_img = mask.shape[:2]
    for fx, fy, fw, fh in face_boxes:
        x0, y0 = max(0, fx - 18), max(0, fy - 18)
        x1, y1 = min(w_img, fx + fw + 18), min(h_img, fy + int(fh * 1.45))
        mask[y0:y1, x0:x1] = 0
    k_open = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    k_close = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, k_open, iterations=1)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, k_close, iterations=1)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return None, None, 0.0
    largest = max(contours, key=cv2.contourArea)
    if cv2.contourArea(largest) < 2500:
        return None, None, 0.0

    # Isolate palm center & radius, then trim forearm below the wrist
    hand_mask = np.zeros_like(mask)
    cv2.drawContours(hand_mask, [largest], -1, 255, -1)
    dist = cv2.distanceTransform(hand_mask, cv2.DIST_L2, 5)
    _, palm_r, _, palm_pt = cv2.minMaxLoc(dist)
    if palm_r < 14.0:
        return None, None, 0.0
    wrist_y = int(palm_pt[1] + 1.35 * palm_r)
    if wrist_y < h_img:
        hand_mask[wrist_y:, :] = 0
    contours2, _ = cv2.findContours(hand_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours2:
        return None, None, 0.0
    hand_contour = max(contours2, key=cv2.contourArea)
    if cv2.contourArea(hand_contour) < 1800:
        return None, None, 0.0
    return hand_contour, palm_pt, float(palm_r)


def _extract_hand_contour(cv2, frame, face_boxes=()):
    """Return just the palm-isolated hand contour (compatibility helper)."""
    return _extract_hand(cv2, frame, face_boxes)[0]


def _count_hand_fingers(cv2, contour, palm_center=None, palm_r=None):
    """Estimate raised finger count (0..5), active fingertip, palm center, and bounding box."""
    bx, by, bw, bh = cv2.boundingRect(contour)
    if palm_center is None or not palm_r:
        local = np.zeros((bh + 4, bw + 4), dtype=np.uint8)
        shifted = contour - np.array([[[bx - 2, by - 2]]])
        cv2.drawContours(local, [shifted], -1, 255, -1)
        dist = cv2.distanceTransform(local, cv2.DIST_L2, 5)
        _, palm_r, _, local_pt = cv2.minMaxLoc(dist)
        palm_center = (local_pt[0] + bx - 2, local_pt[1] + by - 2)
    px, py = palm_center
    r = max(float(palm_r), 14.0)

    pts = contour.reshape(-1, 2)
    dists = np.hypot(pts[:, 0] - px, pts[:, 1] - py)
    upper_mask = pts[:, 1] <= py + 0.35 * r
    if np.any(upper_mask):
        upper_pts = pts[upper_mask]
        upper_dists = dists[upper_mask]
        idx = int(np.argmax(upper_dists))
        tip = (int(upper_pts[idx][0]), int(upper_pts[idx][1]))
        max_r = float(upper_dists[idx])
    else:
        idx = int(np.argmax(dists))
        tip = (int(pts[idx][0]), int(pts[idx][1]))
        max_r = float(dists[idx])

    valleys = 0
    try:
        hull_idx = cv2.convexHull(contour, returnPoints=False)
        if hull_idx is not None and len(hull_idx) > 3:
            defects = cv2.convexityDefects(contour, hull_idx)
            if defects is not None:
                min_depth = max(12.0, 0.38 * r)
                for s, e, f, d in defects.reshape(-1, 4):
                    depth = d / 256.0
                    if depth <= min_depth:
                        continue
                    start = contour[s][0]
                    end = contour[e][0]
                    far = contour[f][0]
                    if far[1] > py + 0.55 * r:
                        continue
                    if math.hypot(start[0] - px, start[1] - py) < 1.40 * r:
                        continue
                    if math.hypot(end[0] - px, end[1] - py) < 1.40 * r:
                        continue
                    a = math.dist(start, end)
                    b = math.dist(start, far)
                    c = math.dist(end, far)
                    if b * c <= 1e-6:
                        continue
                    cos_ang = max(-1.0, min(1.0, (b * b + c * c - a * a) / (2 * b * c)))
                    if math.degrees(math.acos(cos_ang)) < 98.0:
                        valleys += 1
    except Exception:
        valleys = 0

    if valleys >= 1:
        fingers = min(valleys + 1, 5)
    elif max_r >= 1.70 * r:
        fingers = 1
    else:
        fingers = 0
    return fingers, tip, (int(px), int(py)), (bx, by, bw, bh)


def _sync_hand_btn():
    try:
        if "hud_view" in globals():
            hud_view.refresh_dynamic()
        if "dashboard" in globals() and dashboard.active_tab in ("AI Voice", "Conversations"):
            dashboard.refresh_active()
    except Exception:
        pass


def start_hand_control(speak=None):
    if hand_mode["on"]:
        if speak:
            speak("Hand control mode is already on")
        return
    t = hand_mode.get("thread")
    if t and t.is_alive():
        t.join(timeout=1.5)
    hand_mode["on"] = True
    root.after(0, _sync_hand_btn)
    t = threading.Thread(target=hand_control_loop, daemon=True)
    hand_mode["thread"] = t
    t.start()
    if speak:
        speak("Hand control mode is on. One finger moves the mouse, two clicks, three right clicks, "
              "four scrolls, five swipes tabs or volume, and a fist pauses.")


def stop_hand_control(speak=None):
    hand_mode["on"] = False
    t = hand_mode.get("thread")
    if t and t.is_alive() and threading.current_thread() is not t:
        t.join(timeout=1.5)
    root.after(0, _sync_hand_btn)
    if speak:
        speak("Hand control mode is off")


def toggle_hand_control():
    if hand_mode["on"]:
        stop_hand_control()
        log("Jarvis: Hand control mode is off")
    else:
        start_hand_control()
        log("Jarvis: Hand control mode is on (press Q in camera preview to exit)")


def hand_control_loop():
    """Unified hand-control mode: cursor, clicks, scroll, volume/tabs, and play/pause via webcam."""
    try:
        import cv2
        import pyautogui
    except Exception as e:
        log("Jarvis: Hand control needs opencv-contrib-python and pyautogui (" + str(e) + ")")
        hand_mode["on"] = False
        root.after(0, _sync_hand_btn)
        return

    if not face_scan_mutex.acquire(blocking=False):
        log("Jarvis: Camera is busy with biometric verification.")
        hand_mode["on"] = False
        root.after(0, _sync_hand_btn)
        return

    cap = open_camera()
    if not cap:
        face_scan_mutex.release()
        log("Jarvis: I could not open the camera")
        hand_mode["on"] = False
        root.after(0, _sync_hand_btn)
        return

    win = "JARVIS Hand Control"
    try:
        pyautogui.PAUSE = 0
        sw, sh = pyautogui.size()
        cv2.namedWindow(win, cv2.WINDOW_NORMAL)
        cv2.resizeWindow(win, 420, 315)
        try:
            cv2.moveWindow(win, max(0, sw - 440), max(0, sh - 380))
            cv2.setWindowProperty(win, cv2.WND_PROP_TOPMOST, 1)
        except Exception:
            pass

        box_x1, box_y1, box_x2, box_y2 = 100, 60, 540, 390
        cur_x, cur_y = sw / 2.0, sh / 2.0
        hist = deque(maxlen=4)
        palm_track = deque(maxlen=15)
        face_boxes = ()
        frame_idx = 0
        stable_pose = None
        pose_since = 0.0
        clicked_in_pose = False
        rclicked_in_pose = False
        fist_acted = False
        last_click = 0.0
        last_rclick = 0.0
        last_scroll = 0.0
        last_swipe = 0.0
        flash_until = 0.0
        flash_text = ""
        action_label = "Show hand in box"

        empty_streak = 0
        while hand_mode["on"]:
            ok, frame = cap.read()
            if not ok or frame is None or not isinstance(frame, np.ndarray) or frame.size == 0:
                empty_streak += 1
                if empty_streak >= 10:
                    break
                time.sleep(0.02)
                continue
            empty_streak = 0
            frame = cv2.resize(cv2.flip(frame, 1), (640, 480))
            now = time.time()
            frame_idx += 1
            if frame_idx % 12 == 1 and _biometric_ready():
                try:
                    dets = biometric_auth.scrfd.detect(frame)
                    face_boxes = [
                        (int(d.bbox[0]), int(d.bbox[1]), int(d.bbox[2] - d.bbox[0]), int(d.bbox[3] - d.bbox[1]))
                        for d in dets
                    ]
                except Exception:
                    face_boxes = ()

            contour, palm_pt, palm_r = _extract_hand(cv2, frame, face_boxes)
            cv2.rectangle(frame, (box_x1, box_y1), (box_x2, box_y2), (255, 211, 39), 2)

            if contour is not None:
                fingers, tip, center, bbox = _count_hand_fingers(cv2, contour, palm_pt, palm_r)
                hist.append(fingers)
                if len(hist) >= 3 and hist.count(fingers) >= 3:
                    if fingers != stable_pose:
                        stable_pose = fingers
                        pose_since = now
                        clicked_in_pose = False
                        rclicked_in_pose = False
                        fist_acted = False
                pose = stable_pose if stable_pose is not None else fingers

                cv2.drawContours(frame, [contour], -1, (160, 230, 55), 2)
                cv2.circle(frame, tip, 8, (255, 211, 39), -1)
                cv2.circle(frame, center, 6, (255, 180, 0), -1)

                if pose == 1:
                    nx = max(0.0, min(1.0, (tip[0] - box_x1) / float(box_x2 - box_x1)))
                    ny = max(0.0, min(1.0, (tip[1] - box_y1) / float(box_y2 - box_y1)))
                    tx = max(4.0, min(sw - 5.0, nx * sw))
                    ty = max(4.0, min(sh - 5.0, ny * sh))
                    dist_px = math.hypot(tx - cur_x, ty - cur_y)
                    if dist_px >= 3.5:
                        alpha = 0.30 if dist_px < 22 else 0.55
                        cur_x += (tx - cur_x) * alpha
                        cur_y += (ty - cur_y) * alpha
                        pyautogui.moveTo(int(cur_x), int(cur_y))
                    action_label = "1: MOVE CURSOR"
                    activate("System Agent", 1.5)
                elif pose == 0:
                    if not fist_acted and now - pose_since >= 1.2:
                        fist_acted = True
                        press_key("playpause")
                        flash_text, flash_until = "0: PLAY / PAUSE!", now + 0.6
                        log("Hand: Play / Pause")
                    action_label = "0: CURSOR HOLD (hold for Play/Pause)"
                elif pose == 2:
                    if not clicked_in_pose and now - last_click > 0.45:
                        clicked_in_pose = True
                        last_click = now
                        pyautogui.click()
                        flash_text, flash_until = "2: LEFT CLICK!", now + 0.5
                        log("Hand: Left Click")
                    action_label = "2: LEFT CLICK (lower 1 finger to click again)"
                elif pose == 3:
                    if not rclicked_in_pose and now - last_rclick > 0.6:
                        rclicked_in_pose = True
                        last_rclick = now
                        pyautogui.rightClick()
                        flash_text, flash_until = "3: RIGHT CLICK!", now + 0.5
                        log("Hand: Right Click")
                    action_label = "3: RIGHT CLICK"
                elif pose == 4:
                    mid_y = (box_y1 + box_y2) * 0.5
                    if now - last_scroll > 0.16:
                        last_scroll = now
                        if center[1] < mid_y - 20:
                            pyautogui.scroll(120)
                            action_label = "4: SCROLL UP"
                        elif center[1] > mid_y + 20:
                            pyautogui.scroll(-120)
                            action_label = "4: SCROLL DOWN"
                        else:
                            action_label = "4: SCROLL READY (move up/down)"
                elif pose == 5:
                    palm_track.append((now, center[0], center[1]))
                    recent = [p for p in palm_track if now - p[0] < 0.55]
                    action_label = "5: SWIPE (Vol / Tabs)"
                    if len(recent) >= 5 and now - last_swipe > 1.1:
                        dx = recent[-1][1] - recent[0][1]
                        dy = recent[-1][2] - recent[0][2]
                        direction = None
                        if abs(dx) > 85 and abs(dx) > 1.8 * abs(dy):
                            direction = "right" if dx > 0 else "left"
                        elif abs(dy) > 70 and abs(dy) > 1.8 * abs(dx):
                            direction = "down" if dy > 0 else "up"
                        if direction:
                            last_swipe = now
                            palm_track.clear()
                            gesture_action(direction)
                            flash_text, flash_until = "5: SWIPE " + direction.upper(), now + 0.6
                if pose != 5:
                    palm_track.clear()
            else:
                hist.clear()
                palm_track.clear()
                stable_pose = None
                action_label = "No hand detected"

            banner = flash_text if now < flash_until else action_label
            banner_col = (55, 230, 160) if now < flash_until else (255, 211, 39)
            cv2.rectangle(frame, (0, 0), (640, 46), (26, 13, 5), -1)
            cv2.putText(frame, banner, (12, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.72, banner_col, 2)
            cv2.rectangle(frame, (0, 446), (640, 480), (26, 13, 5), -1)
            cv2.putText(frame, "1:Move 2:Click 3:RClick 4:Scroll 5:Swipe 0:Hold Q:Quit",
                        (10, 468), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (235, 220, 200), 1)
            cv2.imshow(win, frame)
            key = cv2.waitKey(1) & 0xFF
            if key in (ord("q"), 27):
                break
            try:
                if cv2.getWindowProperty(win, cv2.WND_PROP_VISIBLE) < 1:
                    break
            except Exception:
                break
    finally:
        hand_mode["on"] = False
        root.after(0, _sync_hand_btn)
        try:
            cap.release()
        except Exception:
            pass
        try:
            cv2.destroyWindow(win)
        except Exception:
            pass
        face_scan_mutex.release()
        try:
            cv2.destroyWindow(win)
        except Exception:
            pass


# ---------- news, calendar, email, morning briefing ----------
def get_headlines(n=3):
    try:
        import xml.etree.ElementTree as ET
        url = os.getenv("NEWS_FEED_URL") or "https://feeds.bbci.co.uk/news/world/rss.xml"
        tree = ET.fromstring(requests.get(url, timeout=10).content)
        return [i.findtext("title") for i in tree.iter("item") if i.findtext("title")][:n]
    except Exception as e:
        print("news error:", e)
        return []


def calendar_events(day_offset=0):
    """None = not set up, 'missing' = library missing, otherwise a list of (time, title)."""
    url = os.getenv("CALENDAR_ICS_URL") or os.getenv("CALENDER_ICS_URL")
    if not url:
        return None
    try:
        import icalendar
        import recurring_ical_events
    except ImportError:
        return "missing"
    try:
        cal = icalendar.Calendar.from_ical(requests.get(url, timeout=20).content)
        day = datetime.date.today() + datetime.timedelta(days=day_offset)
        out = []
        for ev in recurring_ical_events.of(cal).at(day):
            start = ev.get("DTSTART").dt
            if hasattr(start, "hour"):
                if start.tzinfo:
                    start = start.astimezone()
                out.append((start.hour * 60 + start.minute, start.strftime("%I:%M %p"), str(ev.get("SUMMARY", "Event"))))
            else:
                out.append((-1, "all day", str(ev.get("SUMMARY", "Event"))))
        out.sort()
        return [(t, title) for _, t, title in out]
    except Exception as e:
        print("calendar error:", e)
        return []

def add_calendar_event_local(title, day_offset=0, time_str="10:00 AM"):
    day = (datetime.date.today() + datetime.timedelta(days=day_offset)).isoformat()
    calendar_mgr.create_event(title, day, time_str)
    return True


def get_local_events(day_offset=0):
    path = os.path.join(_BASE_DIR, "my_calendar.json")
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return []
    day = (datetime.date.today() + datetime.timedelta(days=day_offset)).isoformat()
    return [(t["time"], t["title"]) for t in data if t.get("day") == day]
def unread_emails(n=3):
    """None = not set up, 'error', or (unread count, [(sender, subject)]). Read only: nothing is marked as read."""
    cfg = _get_email_cfg()
    user, pwd = cfg.get("email", ""), cfg.get("password", "")
    if not user or not pwd:
        return None
    try:
        import imaplib
        import email
        from email.header import decode_header, make_header
        box = imaplib.IMAP4_SSL(cfg["imap_host"], int(cfg["imap_port"]), timeout=30)
        box.login(user, pwd)
        box.select(cfg.get("imap_folder") or "INBOX", readonly=True)
        ids = box.search(None, "UNSEEN")[1][0].split()
        items = []
        for i in ids[-n:][::-1]:
            raw = box.fetch(i, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT)])")[1][0][1]
            msg = email.message_from_bytes(raw)
            sender = str(make_header(decode_header(msg.get("From", ""))))
            sender = re.sub(r"<.*?>", "", sender).strip(' "') or sender
            items.append((sender, str(make_header(decode_header(msg.get("Subject", "")))) or "no subject"))
        box.logout()
        return len(ids), items
    except Exception as e:
        print("email error:", e)
        return "error"


def read_calendar(day_offset, speak):
    ev_items = calendar_mgr.list_events(day_offset=day_offset)
    when = "today" if day_offset == 0 else "tomorrow"
    if ev_items:
        summary = ". ".join(f"{it.get('time', '')} {it.get('title', '')}".strip() for it in ev_items[:4])
        speak(f"You have {len(ev_items)} events {when}. {summary}")
        return
    ev = calendar_events(day_offset)
    if ev is None:
        speak("You have nothing on your calendar " + when + ". Tip: add Google/Outlook credentials or CALENDAR ICS URL to sync remote calendars.")
    elif ev == "missing":
        speak("Calendar reading needs the icalendar and recurring ical events libraries.")
    else:
        speak("You have nothing on your calendar " + when)



def read_email(speak):
    mail = unread_emails(3)
    if mail is None:
        speak("Email is not set up. Add EMAIL ADDRESS and EMAIL APP PASSWORD to the dot env file.")
    elif mail == "error":
        speak("I could not read your email. Check the app password and that IMAP is on.")
    elif mail[0] == 0:
        speak("You have no unread emails")
    else:
        speak("You have " + str(mail[0]) + " unread emails. " + ". ".join(
            "From " + s + ", " + sub for s, sub in mail[1]))


def read_email_on_page(speak):
    """Switch to or open the browser Email page (Gmail) and read what is visible there."""
    activate("Browser Agent", 8)
    status_mode = open_email_page()
    time.sleep(1.0 if status_mode == "existing" else 4.5)
    ans = describe_screen(
        "Look at the Email/Gmail page on the screen. Read the open email (sender, subject, and main message) "
        "or list the top visible emails in the inbox in 2 to 4 short spoken sentences."
    )
    speak(ans)


def morning_briefing(speak, mode="morning"):
    activate("Research Agent", 25)
    mode = "evening" if str(mode or "").lower() in ("evening", "wrap", "wrap_up", "night") else "morning"

    def say(text):
        if not agent_stop["flag"]:
            speak(text)

    now = datetime.datetime.now()
    today_iso = now.date().isoformat()
    if mode == "evening":
        say("Good evening Muhammad Ali. Here is your end-of-day wrap-up.")
        done_today = [t["text"] for t in tasks if t.get("done")]
        rem_tasks = [t["text"] for t in tasks if not t.get("done")]
        say(f"You have {len(done_today)} completed and {len(rem_tasks)} remaining tasks.")
        try:
            fdata = load_json(os.path.join(_BASE_DIR, "focus_stats.json"), {"sessions": []})
            fmins = sum(int(s.get("minutes", 0)) for s in fdata.get("sessions", []) if s.get("date") == today_iso)
            if fmins:
                say(f"You logged {fmins} focus minutes today.")
        except Exception:
            pass
        tmrw = calendar_mgr.list_events(day_offset=1)
        say(("Tomorrow's schedule has " + str(len(tmrw)) + " events: " + ". ".join(
            f"{it.get('time', '')} {it.get('title', '')}".strip() for it in tmrw[:3]))
            if tmrw else "Tomorrow's calendar is clear so far.")
        return

    say("Good morning Muhammad Ali. Today is " + now.strftime("%A, %d %B") + ", and the time is " +
        now.strftime("%I:%M %p") + ".")
    w = get_weather()
    if w:
        say("It is " + w["temp"] + " degrees and " + w["desc"] + " in " + w["city"] + ".")
    ev_items = calendar_mgr.list_events(day_offset=0)
    clashes = detect_calendar_clashes(ev_items)
    if clashes:
        c1, c2 = clashes[0]
        say(f"Schedule alert: {c1.get('title')} clashes with {c2.get('title')} today.")
    say(("You have " + str(len(ev_items)) + " events today. " + ". ".join(
        f"{it.get('time', '')} {it.get('title', '')}".strip() for it in ev_items[:4]))
        if ev_items else "Your calendar is empty today.")
    overdue = [t["text"] for t in tasks if not t.get("done") and t.get("due_date") and str(t.get("due_date")) < today_iso]
    pending = [t["text"] for t in tasks if not t.get("done")]
    if overdue:
        say(f"Attention: {len(overdue)} overdue task: {overdue[0]}.")
    say(("You have " + str(len(pending)) + " pending tasks. " + ". ".join(pending[:3]))
        if pending else "You have no pending tasks.")
    mail = unread_emails(3)
    if isinstance(mail, tuple):
        say("You have " + str(mail[0]) + " unread emails.")
    news = get_headlines(3)
    if news:
        say("Top news. " + ". ".join(news))


# ---------- phone control: PWA Companion & Cross-Device Bridge ----------
def run_chain_any(command, speak):
    parts = []
    for piece in split_commands(command):
        parts += split_open_and_do(piece)
    for n, part in enumerate(parts):
        handle(part, speak)
        if n < len(parts) - 1 and part.startswith(("open", "launch", "start")):
            time.sleep(CTX_WAIT.get(get_ctx(), 2.5))


def run_phone_command(text):
    if flags["locked"] or not _require_unlocked_session("phone_command"):
        return "Jarvis is locked on the laptop (biometric session required)."
    c = text.lower().strip()
    for w in WAKE_WORDS:
        c = c.replace(w, "")
    c = c.strip(" ,.\u0964")
    if not c:
        return "Say something"
    if re.search(r"[^\x00-\x7f]", c):
        c = to_english(c)
    elif not c.startswith("/"):
        c = fix_command(c)
    log("Phone: " + c)
    replies = []

    def sp(t):
        replies.append(t)
        log("Jarvis: " + t)
    with phone_lock:
        agent_stop["flag"] = False
        try:
            run_chain_any(c, sp)
        except Exception as e:
            replies.append("Error: " + str(e))
    return "\n".join(replies) or "Done"


def lan_ip():
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"
    finally:
        s.close()


def start_phone_server(speak, port=8765):
    if phone["server"]:
        settings = load_json(SETTINGS_FILE, {})
        url = "http://" + lan_ip() + ":" + str(port) + "/?key=" + str(settings.get("phone_token", ""))
        log("Phone link (same Wi-Fi): " + url)
        speak("Phone control is already on. The link is in the feed.")
        return
    import secrets
    from http.server import ThreadingHTTPServer
    settings = load_json(SETTINGS_FILE, {})
    if not settings.get("phone_token"):
        settings["phone_token"] = secrets.token_urlsafe(9)
        save_json(SETTINGS_FILE, settings)
    try:
        handler = build_phone_handler(
            settings["phone_token"],
            mobile_bridge,
            run_phone_command,
            lambda: tasks,
            log,
            speak_queue,
            is_locked_fn=lambda: flags["locked"],
        )
        server = ThreadingHTTPServer(("0.0.0.0", port), handler)
    except OSError:
        speak("The phone port is busy. Close the other copy of Jarvis first.")
        return
    phone["server"] = server
    threading.Thread(target=server.serve_forever, daemon=True).start()
    log("Phone PWA link (same Wi-Fi only): http://" + lan_ip() + ":" + str(port) + "/?key=" + settings["phone_token"])
    speak("Phone companion hub is on. Open the link in the feed on your phone browser.")


def stop_phone_server(speak):
    if phone["server"]:
        phone["server"].shutdown()
        phone["server"].server_close()
        phone["server"] = None
        speak("Phone control is off")
    else:
        speak("Phone control was not on")


# ---------- sleep, lock, and the router for all of the above ----------
def startup_security(speak):
    if biometric_init_error:
        flags["locked"] = True
        _set_lock_status(f"Model Integrity Error (Fail-Closed): {biometric_init_error}")
        root.after(0, sync_lock_overlay)
        speak("Security alert. Biometric models failed integrity verification. Jarvis remains locked.")
        return
    if _face_lock_enabled() and flags["locked"]:
        if not _has_biometric_profile():
            _set_lock_status("No encrypted face profile enrolled. Click ENROLL FACE or say 'enroll my face'.")
            root.after(0, sync_lock_overlay)
            speak("No encrypted face profile is enrolled yet. Say enroll my face or click enroll.")
            return
        if face_scan_mutex.locked():
            with face_scan_mutex:
                pass
            if not flags["locked"]:
                speak("Welcome back Muhammad Ali.")
            else:
                _set_lock_status(face_diag.get("msg") or "Biometric verification failed. Click Scan Face or say 'Jarvis unlock'.")
                root.after(0, sync_lock_overlay)
            return
        _set_lock_status("Starting ONNX biometric check... Look at the webcam.")
        speak("Please look at the camera and follow the on-screen live challenge.")
        if verify_face(speak):
            flags["locked"] = False
            root.after(0, lambda: _on_jarvis_unlocked(speak))
            speak("Welcome back Muhammad Ali.")
        else:
            flags["locked"] = True
            _set_lock_status(face_diag.get("msg") or "Biometric verification failed. Click Scan Face or say 'Jarvis unlock'.")
            root.after(0, sync_lock_overlay)
            speak("Biometric verification failed. Jarvis remains locked.")
    elif not _face_lock_enabled() and flags["locked"]:
        flags["locked"] = False
        root.after(0, sync_lock_overlay)


def gate(command, speak):
    """Returns True if this command must be ignored because Jarvis is asleep or locked."""
    if not flags["locked"] and not _require_unlocked_session(f"voice:{command[:24]}"):
        speak("Your biometric session expired. Please look at the camera and say Jarvis unlock.")
        return True
    if flags["locked"]:
        if command in ("enroll my face", "enroll face", "register my face"):
            if not _has_biometric_profile():
                enroll_face(speak)
            else:
                msg = "A face profile is already enrolled. Say 'Jarvis unlock' first, then say 'update my face' (or use --enroll in CLI)."
                _set_lock_status(msg)
                speak(msg)
        elif command in ("unlock", "unlock jarvis", "verify me", "it is me", "its me", "scan face"):
            _set_lock_status("Starting ONNX biometric scan...")
            if verify_face(speak):
                flags["locked"] = False
                root.after(0, lambda: _on_jarvis_unlocked(speak))
                speak("Welcome back Muhammad Ali.")
            else:
                _set_lock_status(face_diag.get("msg") or "Verification failed. Try again in better light.")
                speak("Biometric verification denied.")
        else:
            speak("Jarvis is locked. Say Jarvis unlock and complete the biometric check.")
        return True
    if flags["asleep"]:
        if "wake" in command or command in ("i am back", "i'm back", "hello"):
            flags["asleep"] = False
            set_status("Listening...")
            speak("I am awake")
        return True
    return False


def smart_features(command, speak):
    c = command.strip()
    ask = c.startswith(("what", "whats", "what's", "show", "read", "check", "tell", "do i", "any", "my",
                        "how many", "list"))
    if c in ("go to sleep", "sleep mode", "sleep now", "be quiet"):
        flags["asleep"] = True
        set_status("Sleeping")
        speak("Going to sleep. Say Jarvis, wake up, when you need me.")
        return True
    if c in ("lock jarvis", "lock yourself", "lock now", "lock screen jarvis"):
        lock_jarvis("Locked manually (Biometric-Only).")
        speak("Jarvis is locked. Look at the camera to re-authenticate.")
        return True
    if re.search(r"\b(face[- ]?only|face lock|face security)\b", c) and re.search(r"\b(enable|start|activate|use|turn on|set|switch)\b", c):
        if not _has_biometric_profile():
            if not enroll_face(speak):
                return True
        st = load_json(SETTINGS_FILE, {})
        st["face_login"] = True
        save_json(SETTINGS_FILE, st)
        speak("Fail-closed ONNX biometric lock is active. An active biometric session token is required.")
        return True
    if c in ("unlock", "unlock jarvis"):
        speak("Jarvis is already unlocked")
        return True
    if re.search(r"\b(update|improve|retrain|add lighting to)\b.*\bface\b", c):
        enroll_face(speak, update=True)
        return True
    if re.search(r"\b(enroll|register|scan)\b.*\bface\b", c):
        enroll_face(speak)
        return True
    if re.search(r"face (login|lock) (on|enable)|(enable|turn on) face (login|lock)", c):
        if _has_biometric_profile():
            st = load_json(SETTINGS_FILE, {})
            st["face_login"] = True
            save_json(SETTINGS_FILE, st)
            speak("ONNX biometric login is enabled.")
        else:
            speak("Please enroll your face first. Say: enroll my face.")
        return True
    if re.search(r"face (login|lock) (off|disable)|(disable|turn off) face (login|lock)", c):
        if not _require_unlocked_session("disable_biometric_login"):
            speak("Unlock JARVIS before changing biometric settings.")
            return True
        st = load_json(SETTINGS_FILE, {})
        st["face_login"] = False
        save_json(SETTINGS_FILE, st)
        speak("Face login is off")
        return True
    if re.search(r"\b(update|improve|retrain|add sample to)\b.*\bvoice\b", c):
        enroll_voice(speak, update=True)
        return True
    if re.search(r"\b(enroll|register|setup|set up|record|scan)\b.*\bvoice\b", c):
        enroll_voice(speak, update=False)
        return True
    if re.search(r"\b(test|verify|check)\b.*\bvoice\b", c):
        if not voice_auth.has_profile():
            speak("No voice profile enrolled yet. Say: enroll my voice.")
            return True
        if last_voice_audio["samples"] is None or (time.time() - last_voice_audio["ts"] > 20.0):
            speak("Say 'Jarvis, verify my voice' aloud into the microphone so I can check your voiceprint.")
            return True
        strict = (_get_voice_auth_mode() == "strict")
        res = voice_auth.verify(last_voice_audio["samples"], sample_rate=fs, strict=strict)
        pct = int(round(max(0.0, min(1.0, res["score"])) * 100))
        if res["ok"]:
            speak(f"Voice verified as Muhammad Ali ({pct}% match).")
        else:
            speak(f"Voice check did not match ({pct}% vs {int(res['threshold'] * 100)}% required).")
        return True
    if re.search(r"\b(reset|delete|clear)\b.*\bvoice(?:print| profile| lock)?\b", c):
        voice_auth.clear_profile()
        st = load_json(SETTINGS_FILE, {})
        st["voice_auth_mode"] = "off"
        save_json(SETTINGS_FILE, st)
        root.after(0, lambda: dashboard.refresh_active() if "dashboard" in globals() else None)
        speak("Voice profile deleted and voice guard turned off.")
        return True
    if re.search(r"\b(strict voice|voice (?:lock|guard|auth) strict)\b", c):
        if not voice_auth.has_profile():
            speak("Please enroll your voice first. Say: enroll my voice.")
            return True
        st = load_json(SETTINGS_FILE, {})
        st["voice_auth_mode"] = "strict"
        save_json(SETTINGS_FILE, st)
        root.after(0, lambda: dashboard.refresh_active() if "dashboard" in globals() else None)
        speak("Strict voice biometric guard is on. All voice commands now require your voice.")
        return True
    if re.search(r"\b(enable|turn on|activate)\b.*\bvoice (?:lock|guard|auth|biometrics?)\b|\bvoice (?:lock|guard|auth) (?:on|sensitive)\b", c):
        if not voice_auth.has_profile():
            speak("Please enroll your voice first. Say: enroll my voice.")
            return True
        st = load_json(SETTINGS_FILE, {})
        st["voice_auth_mode"] = "sensitive"
        save_json(SETTINGS_FILE, st)
        root.after(0, lambda: dashboard.refresh_active() if "dashboard" in globals() else None)
        speak("Voice biometric guard is on for sensitive commands.")
        return True
    if re.search(r"\b(disable|turn off|stop)\b.*\bvoice (?:lock|guard|auth|biometrics?)\b|\bvoice (?:lock|guard|auth) off\b", c):
        st = load_json(SETTINGS_FILE, {})
        st["voice_auth_mode"] = "off"
        save_json(SETTINGS_FILE, st)
        root.after(0, lambda: dashboard.refresh_active() if "dashboard" in globals() else None)
        speak("Voice biometric guard is off.")
        return True
    if re.search(r"\b(start|enable|turn on|activate|open)\b.*\b(hand control|hand mode|hand mouse|air mouse|gestures?(?: control)?)\b|"
                 r"\b(hand control|hand mode|gestures?(?: control)?)\s*(on|mode)\b|"
                 r"\bcontrol (?:everything |the )?(?:laptop |computer |pc )?by hand\b", c):
        start_hand_control(speak)
        return True
    if re.search(r"\b(stop|disable|turn off|exit|close|deactivate)\b.*\b(hand control|hand mode|hand mouse|air mouse|gestures?(?: control)?)\b|"
                 r"\b(hand control|hand mode|gestures?(?: control)?)\s*off\b", c):
        stop_hand_control(speak)
        return True
    if re.search(r"\b(push to talk|ptt mode|hold to speak)\b", c):
        _set_listening_mode("ptt")
        speak(f"Push-to-Talk mode active. Hold {ptt_monitor.hotkey_label()} whenever you want to talk.")
        return True
    if re.search(r"\b(wake word mode|normal listening mode)\b", c):
        _set_listening_mode("wake_word")
        speak("Wake-word listening mode active. Say Jarvis before commands.")
        return True
    if re.search(r"\b(start|enable|turn on|activate|enter)\b.*\b(friend mode|chat mode)\b|"
                 r"\b(friend mode|chat mode)\s*(on|mode)?$|\b(let's|lets) talk\b|\btalk (?:with me )?like a friend\b", c):
        _set_listening_mode("friend")
        speak("Hey Ali! Friend mode is on—just talk normally, no need to say Jarvis every time. What's on your mind?")
        return True
    if re.search(r"\b(stop|disable|turn off|exit|leave)\b.*\b(friend mode|chat mode)\b|"
                 r"\b(friend mode|chat mode)\s*off$|\b(assistant mode|normal mode|back to assistant)\b", c) \
            or (friend_mode["on"] and c in ("bye", "bye jarvis", "talk later", "stop talking")):
        _set_listening_mode("wake_word")
        speak("Got it Ali, back to wake-word mode. Just say Jarvis whenever you need me.")
        return True
    if re.search(r"\b(index|sync|scan|refresh)\b.*\b(files|documents|notes|pdfs?|rag)\b", c):
        st = rag.sync()
        speak(f"Indexed {st['files']} local files. Updated {st['updated']}.")
        return True
    if re.search(r"\b(add|pick|choose)\b.*\b(study folder|notes folder|folder to rag|folder)\b", c) and "folder" in c:
        add_study_folder(speak)
        return True
    if re.search(r"\b(offline mode|offline status|local model|ollama)\b", c):
        st = offline_llm.status()
        speak(f"Offline fallback is ready with {st['model']}." if st["available"]
              else "Offline fallback is standby. Install Ollama with a small model if you ever want offline AI.")
        return True
    if re.search(r"\b(reload|list|check)\b.*\bmcp\b", c):
        loaded = mcp_mgr.load()
        speak("Connected MCP servers: " + (", ".join(loaded) if loaded else "none configured yet in mcp_servers.json."))
        return True
    if re.search(r"\b(stop|disable|turn off)\b.*\b(proactive|check ins?|background alerts?)\b", c):
        proactive.enabled = False
        speak("Proactive background check-ins are off.")
        return True
    if re.search(r"\b(start|enable|turn on)\b.*\b(proactive|check ins?|background alerts?)\b", c):
        proactive.enabled = True
        speak("Proactive background check-ins are on.")
        return True
    if re.search(r"\b(check blockers|any blockers|smart blockers|calendar clashes)\b", c):
        found = proactive.evaluate_blockers(emit=False)
        if not found:
            speak("No blockers detected—calendar, tasks, and background jobs look clear.")
        else:
            speak(f"Found {len(found)} blocker{'s' if len(found) != 1 else ''}: " + " ".join(b["message"] for b in found[:3]))
        return True
    if "briefing" in c or c in ("good morning", "good evening", "wrap up my day", "daily wrap up") or "brief me" in c:
        mode = "evening" if any(w in c for w in ("evening", "night", "wrap up", "end of day")) else "morning"
        ts = parse_when(c)[0] if re.search(r"\b(set|every|daily)\b", c) and "briefing" in c else None
        if ts:
            add_reminder(ts, f"{mode.title()} briefing", kind="briefing", repeat=True)
            speak(f"Daily {mode} briefing set for " + time.strftime("%I:%M %p", time.localtime(ts)))
        else:
            morning_briefing(speak, mode=mode)
        return True
    if re.search(r"\b(unread|how many)\b.*\b(emails?|mails?|inbox)\b|\bcheck\b.*\bunread\b", c) \
            and not re.search(r"\b(send|summar[iy]ze|digest|brief)\b", c):
        read_email(speak)
        return True
    if re.search(r"\b(read|summar[iy]ze)\b.*\b(emails?|gmail|inbox|mail)\b", c) \
            and not re.search(r"\b(send|summar[iy]ze\s+unread|digest|brief|search)\b", c) \
            and not c.startswith("summarize unread"):
        read_email_on_page(speak)
        return True
    if (re.search(r"\b(open|show|go to|switch to|view)\b.*\b(emails?|gmail|inbox|mail)\b", c)
            or re.search(r"\b(emails?|gmail|mail)\s*(tab|page)\b", c)) and not re.search(r"\bsend\b", c):
        activate("Browser Agent", 5)
        open_email_page()
        speak("Opening your email page.")
        return True
    if ask and re.search(r"\b(calendar|schedule|agenda|appointments?|meetings?)\b", c) \
            and not re.search(r"\b(remind|set|add|create)\b", c):
        read_calendar(1 if "tomorrow" in c else 0, speak)
        return True
    if re.search(r"\b(start|turn on|enable)\b.*\bphone (control|link|remote|hub)\b|\bphone control on\b|^/phone$", c):
        start_phone_server(speak)
        root.after(0, show_phone_qr_popup)
        return True
    if c in ("show phone qr", "phone qr", "phone qr code", "connect my phone", "pair my phone", "scan phone qr"):
        root.after(0, show_phone_qr_popup)
        speak("Opening the Phone Companion QR code. Scan it with your phone camera on the same Wi-Fi.")
        return True
    if re.search(r"\b(start|enable|turn on)\b.*\btelegram\b", c):
        ok, info_tg = telegram_bridge.start()
        speak(("Telegram bot started as " + info_tg) if ok else ("Could not start Telegram bot: " + info_tg))
        return True
    if re.search(r"\b(stop|disable|turn off)\b.*\btelegram\b", c):
        telegram_bridge.stop()
        speak("Telegram bot stopped.")
        return True
    if re.search(r"\b(setup|configure|pair|open)\b.*\btelegram\b|^/telegram$", c):
        root.after(0, open_telegram_dialog)
        speak("Opening Telegram Remote Bridge settings.")
        return True
    if re.search(r"\b(stop|turn off|disable)\b.*\bphone (control|link|remote|hub)\b|\bphone control off\b", c):
        stop_phone_server(speak)
        return True
    if re.search(r"\b(ring|find|ping)\b.*\b(my\s+)?phone\b", c):
        if has_adb_device():
            run_adb(["shell", "input", "keyevent", "26"])
            run_adb(["shell", "cmd", "audio", "set-ringer-mode", "2"])
        if mobile_bridge.is_phone_connected():
            mobile_bridge.push_command("ring")
            speak("Ringing your phone now.")
        else:
            if not phone["server"]:
                start_phone_server(speak)
            else:
                mobile_bridge.push_command("ring")
                speak("Sent ring signal. Make sure the Jarvis Companion page is open on your phone.")
        return True
    m = re.match(r"^(?:call|phone call|dial)\s+([a-z0-9 +\-]+)$", c)
    if m:
        who = m.group(1).strip()
        key, info_ = find_contact(who)
        num = info_.get("phone") if info_ else (norm_phone(who) if re.search(r"\d{6,}", who) else None)
        if not num:
            speak(f"I don't have a phone number for {who}. Say: save contact {who} number, then digits.")
            return True
        if has_adb_device():
            ask_confirm(f"call {key or who} ({num})",
                        lambda n=num: (run_adb(["shell", "am", "start", "-a", "android.intent.action.CALL", "-d", f"tel:{n}"]),
                                       speak(f"Dialling {key or who} on your phone.")), speak, category="outbound_send")
        elif mobile_bridge.is_phone_connected():
            mobile_bridge.push_command("call", url=f"tel:{num}", label=key or who)
            speak(f"Sent call prompt for {key or who} to your phone.")
        else:
            speak("Connect your phone via Phone Companion or ADB first to trigger calls.")
        return True
    m = re.match(r"^send sms(?: to)?\s+([a-z0-9]+)\s+(?:saying|that says|that)?\s*(.+)$", c)
    if m:
        who, body = m.group(1).strip(), m.group(2).strip()
        key, info_ = find_contact(who)
        if not info_ or not info_.get("phone"):
            speak(f"I don't have a phone number for {who}.")
            return True
        mobile_bridge.push_command("sms", url=f"sms:{info_['phone']}?body={urllib.parse.quote(body)}", label=key or who)
        speak(f"Sent SMS draft for {key or who} to your phone.")
        return True
    if re.search(r"\b(take photo|snap photo|capture photo)\b.*\bphone\b|\bmobile camera\b", c):
        if mobile_bridge.is_phone_connected():
            mobile_bridge.push_command("camera")
            speak("Triggered camera capture on your phone.")
        else:
            speak("Open the Jarvis Companion page on your phone first.")
        return True
    if re.search(r"\b(phone notifications|missed calls|mobile alerts)\b", c):
        notes = mobile_bridge.notifications[:5]
        if not notes:
            speak("No phone notifications received yet.")
        else:
            speak("Latest phone alerts: " + "; ".join(f"{n['title']} {n['body']}" for n in notes))
        return True
    if re.search(r"\bphone dnd (on|off)\b|\b(?:enable|disable) phone dnd\b", c):
        on = "on" in c or "enable" in c
        if has_adb_device():
            ok, _ = run_adb(["shell", "cmd", "notification", "set_dnd", "priority" if on else "none"])
            speak(f"Phone Do Not Disturb turned {'on' if on else 'off'}." if ok else "ADB could not change DND.")
        else:
            speak("Phone DND control requires Android ADB connected over USB or Wi-Fi.")
        return True
    m = re.match(r"^(?:search memory|memory search|/memory)\s+(.+)$", c)
    if m:
        q = m.group(1).strip()
        hits = sem_mem.retrieve(q, k=5)
        if not hits:
            speak("Nothing matching found in your memory vault.")
        else:
            for h in hits:
                log(f"Memory [{h.get('date', '')}]: {h.get('text', '')}")
            speak("From memory: " + "; ".join(h["text"] for h in hits[:3]))
        return True
    if c in ("overdue tasks", "due tasks", "priority tasks", "high priority tasks"):
        today_iso = datetime.date.today().isoformat()
        pending = [t for t in tasks if not t.get("done")]
        if "overdue" in c:
            items = [t["text"] for t in pending if t.get("due") and t["due"] < today_iso]
            speak(("Overdue tasks: " + ", ".join(items)) if items else "You have no overdue tasks.")
        else:
            items = [t["text"] for t in pending if t.get("priority") == "high"]
            speak(("High priority tasks: " + ", ".join(items)) if items else "No high priority tasks right now.")
        return True
    if c in ("light mode", "light theme", "switch to light mode"):
        root.after(0, lambda: apply_theme("light"))
        speak("Switched to light theme.")
        return True
    if c in ("dark mode", "dark theme", "switch to dark mode"):
        root.after(0, lambda: apply_theme("dark"))
        speak("Switched to dark theme.")
        return True
    if c in ("/theme", "toggle theme"):
        nxt = "light" if theme_state["mode"] == "dark" else "dark"
        root.after(0, lambda m=nxt: apply_theme(m))
        speak(f"Switched to {nxt} theme.")
        return True
    m = re.match(r"^(?:set\s+)?(?:idle|auto)\s+lock(?:\s+(?:to|after))?\s+(\d+)\s*(?:m|min|mins|minutes?)?$", c)
    if m:
        mins = max(0, int(m.group(1)))
        _set_idle_lock_minutes(mins)
        speak(f"Idle auto-lock set to {mins} minute{'s' if mins != 1 else ''}." if mins > 0 else "Idle auto-lock disabled.")
        return True
    if c in ("disable idle lock", "turn off idle lock", "idle lock off", "disable auto lock"):
        _set_idle_lock_minutes(0)
        speak("Idle auto-lock disabled.")
        return True
    if c in ("enable idle lock", "turn on idle lock", "idle lock on", "enable auto lock"):
        cur = _get_idle_lock_minutes()
        mins = cur if cur > 0 else DEFAULT_IDLE_LOCK_MINUTES
        _set_idle_lock_minutes(mins)
        speak(f"Idle auto-lock enabled at {mins} minutes.")
        return True
    if re.search(r"\b(enable|start|turn on)\b.*\b(presence|walk ?away)\b|\bpresence (?:mode|guard) on\b", c):
        st = load_json(SETTINGS_FILE, {})
        st["presence_guard"] = True
        save_json(SETTINGS_FILE, st)
        presence_guard.reset()
        root.after(0, lambda: dashboard.refresh_active() if "dashboard" in globals() else None)
        speak(f"Presence guard enabled. Walk-away lock is {int(st.get('walkaway_seconds', 45))} seconds.")
        return True
    if re.search(r"\b(disable|stop|turn off)\b.*\b(presence|walk ?away)\b|\bpresence (?:mode|guard) off\b", c):
        st = load_json(SETTINGS_FILE, {})
        st["presence_guard"] = False
        save_json(SETTINGS_FILE, st)
        presence_guard.reset()
        root.after(0, lambda: dashboard.refresh_active() if "dashboard" in globals() else None)
        speak("Presence guard disabled.")
        return True
    m = re.match(r"^(?:set\s+)?walk\s*away(?:\s+lock)?(?:\s+(?:to|after))?\s+(\d+)\s*(?:s|sec|secs|seconds?)?$", c)
    if m:
        secs = max(15, int(m.group(1)))
        st = load_json(SETTINGS_FILE, {})
        st["presence_guard"] = True
        st["walkaway_seconds"] = secs
        save_json(SETTINGS_FILE, st)
        presence_guard.reset()
        root.after(0, lambda: dashboard.refresh_active() if "dashboard" in globals() else None)
        speak(f"Walk-away auto-lock set to {secs} seconds.")
        return True
    if re.search(r"\b(enable|turn on)\b.*\bsurfer lock\b|\bsurfer lock on\b", c):
        st = load_json(SETTINGS_FILE, {})
        st["surfer_autolock"] = True
        save_json(SETTINGS_FILE, st)
        root.after(0, lambda: dashboard.refresh_active() if "dashboard" in globals() else None)
        speak("Shoulder-surfer auto-lock enabled.")
        return True
    if re.search(r"\b(disable|turn off)\b.*\bsurfer lock\b|\bsurfer lock off\b", c):
        st = load_json(SETTINGS_FILE, {})
        st["surfer_autolock"] = False
        save_json(SETTINGS_FILE, st)
        root.after(0, lambda: dashboard.refresh_active() if "dashboard" in globals() else None)
        speak("Shoulder-surfer auto-lock disabled. Warnings and photos remain active.")
        return True
    if c in ("minimize to tray", "hide to tray", "go to tray", "background mode"):
        root.after(0, hide_to_tray)
        speak("Running in the system tray.")
        return True
    if re.search(r"\b(enable|turn on)\b.*\b(startup|start with windows)\b", c):
        ok = set_startup_enabled(True, os.path.abspath(__file__))
        speak("Windows startup enabled for Jarvis." if ok else "Could not update Windows startup setting.")
        return True
    if re.search(r"\b(disable|turn off)\b.*\b(startup|start with windows)\b", c):
        ok = set_startup_enabled(False, os.path.abspath(__file__))
        speak("Windows startup disabled for Jarvis." if ok else "Could not update Windows startup setting.")
        return True
    if c == "/briefing":
        morning_briefing(speak)
        return True
    if c == "/help":
        speak("Slash commands: /task, /note, /timer, /calc, /convert, /habit, /expense, /schedule, /snippet, /focus, /find, /health, /memory, /messages, /record, /phone, /vault, /briefing, /theme. Press Ctrl+K for Command Palette.")
        return True
    if c in ("my protected projects", "list protected projects", "show protected projects", "project vault", "/vault"):
        items = project_vault.list_summary()
        if not items:
            speak("No protected projects yet. Say: protect project, to encrypt a project folder with your face.")
        else:
            desc = "; ".join(f"{it['name']} ({'locked' if it['locked'] else 'unlocked'})" for it in items)
            log("Project Vault: " + desc)
            speak("Protected projects: " + desc + ".")
        return True
    if c in ("lock all projects", "lock my projects"):
        locked_names = []
        for it in project_vault.list_summary():
            if not it["locked"]:
                ok, _ = project_vault.lock_project(it["name"])
                if ok:
                    locked_names.append(it["name"])
        speak(("Locked projects: " + ", ".join(locked_names)) if locked_names else "All protected projects are already locked.")
        return True
    m = re.match(r"^(?:protect|encrypt|lock)\s+(?:a\s+|my\s+)?(?:project|folder)(?:\s+(.+))?$", c)
    if m:
        if not _has_biometric_profile():
            speak("Please enroll your encrypted face profile first. Say: enroll my face.")
            return True
        name = (m.group(1) or "").strip()
        if name:
            slug, entry = project_vault.find_entry(name)
            if entry:
                ok, msg = project_vault.lock_project(slug)
                speak(msg)
                return True
            hits = [h for h in find_on_laptop(name, project_dir=_BASE_DIR, max_results=5) if h.get("is_dir")]
            folder = hits[0]["path"] if hits else ""
        else:
            chosen = {"dir": ""}
            done = threading.Event()

            def _pick_proj():
                from tkinter import filedialog
                chosen["dir"] = filedialog.askdirectory(title="Select Project Folder to Lock (Face-Only)") or ""
                done.set()

            if threading.current_thread() is threading.main_thread():
                _pick_proj()
            else:
                root.after(0, _pick_proj)
                done.wait(120)
            folder = chosen["dir"].strip()
        if not folder or not os.path.isdir(folder):
            speak("No project folder selected or found.")
            return True
        ok_safe, err = project_vault.is_safe_target(folder)
        if not ok_safe:
            speak(err)
            return True
        def _lock_and_prune(fd=folder):
            speak(project_vault.register_and_lock(fd)[1])
            threading.Thread(target=rag.sync, daemon=True).start()

        ask_confirm(
            f"encrypt and lock project folder {os.path.basename(folder)}",
            _lock_and_prune,
            speak,
            category="credential_vault",
        )
        return True
    m = re.match(r"^(?:unlock|open)\s+(?:protected\s+)?project\s+(.+)$", c)
    if m:
        name = m.group(1).strip()
        slug, entry = project_vault.find_entry(name)
        if not entry:
            speak(f"No protected project named {name} found in vault.")
            return True
        speak(f"Look at the camera to verify your face before unlocking {entry['name']}.")
        if not verify_face(speak):
            speak(f"Face not verified. Access to {entry['name']} denied.")
            return True
        ok, res = project_vault.unlock_project(slug)
        if not ok:
            speak(res)
            return True
        try:
            subprocess.Popen(f'code "{res}"', shell=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            try:
                os.startfile(res)
            except Exception:
                pass
        speak(f"Unlocked and opened {entry['name']}. It will automatically re-lock when Jarvis closes.")
        return True
    if c in ("list routines", "my routines", "show routines", "routines"):
        items = routine_mgr.list_routines()
        if not items:
            speak("No routines saved yet. Open Productivity & Vault > Routines to build one.")
        else:
            speak("Saved routines: " + ", ".join(f"{r['name']} ({len(r.get('steps') or [])} steps)" for r in items))
        return True
    m = re.match(r"^(?:create|add|save|make)\s+routine\s+([a-z0-9 _-]+?)\s*(?::|\bto\b|\bwith\b)\s*(.+)$", c)
    if m:
        rname, rsteps = m.group(1).strip(), m.group(2).strip()
        ok, msg = routine_mgr.save_routine(rname, [f"{rname} routine", f"start {rname} routine"], rsteps)
        root.after(0, lambda: dashboard.refresh_active() if "dashboard" in globals() else None)
        speak(msg)
        return True
    m = re.match(r"^(?:delete|remove)\s+routine\s+(.+)$", c)
    if m:
        rname = m.group(1).strip()
        if not routine_mgr.get_routine(rname):
            speak(f"Routine '{rname}' not found.")
            return True

        def _do_del_rt(rn=rname):
            undo_mgr.record_state_snapshot([os.path.join(_BASE_DIR, "routines.json")], label=f"Delete routine {rn}")
            ok, msg = routine_mgr.delete_routine(rn)
            root.after(0, lambda: dashboard.refresh_active() if "dashboard" in globals() else None)
            speak(msg)

        ask_confirm(f"delete routine '{rname}'", _do_del_rt, speak, category="irreversible_wipe")
        return True
    if re.search(r"\b(local[- ]only|private mode)\s+(on|enable)\b|\b(enable|turn on)\b.*\b(local[- ]only|private mode)\b", c):
        privacy_ctrl.set_local_only(True)
        root.after(0, refresh_info)
        speak("Local-Only Private Mode is now ON. Cloud LLM, Whisper, Google STT, Edge TTS, and cloud vision are blocked.")
        return True
    if re.search(r"\b(local[- ]only|private mode)\s+(off|disable)\b|\b(disable|turn off)\b.*\b(local[- ]only|private mode)\b", c):
        privacy_ctrl.set_local_only(False)
        root.after(0, refresh_info)
        speak("Local-Only Private Mode is OFF. Hybrid Cloud and Local routing restored.")
        return True
    if c in ("privacy status", "privacy mode", "egress status"):
        ps = privacy_ctrl.status_summary()
        speak(f"Privacy mode: {'Local-Only' if ps['local_only'] else 'Cloud plus Local'}. Cloud calls {ps['cloud_calls']}, local calls {ps['local_calls']}, secrets redacted {ps['redactions']}.")
        return True
    matched_rt = routine_mgr.match_command(c)
    if matched_rt:
        ok, msg = routine_mgr.run_routine(matched_rt["name"], run_chain_any, speak)
        root.after(0, lambda: dashboard.refresh_active() if "dashboard" in globals() else None)
        if not ok:
            speak(msg)
        return True
    if re.search(r"\b(fix|solve|debug|diagnose|explain)\b.*\b(error|bug|issue|exception|crash)\b.*\b(screen|display|terminal|window)\b|\b(fix screen error|debug my screen)\b", c):
        activate("Research Agent", 10)
        res = screen_clip_ai.fix_screen_error()
        log("Screen Error Fixer:\n" + res["result"])
        speak(res["result"][:350])
        return True
    if re.search(r"\b(analyze|smart|check|explain|fix|translate|summarize|reply(?: to)?|draft reply(?: from)?)\b.*\bclipboard\b", c):
        action = (
            "fix" if "fix" in c else
            "explain" if "explain" in c else
            "translate" if "translate" in c else
            "summarize" if "summarize" in c else
            "reply" if "reply" in c else
            "auto"
        )
        activate("Research Agent", 8)
        res = screen_clip_ai.analyze_clipboard(action=action, copy_result=(action in ("reply", "translate")))
        log(f"Clipboard AI ({res['action']}):\n" + res["result"])
        speak(res["result"][:350])
        return True
    if c in ("/messages", "/messaging", "smart messaging", "open smart messaging", "auto responder", "open auto responder", "message scheduler"):
        root.after(0, lambda: (select_tab("Conversations"), dashboard.show_smart_messaging()))
        speak("Opening Smart Messaging and Auto-Responder.")
        return True
    if c in ("/gmail", "gmail setup", "email setup", "smtp setup", "imap setup", "configure gmail", "configure email", "setup gmail", "setup email"):
        root.after(0, open_gmail_setup_dialog)
        speak("Opening Gmail SMTP and IMAP setup.")
        return True
    if re.search(r"\b(test|check|verify)\b.*\b(email|gmail|smtp|imap)\b.*\b(connection|setup|protocol|protocols)?\b|^test (smtp|imap|email)$", c):
        activate("Research Agent", 6)
        res = test_email_protocols(_get_email_cfg())
        report = f"{res['smtp_msg']}\n{res['imap_msg']}"
        log("Email Protocol Test:\n" + report)
        speak(f"{res['smtp_msg']}. {res['imap_msg']}")
        return True
    m_es = re.match(r"^(?:search|find)\s+(?:emails?|gmail|inbox)\s+(?:from|about|for)?\s*(.+)$", c)
    if m_es:
        q = m_es.group(1).strip()
        activate("Research Agent", 8)
        res = messaging_hub.search_emails(query=q, limit=5)
        if not res["ok"]:
            speak(res.get("error") or "Could not search emails.")
        elif not res["items"]:
            speak(f"No emails found matching {q}.")
        else:
            brief = "; ".join(f"{it['sender']} ({it['subject']})" for it in res["items"][:4])
            log(f"Email Search '{q}' ({res['count']} match):\n" + brief)
            speak(f"Found {res['count']} email(s): {brief}")
        return True
    if re.search(r"\b(summar[iy]ze|digest|brief)\b.*\b(unread\s+)?emails?\b|\bemail\s+(summary|digest)\b", c):
        activate("Research Agent", 10)
        res = messaging_hub.summarize_unread_emails(limit=6)
        log("Email Summary:\n" + res["summary"])
        speak(res["summary"][:450])
        return True
    if re.search(r"\bsummar[iy]ze\b.*\b(thread|chat|conversation|whatsapp\s+messages?)\b", c):
        activate("Research Agent", 8)
        res = messaging_hub.summarize_thread(_get_clip_text())
        log("Thread Summary:\n" + res["summary"])
        speak(res["summary"][:450])
        return True
    if c in ("scheduled messages", "list scheduled messages", "show scheduled messages", "my scheduled messages", "message queue"):
        sched = messaging_hub.list_items(status="scheduled")
        if not sched:
            speak("You have no scheduled messages.")
        else:
            desc = "; ".join(
                f"{it['channel']} to {it['recipient']} at {time.strftime('%I:%M %p', time.localtime(float(it['send_at'])))}"
                for it in sched[:4]
            )
            speak(f"You have {len(sched)} scheduled message(s): {desc}.")
        return True
    m = re.match(r"^(?:cancel|clear|delete)\s+scheduled\s+(?:messages?|whatsapp|emails?)(?:\s+(?:to|for)\s+(.+))?$", c)
    if m:
        cnt = messaging_hub.cancel_by_recipient((m.group(1) or "").strip())
        root.after(0, lambda: dashboard.refresh_active() if "dashboard" in globals() else None)
        speak(f"Cancelled {cnt} scheduled message(s)." if cnt else "No matching scheduled messages found.")
        return True
    parsed_draft = parse_draft_voice_command(c)
    if parsed_draft:
        ch, who, instr = parsed_draft
        activate("Research Agent", 8)
        res = messaging_hub.draft_reply(
            incoming_text="" if instr else _get_clip_text(),
            channel=ch,
            contact_name=who,
            instruction=instr,
        )
        if not res["ok"]:
            speak(res.get("error") or "Could not draft a reply. Copy a message first or say what to reply.")
            return True
        ok_save, saved = messaging_hub.save_draft(
            res["channel"], res["recipient"], res["body"], subject=res.get("subject", ""), target=res.get("target", "")
        )
        root.after(0, lambda: dashboard.refresh_active() if "dashboard" in globals() else None)
        log(f"Smart Draft ({res['channel']} -> {res['recipient']}):\n" + (f"Subject: {res['subject']}\n" if res.get("subject") else "") + res["body"])
        if res.get("target"):
            draft_id = saved["id"] if ok_save and isinstance(saved, dict) else None
            ask_confirm(
                f"send this {res['channel']} draft to {res['recipient']}: {res['body'][:160]}",
                lambda r=res, did=draft_id: speak(messaging_hub.send_item_now(r["channel"], r["recipient"], r["body"], subject=r.get("subject", ""), target=r.get("target", ""), item_id=did)[1]),
                speak,
                category="outbound_send",
            )
        else:
            speak(f"Saved {res['channel']} draft for {res['recipient']}: {res['body'][:220]}")
        return True
    parsed_sched = parse_schedule_voice_command(c)
    if parsed_sched:
        ch, who, when_expr, body = parsed_sched
        ts, err = parse_schedule_time(when_expr)
        if not ts:
            speak(err)
            return True
        r_name, r_target = messaging_hub.resolve_recipient(ch, who)
        if not r_target:
            need = "email address" if ch == "email" else "phone number"
            speak(f"I do not have a {need} for {who}. Add it in Contacts first.")
            return True
        when_str = time.strftime("%b %d at %I:%M %p", time.localtime(ts))

        def _commit_sched(c_ch=ch, c_who=r_name or who, c_body=body, c_ts=ts, c_tgt=r_target, c_ws=when_str):
            ok_s, res_s = messaging_hub.schedule_message(c_ch, c_who, c_body, c_ts, target=c_tgt)
            root.after(0, lambda: dashboard.refresh_active() if "dashboard" in globals() else None)
            speak(f"Scheduled {c_ch} to {c_who} for {c_ws}." if ok_s else str(res_s))

        ask_confirm(f"schedule {ch} to {r_name or who} for {when_str}: {body[:120]}", _commit_sched, speak, category="outbound_send")
        return True
    return False


def auto_start():
    """Always-listening mode: start listening as soon as the window opens (JARVIS_AUTOSTART=0 turns it off)."""
    if os.getenv("JARVIS_AUTOSTART", "1") == "1" and not running:
        toggle()


# ================= FEATURE MODULES: every file in the features folder is loaded =================
import types

PROJECT_DIR = _BASE_DIR
FEATURES_DIR = os.path.join(_RESOURCE_DIR, "Features")
DOCS_DIR = os.path.join(os.path.expanduser("~"), "Documents", "Jarvis")
loaded_features = {}


def extract_json(text):
    """Pull a JSON list or dict out of an AI answer (it may add words around it)."""
    if not text:
        return None
    starts = [p for p in (text.find("["), text.find("{")) if p >= 0]
    end = max(text.rfind("]"), text.rfind("}"))
    if not starts or end < 0:
        return None
    try:
        return json.loads(text[min(starts):end + 1])
    except Exception:
        return None


def _make_api():
    api = types.SimpleNamespace()
    api.chat = lambda prompt, system=None: groq_chat(
        ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}])
    api.json_from = extract_json
    api.log = lambda text: log(text)
    api.activate = lambda *a, **k: activate(*a, **k)
    api.load_json = lambda name, default=None: load_json(os.path.join(PROJECT_DIR, name), default)
    api.save_json = lambda name, data: save_json(os.path.join(PROJECT_DIR, name), data)
    api.project_dir, api.docs_dir = PROJECT_DIR, DOCS_DIR
    api.reply_language = lambda: user_lang["reply"]
    api.add_reminder = lambda *a, **k: add_reminder(*a, **k)
    api.reminders = reminders
    api.save_reminders = lambda: save_json(REMINDERS_FILE, reminders)
    api.ask_confirm = lambda *a, **k: ask_confirm(*a, **k)
    api.record_state_snapshot = lambda names, label="State snapshot": undo_mgr.record_state_snapshot(
        [n if os.path.isabs(n) else os.path.join(PROJECT_DIR, n) for n in names], label=label
    )
    api.undo_last = lambda: undo_mgr.undo_last()
    api.describe_screen = lambda *a, **k: describe_screen(*a, **k)
    api.take_screenshot = lambda: take_screenshot()
    api.web_research = lambda q: web_research(q)
    api.type_text = lambda t: type_text(t)
    api.hotkey = lambda *k: hotkey(*k)
    api.press_key = lambda k: press_key(k)
    api.add_task = lambda t: add_task(t)
    api.tasks = tasks
    api.calendar_events = calendar_events
    return api


features_api = None


def load_features():
    """Load features/*.py. A file that fails to load is skipped; the others keep working."""
    global features_api
    import importlib.util
    features_api = _make_api()
    try:
        os.makedirs(DOCS_DIR, exist_ok=True)
    except Exception:
        pass
    if not os.path.isdir(FEATURES_DIR):
        print("No features folder found at", FEATURES_DIR)
        return
    for fn in sorted(os.listdir(FEATURES_DIR)):
        if not fn.endswith(".py") or fn.startswith("_") or fn.startswith("test_"):
            continue
        try:
            spec = importlib.util.spec_from_file_location("jarvis_feature_" + fn[:-3], os.path.join(FEATURES_DIR, fn))
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            if hasattr(mod, "handle"):
                loaded_features[getattr(mod, "NAME", fn[:-3])] = mod
        except Exception as e:
            print("Feature", fn, "could not load:", repr(e))
    print("Features loaded:", ", ".join(loaded_features) or "none")


def run_features(command, speak):
    c = command.strip()
    if c in ("list features", "what features are loaded", "show features"):
        speak("Loaded features: " + (", ".join(loaded_features) or "none"))
        return True
    m = re.match(r"^help (?:with|for) (\w+)$", c)
    if m and m.group(1) in loaded_features:
        speak("For " + m.group(1) + " you can say: " + ". ".join(getattr(loaded_features[m.group(1)], "HELP", [])[:4]))
        return True
    for name, mod in sorted(loaded_features.items(), key=lambda kv: getattr(kv[1], "PRIORITY", 0), reverse=True):
        try:
            if mod.handle(command, speak, features_api):
                return True
        except Exception as e:
            print("Feature", name, "error:", repr(e))
            speak("Sorry, the " + name + " feature had a problem")
            return True
    return False


# ---------- listening helpers: fix words that speech recognition mishears ----------
_WAKE_SKIP = ("hey", "ok", "okay", "hi", "start", "stop", "open", "close", "play", "search")
_WAKE_RE = re.compile(
    r"(?:\b(?:hey|ok|okay|hi)\s+)?(?:" + "|".join(re.escape(w) for w in WAKE_WORDS) + r")(?:\s*[,.:;!?]+)?",
    re.IGNORECASE,
)
_POLITE_RE = re.compile(
    r"^(?:(?:can|could|would) you\s+(?:please\s+|kindly\s+)?|(?:please|kindly)\s+|"
    r"(?:can|could|would) you\s+(?=(?:open|launch|start|stop|end|cancel|set|search|google|play|close|"
    r"show|read|list|make|create|take|tell|give|explain|translate|summarize|remember|forget|check|"
    r"turn|increase|decrease|pause|resume)\b))+",
    re.IGNORECASE,
)


def fuzzy_wake(word):
    word = re.sub(r"[^a-z]", "", word.lower())
    if not word:
        return False
    return difflib.SequenceMatcher(None, word, "jarvis").ratio() >= 0.72 or word in (
        "service", "jarvis", "travis", "jervis", "harvest", "garvis", "charvis", "jarves", "jarvi", "drivers")


def has_wake(text):
    t = (text or "").lower().strip()
    if not t:
        return False
    if any(w in t for w in WAKE_WORDS):
        return True
    words = [w for w in t.split()[:4] if w.strip(" ,.!?\u0964\u06d4") not in ("hey", "ok", "okay", "hi")]
    for w in words[:2]:
        clean = re.sub(r"[^a-z]", "", w)
        if clean and clean not in _WAKE_SKIP and fuzzy_wake(clean):
            return True
    return False


def strip_wake(text):
    t = _WAKE_RE.sub(" ", (text or "").lower())
    t = re.sub(r"\s+", " ", t).strip(" ,.!?\u0964\u06d4")
    words = t.split()
    while words and words[0].strip(" ,.!?\u0964\u06d4") in ("hey", "ok", "okay"):
        words.pop(0)
    # a mis-heard wake word ("service", "travis") at the very start is removed too
    if words:
        clean = re.sub(r"[^a-z]", "", words[0])
        if clean and clean not in _WAKE_SKIP and fuzzy_wake(clean):
            words = words[1:]
    out = " ".join(words).strip(" ,.!?\u0964\u06d4")
    return _POLITE_RE.sub("", out).strip(" ,.!?\u0964\u06d4")


# words the recogniser often gets wrong -> what the user really said
FIXES = [
    (r"\b(?:pomo\s*d[aoe]r[aoei]?|pomo\s*door|pomo\s*dora|promo\s*d[aoe]r[aoei]?|promo\s*door|"
     r"poor?\s*mod[aoe]r[aoei]?|bomb\s*a?\s*d[aoe]r[aoei]?|coma\s*d[aoe]r[aoei]?|"
     r"tom[ao]\s*d[aoe]r[aoei]?|com[ao]\s*d[aoe]r[aoei]?|p[ao]m[aoei]d[aoe]r[aoei]?|"
     r"prom[ao]d[aoe]r[aoei]?|pomodor)\b", "pomodoro"),
    (r"\b(start|stop|end|cancel|set|begin|open)\s+(?:(?:a|the)\s+)?promoter(?:\s+of)?\b", r"\1 pomodoro"),
    (r"^(?:(?:a|the)\s+)?promoter(?:\s+of)?(?:\s+timer)?$", "pomodoro"),
    (r"\bpromoter\s+timer\b", "pomodoro timer"),
    (r"\bpomo\b", "pomodoro"),
    (r"\b(start|stop|end|cancel|set|begin|open)\s+(?:(?:a|the)\s+)?promo\b", r"\1 pomodoro"),
    (r"^(?:(?:a|the)\s+)?promo(?:\s+timer)?$", "pomodoro"),
    (r"\bpromo\s+timer\b", "pomodoro timer"),
    (r"\b(start|stop|end|cancel|set|begin|open)\s+(?:(?:a|the)\s+)?(?:tomato|tomorrow)\s+timer\b", r"\1 pomodoro timer"),
    (r"\b(flash ?cards?|flesh cards?|flash guards?)\b", "flashcards"),
    (r"\b(spread sheet|accel sheet)\b", "spreadsheet"),
    (r"\b(whats ?app|watsapp|whatsapp)\b", "whatsapp"),
    (r"\b(open|launch|start|check|message|send)\s+(?:what's up|what sup)\b", r"\1 whatsapp"),
    (r"\b(you ?tube|u tube|youtub)\b", "youtube"),
    (r"\b(open|launch|start) (?:crome|krome|crown|chrome)\b", r"\1 chrome"),
    (r"\b(note ?pad|not pad|nodepad)\b", "notepad"),
    (r"\b(screen ?shot|screen shoot|screen short)\b", "screenshot"),
    (r"\b(wake up|wakeup|wake-up)\b", "wake up"),
    (r"\b(volume app|volume op|volume of)\b", "volume up"),
    (r"\btime are\b", "timer"),
    (r"\b(go to sleep|go to slip|go to sleeve)\b", "go to sleep"),
    (r"\b(hand|and)\s+(?:mood|mode)\b", "hand mode"),
    (r"\bfriend\s+mood\b", "friend mode"),
    (r"\band\s+control\b", "hand control"),
    (r"\b(good mourning|good morning)\b", "good morning"),
    (r"^\s*closet\s*$", "close it"),
    (r"^\s*(?:positive|pass (?:it|this)|purchase)\s*$", "pause it"),
    (r"^\s*top\s+it\s*$", "stop it"),
]
KNOWN_STARTS = ("open", "play", "search", "type", "write", "close", "scroll", "volume", "brightness", "start",
                "stop", "end", "make", "create", "take", "set", "remind", "add", "show", "read", "what", "who",
                "tell", "how", "explain", "translate", "quiz", "i spent", "spent", "lock", "go to", "good morning",
                "which", "find", "click", "send", "save", "copy", "paste", "undo", "new", "next", "pause", "resume",
                "mute", "unmute", "weather", "screenshot", "battery", "enroll", "summarize", "remember", "forget",
                "done", "cancel", "unlock", "wake", "list", "help", "my", "delete", "press", "minimize", "maximize",
                "switch", "refresh", "zoom", "full", "skip", "turn", "gesture", "hand", "control", "air", "friend",
                "chat", "let's", "yes", "no", "right", "correct", "pomodoro", "flashcards", "budget", "expenses",
                "calculate", "compute", "solve", "convert", "habit", "schedule", "block", "log", "focus", "work",
                "study", "night", "ring", "call", "dial", "phone", "pc", "system", "wifi", "clipboard", "organize",
                "sleep", "hibernate", "light", "dark", "overdue", "priority", "protect", "encrypt", "/")


def _fuzzy_fix_tokens(text):
    """Repair near-miss spellings of key command words without altering unrelated words."""
    out = []
    for tok in text.split():
        clean = re.sub(r"[^a-z]", "", tok)
        if len(clean) >= 5 and (
            clean.startswith(("pomo", "pama", "pomad", "pomed", "pomid"))
            or difflib.SequenceMatcher(None, clean, "pomodoro").ratio() >= 0.78
        ):
            out.append("pomodoro")
        else:
            out.append(tok)
    return " ".join(out)


def fix_command(text):
    """Repair common mis-hearings so that commands match."""
    t = re.sub(r"\s+", " ", (text or "").lower()).strip(" ,.!?\u0964\u06d4")
    t = _POLITE_RE.sub("", t).strip(" ,.!?\u0964\u06d4")
    for pat, rep in FIXES:
        t = re.sub(pat, rep, t)
    t = _fuzzy_fix_tokens(t)
    # re-run regex fixes once in case token repair exposed a phrase (e.g. "pomo timer" -> "pomodoro timer")
    for pat, rep in FIXES[:9]:
        t = re.sub(pat, rep, t)
    return re.sub(r"\s+", " ", t).strip()


def looks_known(command):
    c = fix_command(command)
    return c.startswith(KNOWN_STARTS) or c in ("", "stop", "top", "enter", "send", "mute", "unmute")


CHAIN_RE = re.compile(r"\s*(?:,\s*)?\b(?:and then|and also|after that|then|and)\b\s+", re.IGNORECASE)
START_WORDS = ("open", "play", "search", "google", "type", "write", "press", "scroll", "close", "go to",
               "take", "set", "turn", "increase", "decrease", "volume", "mute", "minimize", "maximize",
               "switch", "lock", "remind", "add", "click", "send", "show", "tell", "what", "who", "weather",
               "screenshot", "copy", "paste", "save", "new", "next", "start", "launch", "find", "read",
               "summarize", "remember", "brightness", "whatsapp", "message", "email", "pause", "stop")


def split_commands(command):
    """'open google and play music' -> ['open google', 'play music'].
    A part is only split off when it starts like a real command, so
    'search salt and pepper recipe' stays in one piece."""
    if command.startswith(("remember", "type ", "write ", "search ", "google ", "tell me about", "who is", "who was",
                           "remind me", "send ", "message ", "whatsapp ", "email ", "add task", "new task",
                           "save snippet", "schedule ", "add habit", "calculate ", "/note ", "/task ", "/snippet ")):
        return [command]
    pieces = CHAIN_RE.split(command)
    parts = []
    for piece in pieces:
        piece = piece.strip(" ,.")
        if not piece:
            continue
        if parts and not piece.startswith(START_WORDS):
            parts[-1] = parts[-1] + " and " + piece  # not a new command: glue it back
        else:
            parts.append(piece)
    return parts or [command]


def split_open_and_do(part):
    """'open google play something' (no 'and' said) -> ['open google', 'play something']."""
    m = re.match(r"^(open (?:google|youtube|chrome|notepad|calculator|whatsapp|spotify|word|excel))\s+((?:play|search|type|write|scroll|click|find)\b.+)$", part)
    return [m.group(1), m.group(2)] if m else [part]


def run_chain(command, speak, stt_ms=0.0):
    """Run each part of a spoken request in order, tracking multi-step progress in LivePlanner."""
    parts = []
    for piece in split_commands(command):
        parts += split_open_and_do(piece)
    multi = len(parts) > 1
    step_ids = []
    if multi:
        step_ids = live_planner.begin_plan(command[:48], parts)
    for n, part in enumerate(parts):
        if not running or agent_stop["flag"]:
            break
        sid = step_ids[n] if n < len(step_ids) else None
        if sid:
            live_planner.start_step(part, tool_name="chain")
        ok = True
        try:
            handle(part, speak, stt_ms=(stt_ms if n == 0 else 0.0))
        except Exception as exc:
            ok = False
            log(f"Chain step error [{part}]: {exc}")
        if sid:
            live_planner.finish_step(sid, ok=ok)
        if n < len(parts) - 1 and part.startswith(("open", "launch", "start")):
            time.sleep(CTX_WAIT.get(get_ctx(), 2.5))  # let the app or page finish opening


def handle(command, speak, tracker=None, stt_ms=0.0):
    global running
    from core.latency_telemetry import TurnLatencyTracker

    owns_tracker = tracker is None
    if tracker is None:
        tracker = TurnLatencyTracker(route="shortcut")
    if stt_ms:
        tracker.record_ms("stt", stt_ms)
    raw_speak = speak

    def _speak_tracked(text):
        with tracker.stage("tts"):
            raw_speak(text)

    speak = _speak_tracked
    try:
        if not _require_unlocked_session(f"handle:{command[:24]}"):
            speak("Biometric session locked or expired. Look at the camera and say Jarvis unlock.")
            return
        lookup = re.match(r"^(tell me about|who is|who was)\s+(.+)$", command)
        corr = re.match(r"^(no[, ]+i meant|no[, ]+i mean|that is wrong[, ]+|that's wrong[, ]+|wrong[, ]+it is|correction[, ]+)\s*(.+)$", command)

        if "event laga" in command or "calendar me" in command:
            add_calendar_event_local("Meeting", 1, "05:00 PM")
            speak("Ho gaya, kal ka event laga diya hai")
            return

        if corr and last_turn["user"]:
            add_correction(last_turn["reply"] or last_turn["user"], corr.group(2).strip())
            speak("Thanks, I have learned that")
            return
        if command in ("what have you learned", "what did you learn", "what do you know about me") or is_memory_query(command):
            mem_hits = sem_mem.format_for_prompt(command, k=6) if "sem_mem" in globals() and sem_mem else ""
            facts = "; ".join(memory["facts"][-6:]) or "nothing yet"
            habits = ", ".join(top_habits(3)) or "nothing yet"
            if mem_hits:
                speak(f"From memory: {mem_hits}")
            else:
                speak("I know: " + facts + ". Your favourite commands: " + habits)
            return
        if command in ("stop that", "stop it", "cancel that", "emergency stop"):
            agent_stop["flag"] = True
            _voice_turn_ctrl.cancel(reason="voice_stop")
            speak("Stopped")
            return
        # Deterministic local intent fast-path (avoids waiting on LLM reasoning when confidence is high)
        try:
            fast_intent = resolve_intent(command, known_apps=list(APP_MAP.keys()), folders=list(SAFE_FOLDERS.keys()))
            if fast_intent.intent == "undo" and fast_intent.score >= 0.9:
                res = undo_mgr.undo_last()
                if res.get("ok"):
                    _reload_state_after_undo(res.get("restored_paths") or [])
                speak(res.get("message") or "Nothing to undo.")
                return
            if fast_intent.ambiguous and fast_intent.clarification:
                speak(fast_intent.clarification)
                return
        except Exception as fast_exc:
            log(f"Fast intent check warning: {fast_exc}")
        if smart_features(command, speak):
            return
        if run_features(command, speak):
            return
        if context_command(command, speak):
            return
        if extra_features(command, speak):
            return
        if control_laptop(command, speak):
            return
        if command.startswith(("add task", "new task", "add a task")):
            text = re.sub(r"^(add a task|add task|new task)\s*(to|for|that)?\s*", "", command).strip()
            if text:
                activate("Task Agent")
                add_task(text)
                speak("Task added: " + text)
            else:
                speak("What task should I add?")
        elif command.startswith(("done ", "finish ", "complete ", "mark done")):
            text = re.sub(r"^(mark done|done|finish|complete)\s*(task)?\s*", "", command).strip()
            got = finish_task(text)
            speak("Marked as done: " + got if got else "I could not find that task")
        elif "clear tasks" in command or "clear all tasks" in command:
            def _do_clear_tasks():
                undo_mgr.record_state_snapshot([TASKS_FILE], label="Clear all tasks")
                tasks.clear()
                save_tasks()
                root.after(0, refresh_tasks)
                speak("All tasks cleared")
            ask_confirm("clear all tasks", _do_clear_tasks, speak, category="irreversible_wipe")
        elif "my tasks" in command or "show tasks" in command or "list tasks" in command:
            pending = [t["text"] for t in tasks if not t["done"]]
            speak("You have " + str(len(pending)) + " pending tasks. " + ". ".join(pending) if pending
                  else "You have no pending tasks")
        elif command.startswith("open ") and open_app(command[5:]):
            activate("System Agent", 4)
            speak("Opening " + command[5:].strip())
        elif "screenshot" in command:
            activate("System Agent", 4)
            path = take_screenshot()
            speak("Screenshot saved in your Pictures folder" if path else "Sorry, I could not take a screenshot")
        elif "volume up" in command or "louder" in command:
            activate("System Agent", 3)
            for _ in range(5):
                press_key("volumeup")
            speak("Volume increased")
        elif "volume down" in command or "quieter" in command:
            activate("System Agent", 3)
            for _ in range(5):
                press_key("volumedown")
            speak("Volume decreased")
        elif command in ("mute", "unmute") or "mute the" in command:
            activate("System Agent", 3)
            press_key("volumemute")
            speak("Done")
        elif "weather" in command:
            activate("Research Agent", 6)
            w = get_weather()
            speak("It is " + w["temp"] + " degrees and " + w["desc"] + " in " + w["city"] if w
                  else "I could not get the weather right now")
        elif "forget everything" in command or "wipe all memory" in command:
            def _do_wipe_memory():
                activate("Memory Agent")
                undo_mgr.record_state_snapshot([MEMORY_FILE], label="Forget everything")
                memory["facts"] = []
                memory["habits"] = {}
                memory["corrections"] = []
                memory["semantic"] = []
                memory["last_chat"] = []
                history.clear()
                save_memory(memory)
                speak("Okay, I have forgotten everything. You can undo this rollback if needed.")
            ask_confirm("forget everything and wipe Jarvis memory", _do_wipe_memory, speak, category="irreversible_wipe")
        elif "remember" in command:
            activate("Memory Agent")
            fact = command.split("remember", 1)[1].strip()
            if fact:
                sem_mem.add(fact, kind="fact")
                speak("Okay, I will remember that")
            else:
                speak("What should I remember?")
        elif command.startswith("play "):
            activate("Browser Agent", 5)
            query = command[5:].replace("on youtube", "").strip()
            if query:
                speak("Playing " + query + " on YouTube")
                play_on_youtube(query)
                set_ctx("youtube")
            else:
                speak("What should I play?")
        elif command.startswith("search ") or command.startswith("google "):
            activate("Browser Agent", 5)
            query = re.sub(r"^(google )?search( for)?\s*", "", command)
            query = re.sub(r"^google\s+", "", query).replace("on google", "").strip()
            if query:
                speak("Searching Google for " + query)
                webbrowser.open("https://www.google.com/search?q=" + urllib.parse.quote(query))
                set_ctx("browser")
                activate("Research Agent", 10)
                answer = web_research(query)
                speak(answer if answer else "I opened Google for you, but I could not read the results.")
            else:
                speak("What should I search for?")
        elif lookup and not lookup.group(2).startswith(("my ", "your ")):
            activate("Research Agent", 6)
            summary = wiki_summary(lookup.group(2).strip())
            if summary:
                speak(summary)
            else:
                answer_with_research(command, speak)
        elif is_time_query(command):
            activate("System Agent")
            speak("The time is " + datetime.datetime.now().strftime("%I:%M %p"))
        elif is_short_direct_command(command, max_words=6) and command.strip().lower() in ("youtube", "open youtube", "launch youtube"):
            activate("Browser Agent", 4)
            speak("Opening YouTube")
            webbrowser.open("https://www.youtube.com")
            set_ctx("youtube")
        elif is_short_direct_command(command, max_words=6) and command.strip().lower() in ("open google", "launch google", "google"):
            activate("Browser Agent", 4)
            speak("Opening Google")
            webbrowser.open("https://www.google.com")
            set_ctx("browser")
        elif command in ("stop", "top", "exit", "stop jarvis", "stop listening", "quit jarvis"):
            speak("Talk soon Ali, take care!")
            running = False
            friend_mode["on"] = False
            friend_mode["chat_until"] = 0.0
            root.after(0, _sync_friend_btn)
            root.after(0, lambda: hud_view.refresh_dynamic() if "hud_view" in globals() else None)
            root.after(0, refresh_info)
        elif looks_like_action(command) or re.search(r"\b(my files|my notes|my pdf|my documents|on screen|error on)\b", command):
            answer_with_agent(command, raw_speak, tracker=tracker)
        else:
            answer_with_agent(command, raw_speak, tracker=tracker)
    finally:
        if owns_tracker:
            tracker.emit(log_fn=log, log_path=os.path.join(_BASE_DIR, "logs", "voice_latency.jsonl"))


def clean_for_speech(text):
    """clean_for_speech: make a reply easy to listen to. Code is not read, long text is shortened."""
    return polish_for_speech(text, max_chars=420)


def _sync_friend_btn():
    try:
        if "hud_view" in globals():
            hud_view.refresh_dynamic()
        if "dashboard" in globals() and dashboard.active_tab in ("AI Voice", "Conversations"):
            dashboard.refresh_active()
    except Exception:
        pass


def toggle_friend_mode():
    nxt = "wake_word" if friend_mode["on"] else "friend"
    _set_listening_mode(nxt)
    if friend_mode["on"]:
        log("Jarvis: Friend mode is on — just talk naturally without saying Jarvis.")
        if running:
            speak_queue.append("Hey Ali! Friend mode is on, talk to me anytime.")
    else:
        log("Jarvis: Friend mode is off.")


def _friendly_greeting():
    h = datetime.datetime.now().hour
    last_user = next((m["content"] for m in reversed(memory.get("last_chat", [])) if m.get("role") == "user"), "")
    if 5 <= h < 12:
        base = "Morning Ali! Good to hear from you. How are you feeling today?"
    elif 12 <= h < 17:
        base = "Hey Ali, good afternoon! What are we up to today?"
    elif 17 <= h < 22:
        base = "Hey Ali, good evening! How was your day?"
    else:
        base = "Hey Ali, still up late? I'm right here—what's on your mind?"
    if last_user and len(last_user) > 12:
        return base
    return base


def _speak_edge(spoken, noise_level=None):
    """Stream neural TTS in memory via Edge-TTS + Qt PCM decode + sounddevice with echo-gated barge-in."""
    if not privacy_ctrl.can_use_cloud("edge_tts"):
        return False
    try:
        import edge_tts  # noqa: F401
    except Exception:
        return False
    if tts_stop.is_set():
        return True
    privacy_ctrl.record_egress("Edge TTS", "cloud", "tts", len(spoken.encode("utf-8")), 0, False)
    voice_candidates = select_edge_voices(spoken, preferred_en=EDGE_VOICE)

    try:
        pcm = np.zeros(0, dtype="int16")
        for voice in voice_candidates:
            if tts_stop.is_set():
                return True
            try:
                mp3_bytes = tts_player.synthesize_edge_bytes(spoken, voice, rate="+4%", stop_event=tts_stop, timeout_s=6.0)
                n_mp3 = len(mp3_bytes) if mp3_bytes else 0
                if n_mp3 >= 100:
                    pcm = tts_player.decode_mp3_bytes(mp3_bytes)
                    n_pcm = len(pcm)
                    if n_pcm > 0:
                        break
                    log(f"TTS fallback: {voice} mp3_bytes={n_mp3} pcm_samples={n_pcm} backend={getattr(tts_player, 'last_decoder_backend', 'none')} error={getattr(tts_player, 'last_decode_error', '')}")
                else:
                    log(f"TTS fallback: {voice} mp3_bytes={n_mp3} pcm_samples=0 error=empty_audio")
            except Exception as ve:
                log(f"TTS fallback: {voice} mp3_bytes=0 pcm_samples=0 error={type(ve).__name__}:{ve}")

        if len(pcm) == 0:
            return False
        if tts_stop.is_set():
            return True

        barge_done = threading.Event()
        if _is_barge_in_enabled() and noise_level:
            run_echo_gated_barge_in(
                stop_event=tts_stop,
                done_event=barge_done,
                noise_level=noise_level,
                speaker_rms_fn=tts_player.current_speaker_rms,
                on_interrupt=stop_speaking,
                captured_queue=_barge_in_queue,
                vad=adaptive_vad,
                fs=fs,
                mic_lock=mic_capture_lock,
                sd_mod=sd,
                is_running_fn=lambda: running,
            )

        try:
            return tts_player.play_pcm(pcm, tts_stop, sd_mod=sd, block_ms=40)
        finally:
            barge_done.set()
    except Exception as e:
        print("edge-tts stream error:", repr(e))
        return False


def worker():
    engine = pyttsx3.init()
    r = sr.Recognizer()
    r.operation_timeout = 12

    voices = engine.getProperty("voices")
    default_voice = engine.getProperty("voice")
    voice_warned = {}
    engine.setProperty("rate", 175)

    def voice_for(kind):
        for v in voices:
            if kind in (v.name or "").lower():
                return v.id
        return None

    def speak(text):
        log("Jarvis: " + text)
        if tts_stop.is_set() or tts_muted["on"]:
            return
        spoken = clean_for_speech(text)
        if not spoken:
            return
        with _speak_lock:
            if tts_stop.is_set() or tts_muted["on"]:
                return
            audio_meter["speaking"] = True
            audio_meter["phase"] = "executing"
            try:
                if _speak_edge(spoken, noise.get("level")):
                    if not tts_stop.is_set():
                        time.sleep(0.12)
                    return
                kind = ("hindi" if re.search(r"[\u0900-\u097F]", spoken)
                        else "urdu" if re.search(r"[\u0600-\u06FF]", spoken) else None)
                if kind:
                    vid = voice_for(kind)
                    if not vid:
                        if not voice_warned.get(kind):
                            voice_warned[kind] = True
                            log("Note: no " + kind.title() + " voice is installed in Windows, so I can only show this reply. "
                                "Add one in Settings > Time and language > Speech.")
                        engine.setProperty("voice", default_voice)
                        spoken = "I have written the answer on the screen."
                    else:
                        engine.setProperty("voice", vid)
                else:
                    engine.setProperty("voice", default_voice)
                # pyttsx3 can get stuck after the first sentence on Windows; a fresh engine each time is reliable
                try:
                    import pythoncom
                    pythoncom.CoInitialize()
                except Exception as exc:
                    print(f"pythoncom CoInitialize warning: {exc}")
                try:
                    fresh = pyttsx3.init()
                    fresh.setProperty("rate", 175)
                    chosen = engine.getProperty("voice")
                    fresh.setProperty("voice", chosen)
                    fresh.say(spoken)
                    fresh.runAndWait()
                    try:
                        fresh.stop()
                    except Exception as stop_exc:
                        print(f"pyttsx3 stop warning: {stop_exc}")
                    del fresh
                except Exception as e:
                    log(f"TTS fallback error (pyttsx3): {e}")
                    try:
                        engine.say(spoken)
                        engine.runAndWait()
                    except Exception as e2:
                        log(f"TTS secondary fallback error: {e2}")
                time.sleep(0.2)
            finally:
                audio_meter["speaking"] = False
                audio_meter["phase"] = "listening" if running else "idle"

    noise = {"level": None}

    def calibrate():
        """Measure the room noise for about 0.7 second, ignoring brief spikes."""
        rec = sd.rec(int(0.7 * fs), samplerate=fs, channels=1, dtype="int16")
        sd.wait()
        step = max(int(0.1 * fs), 1)
        levels = [
            float(np.sqrt(np.mean(rec[i:i + step].astype("float32") ** 2)))
            for i in range(0, len(rec) - step + 1, step)
        ]
        level = float(np.median(levels)) if levels else float(np.sqrt(np.mean(rec.astype("float32") ** 2)))
        noise["level"] = min(max(level, 30.0), 800.0)

    def _wav_bytes(samples):
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(fs)
            wf.writeframes(samples.tobytes())
        return buf.getvalue()

    def groq_transcribe(wav_data, lang_code):
        """Transcribe with Groq Whisper using domain vocabulary prompt; blocked in Local-Only mode."""
        key = os.getenv("GROQ_API_KEY")
        if not key or not privacy_ctrl.can_use_cloud("stt_whisper"):
            return ""
        privacy_ctrl.record_egress("Groq Whisper", "cloud", "stt", len(wav_data), 0, False)
        try:
            prompt = ("Jarvis, start pomodoro, stop pomodoro, start study session, flashcards, quiz me, "
                      "hand control, hand mode, stop hand control, create folder, find file, install, "
                      "pause it, close it, screenshot, volume up, WhatsApp, YouTube, Chrome, English, Urdu. "
                      "جارویس، اردو میں بات کرو۔")
            form = {
                "model": "whisper-large-v3-turbo",
                "response_format": "verbose_json",
                "temperature": "0",
                "prompt": prompt,
            }
            if lang_code == "ur-PK":
                form["language"] = "ur"
            resp = requests.post(
                "https://api.groq.com/openai/v1/audio/transcriptions",
                headers={"Authorization": "Bearer " + str(key)},
                files={"file": ("speech.wav", wav_data, "audio/wav")},
                data=form,
                timeout=12,
            )
            if resp.status_code != 200:
                return ""
            data = json.loads(decode_http_utf8(resp))
            segs = data.get("segments") or []
            if segs and all(s.get("no_speech_prob", 0) > 0.6 or s.get("avg_logprob", 0) < -1.2 for s in segs):
                return ""
            return collapse_repeated_words(fix_mojibake((data.get("text") or "").strip().lower()))
        except Exception as exc:
            log(f"Groq Whisper warning: {exc}")
            return ""

    def smart_listen(max_seconds=15, wait_for_speech=8.0):
        """Capture via Push-to-Talk or adaptive VAD endpointing, returning transcript (plus immediate barge-in queue)."""
        if mic_enroll_event.is_set():
            time.sleep(0.2)
            return "", False

        # Process any immediate barge-in interrupting speech captured during TTS playback
        if not _barge_in_queue.empty():
            try:
                barge_samples = _barge_in_queue.get_nowait()
                if len(barge_samples) > int(0.2 * fs):
                    last_voice_audio["samples"] = barge_samples.copy()
                    last_voice_audio["ts"] = time.time()
                    top = float(np.max(np.abs(barge_samples))) or 1.0
                    if top < 20000:
                        barge_samples = (barge_samples.astype("float32") * min(20000.0 / top, 6.0)).astype("int16")
                    barge_samples = np.concatenate([barge_samples, np.zeros(int(0.15 * fs), dtype="int16")])
                    audio = sr.AudioData(barge_samples.tobytes(), fs, 2)
                    set_status("Thinking (barge-in)...")
                    return auto_lang(barge_samples, audio, allow_wake_free=True), True
            except Exception:
                pass

        l_mode = _get_listening_mode()
        if noise["level"] is None or noise.get("count", 0) % 8 == 0:
            calibrate()
        noise["count"] = noise.get("count", 0) + 1

        # Push-to-Talk hold-to-speak mode
        if l_mode == "ptt":
            set_status(f"Push-to-Talk Ready (Hold {ptt_monitor.hotkey_label()})")
            while running and _get_listening_mode() == "ptt" and not ptt_monitor.is_pressed():
                if not _barge_in_queue.empty() or speak_queue or mic_enroll_event.is_set():
                    return "", False
                time.sleep(0.035)
            if not running or _get_listening_mode() != "ptt":
                return "", False
            ptt_used = True
        else:
            ptt_used = ptt_monitor.is_pressed()

        threshold = adaptive_vad.threshold_for(noise["level"])
        chunk = int(0.08 * fs)
        frames = []
        started = ptt_used
        loud = 0
        quiet = 0.0
        waited = 0.0
        total = 0.0
        peak = 0.0
        free_talk = friend_mode["on"] or (time.time() < friend_mode["chat_until"]) or ptt_used
        set_status("Recording (Push-to-Talk)..." if ptt_used
                   else "Listening... (Friend mode - just talk)" if friend_mode["on"]
                   else "Listening... (reply or say Jarvis)" if free_talk
                   else f"Listening... (say Jarvis or hold {ptt_monitor.hotkey_label()})")
        with mic_capture_lock:
            if mic_enroll_event.is_set():
                return "", False
            with sd.InputStream(samplerate=fs, channels=1, dtype="int16", blocksize=chunk) as stream:
                while running and total < max_seconds:
                    if mic_enroll_event.is_set():
                        return "", False
                    if not ptt_used and ptt_monitor.is_pressed():
                        ptt_used = True
                        started = True
                    data, _ = stream.read(chunk)
                    frame_arr = data.reshape(-1)
                    voiced, level = adaptive_vad.is_voiced(frame_arr, threshold, speech_active=started)
                    audio_meter["level"] = level
                    audio_meter["ts"] = time.time()
                    audio_meter["phase"] = "listening"
                    if not started:
                        waited += 0.08
                        frames.append(data.copy())
                        frames = frames[-6:]
                        loud = loud + 1 if voiced else 0
                        if loud >= 2:
                            started = True
                        elif waited >= wait_for_speech:
                            return "", False
                    else:
                        frames.append(data.copy())
                        total += 0.08
                        peak = max(peak, level)
                        if ptt_used and ptt_monitor.is_pressed():
                            quiet = 0.0
                            continue
                        if not voiced:
                            quiet += 0.08
                            hang_end = 0.25 if ptt_used else adaptive_vad.compute_hangover_s(total, peak, noise["level"])
                            if quiet >= hang_end:
                                break
                        else:
                            quiet = 0.0
        if not started or not frames or total < 0.24:
            return "", False
        audio_meter["phase"] = "thinking"
        set_status("Thinking...")
        samples = np.concatenate(frames).reshape(-1)
        last_voice_audio["samples"] = samples.copy()
        last_voice_audio["ts"] = time.time()
        top = float(np.max(np.abs(samples))) or 1.0
        if top < 20000:
            samples = (samples.astype("float32") * min(20000.0 / top, 6.0)).astype("int16")
        samples = np.concatenate([samples, np.zeros(int(0.15 * fs), dtype="int16")])
        audio = sr.AudioData(samples.tobytes(), fs, 2)
        return auto_lang(samples, audio, allow_wake_free=ptt_used), ptt_used

    def _local_stt_recognize(wav_data, audio):
        """Offline STT path used when Local-Only Private Mode is active."""
        privacy_ctrl.record_egress("Local STT", "local", "stt", 0, 0, False)
        if hasattr(r, "recognize_sphinx"):
            try:
                txt = (r.recognize_sphinx(audio) or "").strip().lower()
                if txt:
                    return [txt]
            except Exception:
                pass
        # Windows System.Speech local recognizer over in-memory WAV file
        tmp_wav = os.path.join(tempfile.gettempdir(), f"jarvis_local_stt_{os.getpid()}.wav")
        try:
            with open(tmp_wav, "wb") as wf:
                wf.write(wav_data)
            ps_script = (
                "Add-Type -AssemblyName System.Speech; "
                "$rec = New-Object System.Speech.Recognition.SpeechRecognitionEngine; "
                "$rec.LoadGrammar((New-Object System.Speech.Recognition.DictationGrammar)); "
                f"$rec.SetInputToWaveFile('{tmp_wav}'); "
                "$res = $rec.Recognize(); "
                "if ($res) { Write-Output $res.Text }"
            )
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_script],
                capture_output=True, text=True, timeout=6,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            out_txt = (proc.stdout or "").strip().lower()
            return [out_txt] if out_txt else []
        except Exception:
            return []
        finally:
            if os.path.isfile(tmp_wav):
                try:
                    os.remove(tmp_wav)
                except OSError:
                    pass

    def auto_lang(samples, audio, allow_wake_free=False):
        """Recognise with Groq Whisper and Google STT in parallel, or strictly offline STT in Local-Only mode."""
        out = {"whisper": [], "en": [], "ur": [], "local": []}
        wav_data = _wav_bytes(samples)

        if privacy_ctrl.is_local_only():
            out["local"] = _local_stt_recognize(wav_data, audio)
            all_lines = [("local", line) for line in out["local"]]
        else:
            def _google_provider(tag, code):
                if not privacy_ctrl.can_use_cloud(f"stt_google_{tag}"):
                    return []
                try:
                    privacy_ctrl.record_egress("Google STT", "cloud", f"stt_{tag}", len(wav_data), 0, False)
                    res = r.recognize_google(audio, language=code, show_all=True)
                    alts = res.get("alternative", []) if isinstance(res, dict) else []
                    return [a.get("transcript", "").lower() for a in alts if a.get("transcript")]
                except Exception:
                    return []

            providers = [
                ("whisper", lambda: groq_transcribe(wav_data, user_lang["code"])),
                ("en", lambda: _google_provider("en", "en-IN")),
                ("ur", lambda: _google_provider("ur", "ur-PK")),
            ]
            if user_lang["code"] == "ur-PK":
                providers = [providers[0], providers[2], providers[1]]
            t_stt = time.perf_counter()
            all_lines = first_win_transcribe(providers, timeout_s=12.0, preferred_tag="whisper")
            _last_stt_ms["ms"] = (time.perf_counter() - t_stt) * 1000.0
        if not all_lines:
            return ""
        require_wake = not (allow_wake_free or friend_mode["on"] or time.time() < friend_mode["chat_until"] or _get_listening_mode() == "ptt")
        heard = [ln for _, ln in all_lines if has_wake(ln)] if require_wake else [ln for _, ln in all_lines if ln.strip()]
        if not heard:
            return ""
        for ln in heard:
            if looks_known(strip_wake(ln)):
                return ln
        return heard[0]

    listen = smart_listen

    proactive.start()
    startup_security(speak)
    if not flags["locked"]:
        tts_stop.clear()
        speak(_friendly_greeting())
    while running:
        while speak_queue:
            tts_stop.clear()
            item = speak_queue.pop(0)
            if callable(item):
                item(speak)
            else:
                speak(item)
        command, wake_free_used = listen()
        free_talk = wake_free_used or friend_mode["on"] or time.time() < friend_mode["chat_until"] or _get_listening_mode() == "ptt"
        if not command or (not free_talk and not has_wake(command)):
            continue
        tts_stop.clear()
        last_activity["ts"] = time.time()
        log("You: " + command)
        command = collapse_repeated_words(fix_mojibake(strip_wake(command)))
        # Instant interrupt/cancel priority ahead of normal tool queues
        if is_interrupt_command(command):
            agent_stop["flag"] = True
            stop_speaking()
            if approval_gate.pending_count() > 0:
                approval_gate.resolve(False)
                speak("Cancelled. Nothing risky was run.")
            else:
                speak("Okay, stopped.")
            continue
        if gate(command, speak):
            continue
        if command == "":
            speak("Yeah Ali, I'm listening.")
            friend_mode["chat_until"] = time.time() + 25.0
            continue
        raw_cmd = command
        if re.search(r"[\u0600-\u06FF]", command):
            english = to_english(command)
            log("Understood: " + english)
            user_lang.update({"code": "ur-PK", "mode": "Urdu", "reply": "Urdu in natural Urdu script (اردو)"})
            command = english
        else:
            fixed = fix_command(command)
            if fixed != command:
                log("Corrected: " + fixed)
            command = fixed
            detected_reply = detect_reply_script(raw_cmd)
            if detected_reply == "English" and user_lang["mode"] == "Urdu":
                user_lang["mode"] = "English"
            user_lang["reply"] = detected_reply

        v_mode = _get_voice_auth_mode()
        is_voice_diag = bool(re.search(r"\b(test|verify|check)\b.*\bvoice\b", command))
        is_stop_cmd = command in ("stop that", "stop it", "cancel that", "emergency stop")
        if v_mode != "off" and voice_auth.has_profile() and not is_voice_diag and not is_stop_cmd:
            matched_rt = routine_mgr.match_command(command)
            need_voice = (
                (v_mode == "strict")
                or is_sensitive_command(command)
                or is_sensitive_command(raw_cmd)
                or (matched_rt is not None and any(is_sensitive_command(s) for s in matched_rt.get("steps", [])))
            )
            if need_voice:
                v_res = voice_auth.verify(last_voice_audio["samples"], sample_rate=fs, strict=(v_mode == "strict"))
                if not v_res["ok"]:
                    if v_res["reason"] in ("too_short", "too_quiet"):
                        speak("Please speak a slightly longer phrase so I can verify your voice.")
                    else:
                        log(f"Security: Voice Guard denied '{command}' (score {v_res['score']:.2f} < {v_res['threshold']:.2f}).")
                        speak("Voice not recognized. That command is restricted to Muhammad Ali.")
                        if "tray_icon" in globals() and tray_icon is not None:
                            tray_icon.notify("JARVIS Voice Guard", f"Blocked unverified voice command: {command[:40]}")
                    continue
        root.after(0, refresh_info)
        before = len(history)
        track_habit(command)
        agent_stop["flag"] = False
        _interaction_mode.mode = "voice"
        audio_meter["phase"] = "planning"
        run_chain(command, speak, stt_ms=_last_stt_ms.pop("ms", 0.0))
        audio_meter["phase"] = "listening" if running else "idle"
        if len(history) > before:
            friend_mode["chat_until"] = time.time() + 25.0
        reply = history[-1]["content"] if history and history[-1]["role"] == "assistant" else ""
        last_turn["user"], last_turn["reply"] = command, reply
        threading.Thread(target=self_learn, args=(command, reply), daemon=True).start()
    set_status("Stopped")


def toggle():
    global running, _worker_thread
    if not running:
        running = True
        audio_meter["phase"] = "listening"
        set_status("Listening...")
        if _worker_thread is None or not _worker_thread.is_alive():
            _worker_thread = threading.Thread(target=worker, daemon=True, name="jarvis_voice_worker")
            _worker_thread.start()
    else:
        running = False
        _voice_turn_ctrl.cancel(reason="toggle_stop")
        audio_meter["phase"] = "idle"
        set_status("Stopping...")
    if "hud_view" in globals():
        hud_view.refresh_dynamic()
    refresh_info()


def on_close(force_exit=False):
    global running
    if not force_exit and bool(load_json(SETTINGS_FILE, {}).get("minimize_to_tray", True)):
        hide_to_tray()
        return
    running = False
    gesture["on"] = False
    hand_mode["on"] = False
    stop_speaking()
    try:
        if "tray_icon" in globals() and tray_icon is not None:
            tray_icon.stop()
        if "telegram_bridge" in globals() and telegram_bridge is not None:
            telegram_bridge.stop()
        if "presence_guard" in globals() and presence_guard is not None:
            presence_guard.stop()
        proactive.stop()
        ptt_monitor.stop()
        clip_history.stop()
        if "messaging_hub" in globals() and messaging_hub is not None:
            messaging_hub.stop_scheduler()
        if screen_recorder.recording:
            screen_recorder.stop()
        project_vault.auto_relock_session()
        job_runner.shutdown(wait=False)
        mcp_mgr.stop_all()
    except Exception:
        pass
    root.destroy()


# ================= HUD INTERFACE =================
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
except Exception:
    pass

theme_state = {"mode": "dark"}
THEMES = HUD_THEMES

_live_cache = {
    "cpu": None,
    "ram": None,
    "disk": None,
    "battery": None,
    "charging": False,
    "net_speed": "0.0 Mbps",
    "net_online": True,
    "weather": "Locating...",
    "city": "",
    "cal_events": [],
    "unread_mail": None,
    "ollama": {"available": False, "model": None},
    "rag_files": 0,
    "alert_files": [],
    "last_reply": "",
    "blockers": [],
    "last_net_bytes": None,
    "last_net_ts": 0.0,
}

AGENT_NAMES = ["Voice Agent", "Research Agent", "Memory Agent", "Browser Agent", "Task Agent", "System Agent"]
agent_state = {n: 0.0 for n in AGENT_NAMES}


def _format_uptime(secs):
    secs = max(0, int(secs))
    days, rem = divmod(secs, 86400)
    hours, rem = divmod(rem, 3600)
    mins = rem // 60
    if days > 0:
        return f"{days}d {hours}h"
    if hours > 0:
        return f"{hours}h {mins}m"
    return f"{mins}m"


def refresh_info():
    if "hud_view" in globals():
        root.after(0, hud_view.refresh_dynamic)


def update_gauges():
    cpu = psutil.cpu_percent() if psutil else None
    ram = psutil.virtual_memory().percent if psutil else None
    try:
        du = shutil.disk_usage(os.path.abspath(os.sep))
        disk = du.used / du.total * 100.0
    except Exception:
        disk = None
    bat = None
    charging = False
    if psutil:
        try:
            sb = psutil.sensors_battery()
            if sb:
                bat = sb.percent
                charging = bool(sb.power_plugged)
        except Exception:
            pass
        try:
            nc = psutil.net_io_counters()
            now_ts = time.time()
            tot_bytes = (nc.bytes_sent + nc.bytes_recv) if nc else 0
            if _live_cache["last_net_bytes"] is not None and now_ts > _live_cache["last_net_ts"]:
                dt = now_ts - _live_cache["last_net_ts"]
                mbps = max(0.0, (tot_bytes - _live_cache["last_net_bytes"]) * 8.0 / (dt * 1_000_000.0))
                _live_cache["net_speed"] = f"{mbps:.1f} Mbps" if mbps >= 0.1 else "0.1 Mbps"
            _live_cache["last_net_bytes"] = tot_bytes
            _live_cache["last_net_ts"] = now_ts
        except Exception:
            pass
    _live_cache["cpu"] = cpu
    _live_cache["ram"] = ram
    _live_cache["disk"] = disk
    _live_cache["battery"] = bat
    _live_cache["charging"] = charging
    if "hud_view" in globals():
        hud_view.refresh_dynamic()
    root.after(2000, update_gauges)


def update_clock():
    if "hud_view" in globals():
        hud_view.animate_frame()
    root.after(500, update_clock)


def animate():
    if "hud_view" in globals():
        hud_view.animate_frame()
    root.after(40, animate)


def apply_theme(mode="dark"):
    global BG, PANEL, EDGE, CYAN, TEXT, DIM, GREEN
    mode = "light" if mode == "light" else "dark"
    theme_state["mode"] = mode
    pal = THEMES[mode]
    BG, PANEL, EDGE, CYAN, TEXT, DIM, GREEN = (
        pal["bg"], pal["panel"], pal["edge"], pal["cyan"], pal["text"], pal["dim"], pal["green"]
    )
    root.configure(bg=BG)
    if "hud_view" in globals():
        hud_view.apply_theme(mode)
    if "dashboard" in globals():
        dashboard.apply_theme(pal)


def open_command_palette(event=None):
    if flags["locked"]:
        root.after(0, sync_lock_overlay)
        return "break"
    pal = THEMES[theme_state["mode"]]
    pal_win = tk.Toplevel(root)
    pal_win.title("JARVIS Command Palette (Ctrl+K)")
    pal_win.geometry("560x440")
    pal_win.configure(bg=pal["panel"])
    pal_win.transient(root)
    pal_win.grab_set()

    COMMANDS = [
        ("Morning Briefing", "good morning"),
        ("Open / Show Email Page (Gmail)", "show me my email tab"),
        ("Read Email on Email Page", "read my email on email page"),
        ("Check Unread Email Count", "how many unread emails"),
        ("PC Health & Wi-Fi Status", "pc health"),
        ("Start Work Mode (25m Focus)", "start work mode"),
        ("Start Study Mode (Pomodoro)", "start study mode"),
        ("Night Mode (Dim Brightness)", "night mode"),
        ("Start Phone Companion Hub", "start phone control"),
        ("Show Phone QR Code", "show phone qr"),
        ("Telegram Remote Bot Setup", "/telegram"),
        ("Ring / Find My Phone", "ring my phone"),
        ("Start Screen Recording", "start screen recording"),
        ("Stop Screen Recording", "stop screen recording"),
        ("Show My Habits & Streaks", "my habits"),
        ("Show Today's Schedule", "show my schedule"),
        ("Focus Hours Today", "focus stats"),
        ("Expense Breakdown", "expense breakdown"),
        ("Clipboard History", "clipboard history"),
        ("Smart Messaging & Auto-Responder", "/messages"),
        ("Gmail / SMTP & IMAP Setup", "/gmail"),
        ("Test Email Protocols (SMTP + IMAP)", "test email connection"),
        ("Summarize Unread Emails", "summarize unread emails"),
        ("Summarize Copied Message Thread", "summarize clipboard thread"),
        ("Scheduled Messages Queue", "scheduled messages"),
        ("Toggle Dark / Light Theme", "/theme"),
        ("Lock JARVIS (Face-Only)", "lock jarvis"),
        ("Hide to System Tray", "minimize to tray"),
        ("Overdue Tasks", "overdue tasks"),
        ("High Priority Tasks", "high priority tasks"),
        ("Take Screenshot", "take a screenshot"),
        ("Organize Downloads Folder", "organize downloads"),
        ("Protect / Encrypt a Project Folder", "protect project"),
        ("Unlock Protected Project (Face)", "unlock project "),
        ("My Protected Projects Vault", "project vault"),
        ("Lock All Protected Projects", "lock all projects"),
        ("Slash: /task <text>", "/task "),
        ("Slash: /note <text>", "/note "),
        ("Slash: /timer <e.g. 5 minutes>", "/timer "),
        ("Slash: /calc <e.g. 240 * 18>", "/calc "),
        ("Slash: /convert <e.g. 100 usd to pkr>", "/convert "),
        ("Slash: /expense <amount> <item>", "/expense "),
        ("Slash: /habit <done/add name>", "/habit "),
        ("Slash: /find <filename>", "/find "),
        ("Slash: /memory <query>", "/memory "),
    ]

    tk.Label(pal_win, text="COMMAND PALETTE  —  Type to filter, Enter to execute", bg=pal["panel"], fg=pal["cyan_bright"],
             font=px_font(FONT_DISPLAY, 12, "bold")).pack(anchor="w", padx=14, pady=(12, 6))
    q_var = tk.StringVar()
    q_entry = tk.Entry(pal_win, textvariable=q_var, bg=pal["entry"], fg=pal["text_hi"], insertbackground=pal["cyan"],
                       relief="flat", highlightbackground=pal["edge"], highlightthickness=1, font=px_font(FONT_MONO, 12))
    q_entry.pack(fill="x", padx=14, pady=(0, 8), ipady=6)
    lb = tk.Listbox(pal_win, bg=pal["entry"], fg=pal["text"], selectbackground=pal["blue_top"], selectforeground="#ffffff",
                    relief="flat", highlightbackground=pal["edge"], highlightthickness=1, font=px_font(FONT_UI, 11), activestyle="none")
    lb.pack(fill="both", expand=True, padx=14, pady=(0, 12))

    filtered = []

    def _refresh(*_):
        q = q_var.get().strip().lower()
        filtered.clear()
        lb.delete(0, tk.END)
        for label, cmd in COMMANDS:
            if not q or q in label.lower() or q in cmd.lower():
                filtered.append(cmd)
                lb.insert(tk.END, f"  {label}   [{cmd}]")
        if filtered:
            lb.selection_set(0)

    def _run_sel(ev=None):
        sel = lb.curselection()
        typed = q_var.get().strip()
        cmd = filtered[sel[0]] if sel and sel[0] < len(filtered) else typed
        pal_win.destroy()
        if not cmd:
            return
        if cmd.endswith(" "):
            hud_view.focus_chat_input(cmd)
        else:
            hud_view.focus_chat_input(cmd)
            send_typed_chat()

    q_var.trace_add("write", _refresh)
    q_entry.bind("<Return>", _run_sel)
    lb.bind("<Double-Button-1>", _run_sel)
    lb.bind("<Return>", _run_sel)
    pal_win.bind("<Escape>", lambda e: pal_win.destroy())
    _refresh()
    q_entry.focus_set()
    return "break"


def select_tab(name):
    if flags["locked"]:
        sync_lock_overlay()
        return
    if "hud_view" in globals():
        hud_view.set_active_tab(name)
    if "dashboard" in globals():
        internal = hud_view.TAB_TO_INTERNAL.get(name, name)
        dashboard.show(internal)
        if internal == "Command Center":
            hud_view.redraw_full()


def refresh_tasks():
    if "hud_view" in globals():
        root.after(0, hud_view.refresh_dynamic)
    if "dashboard" in globals() and dashboard.active_tab in ("Settings", "Productivity & Vault"):
        root.after(0, dashboard.refresh_active)


def activate(name, seconds=3.0):
    agent_state[name] = time.time() + seconds
    if "hud_view" in globals():
        root.after(0, hud_view.refresh_dynamic)


def update_agents():
    root.after(1500, update_agents)


def test_llm():
    def run():
        started = time.time()
        try:
            resp = requests.post(
                "https://api.groq.com/openai/v1/chat/completions",
                headers={"Authorization": "Bearer " + str(os.getenv("GROQ_API_KEY"))},
                json={"model": MODEL, "messages": [{"role": "user", "content": "Say OK"}]},
                timeout=30,
            )
            ok = "choices" in resp.json()
        except Exception:
            ok = False
        ai_stats["ok"] = ok
        ai_stats["last"] = time.time() - started
        log(f"Groq Test: {'Connected' if ok else 'Failed'} ({ai_stats['last']:.2f}s)")
        root.after(0, lambda: hud_view.refresh_dynamic() if "hud_view" in globals() else None)
    threading.Thread(target=run, daemon=True).start()


def update_llm():
    root.after(4000, update_llm)


def add_study_folder(speak=None):
    chosen = {"dir": ""}
    done = threading.Event()

    def _pick():
        from tkinter import filedialog
        chosen["dir"] = filedialog.askdirectory(title="Select study/notes folder for Jarvis RAG") or ""
        done.set()

    if threading.current_thread() is threading.main_thread():
        _pick()
    else:
        root.after(0, _pick)
        done.wait(120)
    folder = chosen["dir"].strip()
    if not folder or not os.path.isdir(folder):
        if speak:
            speak("No folder selected.")
        return
    if folder not in rag.folders:
        rag.folders.append(folder)
        extra = [f for f in rag.folders if f not in (_USER_DOCS_JARVIS, _BASE_DIR)]
        save_json(RAG_FOLDERS_FILE, extra)

    def _sync_it(cancel_ev=None, log_fn=None, set_progress=None):
        if callable(set_progress):
            set_progress(25)
        st = rag.sync()
        if callable(set_progress):
            set_progress(100)
        _live_cache["rag_files"] = st.get("files", 0)
        msg = f"Added {os.path.basename(folder)}. Indexed {st['files']} total files."
        if callable(log_fn):
            log_fn(msg)
        log("Jarvis: " + msg)
        if speak:
            speak(msg)
        return st

    job_runner.submit(f"RAG Index: {os.path.basename(folder)}", _sync_it)


def _execute_command_text(txt):
    txt = (txt or "").strip()
    if not txt:
        return
    if flags["locked"] or not _has_active_biometric_session():
        low_txt = txt.lower().strip()
        if low_txt in ("enroll my face", "enroll face", "register my face"):
            if not _has_biometric_profile():
                threading.Thread(target=lambda: enroll_face(lambda m: log("Jarvis: " + m)), daemon=True).start()
            else:
                log("Jarvis: Face profile already enrolled. Unlock first, then say 'update my face' (or run `python -m security.biometric_auth --enroll`).")
        elif low_txt in ("unlock", "unlock jarvis", "jarvis unlock", "scan face"):
            unlock_via_face()
        else:
            if not flags["locked"]:
                lock_jarvis("Biometric session expired.")
            log("Jarvis: Locked (ONNX Biometric Lock). Click Scan Face or say 'Jarvis unlock'.")
        return
    last_activity["ts"] = time.time()
    log("You: " + txt)

    def _run():
        _interaction_mode.mode = "text"
        audio_meter["phase"] = "thinking"
        raw = txt.strip()
        slash_map = {
            "/task ": "add task ",
            "/note ": "take a note ",
            "/timer ": "set a timer for ",
            "/mode ": "start ",
        }
        expanded = raw
        for pref, repl in slash_map.items():
            if raw.lower().startswith(pref):
                expanded = repl + raw[len(pref):].strip()
                break
        if expanded.startswith("/"):
            cmd = expanded.lower().strip()
        else:
            cmd = strip_wake(expanded) if has_wake(expanded) else expanded.lower().strip()
            if re.search(r"[\u0600-\u06FF]", cmd):
                cmd = to_english(cmd)
                user_lang.update({"code": "ur-PK", "mode": "Urdu", "reply": "Urdu in natural Urdu script (اردو)"})
                root.after(0, refresh_info)
            else:
                cmd = fix_command(cmd)
        track_habit(cmd)
        agent_stop["flag"] = False
        tts_stop.clear()

        def _typed_speak(reply):
            audio_meter["phase"] = "executing"
            if running and not tts_muted["on"]:
                speak_queue.append(reply)
            else:
                log("Jarvis: " + reply)

        before = len(history)
        audio_meter["phase"] = "planning"
        run_chain_any(cmd, _typed_speak)
        if len(history) > before:
            friend_mode["chat_until"] = time.time() + 25.0
        rep = history[-1]["content"] if history and history[-1]["role"] == "assistant" else ""
        last_turn["user"], last_turn["reply"] = cmd, rep
        audio_meter["phase"] = "listening" if running else "idle"
        threading.Thread(target=self_learn, args=(cmd, rep), daemon=True).start()

    threading.Thread(target=_run, daemon=True).start()


def send_typed_chat(event=None):
    txt = hud_view.get_chat_text() if "hud_view" in globals() else ""
    if not txt:
        return
    if "hud_view" in globals():
        hud_view.clear_chat_input()
    _execute_command_text(txt)


def update_weather():
    def run():
        w = get_weather()
        if w:
            _live_cache["city"] = w["city"]
            _live_cache["weather"] = f"{w['temp']}°C {w['desc']}"
            root.after(0, lambda: hud_view.refresh_dynamic() if "hud_view" in globals() else None)
    threading.Thread(target=run, daemon=True).start()
    root.after(600000, update_weather)


def update_net():
    def run():
        try:
            requests.get("https://www.google.com", timeout=4)
            ok = True
        except Exception:
            ok = False
        _live_cache["net_online"] = ok
        root.after(0, lambda: hud_view.refresh_dynamic() if "hud_view" in globals() else None)
    threading.Thread(target=run, daemon=True).start()
    root.after(30000, update_net)


def _refresh_side_telemetry():
    def _bg():
        # 1. Local + ICS Calendar events
        evs = []
        try:
            ics = calendar_events(0)
            if isinstance(ics, list):
                for t_s, title in ics[:4]:
                    evs.append({"time": t_s, "title": title, "sub": "Google Calendar", "icon": "calendar"})
        except Exception:
            pass
        try:
            for t_s, title in get_local_events(0):
                evs.append({"time": t_s, "title": title, "sub": "Local Calendar", "icon": "calendar"})
        except Exception:
            pass
        try:
            sched = load_json(os.path.join(_BASE_DIR, "schedule.json"), {})
            for it in sched.get(datetime.date.today().isoformat(), []):
                evs.append({"time": it.get("slot", "TODAY"), "title": it.get("title", ""), "sub": "Time Block", "icon": "clock"})
        except Exception:
            pass
        for rem in reminders[:3]:
            evs.append({
                "time": time.strftime("%I:%M", time.localtime(rem["when"])),
                "title": rem.get("text") or rem.get("label") or "Reminder",
                "sub": "Active Reminder",
                "icon": "bell",
            })
        _live_cache["cal_events"] = evs[:4]

        # 2. Ollama probe & RAG file count & Security Alerts
        try:
            _live_cache["ollama"] = offline_llm.status()
        except Exception:
            pass
        try:
            with rag._connect() as con:
                _live_cache["rag_files"] = con.execute("SELECT COUNT(*) FROM files").fetchone()[0]
        except Exception:
            pass
        try:
            recent = biometric_auth.audit.read_recent(limit=25) if biometric_auth is not None else []
            alert_events = [
                ev for ev in recent
                if ev.get("event") in ("verify_denied", "lockout_triggered", "presence_alert", "startup_integrity_fail")
            ]
            _live_cache["alert_files"] = alert_events
        except Exception:
            _live_cache["alert_files"] = []
        try:
            mail = unread_emails(2)
            if isinstance(mail, tuple):
                _live_cache["unread_mail"] = mail
        except Exception:
            pass
        try:
            _live_cache["blockers"] = proactive.evaluate_blockers(emit=False)
        except Exception:
            pass
        root.after(0, lambda: hud_view.refresh_dynamic() if "hud_view" in globals() else None)

    threading.Thread(target=_bg, daemon=True).start()
    root.after(45000, _refresh_side_telemetry)


def emergency_stop():
    global running
    stop_speaking()
    agent_stop["flag"] = True
    approval_gate.clear_all(status="denied")
    audio_meter["speaking"] = False
    audio_meter["phase"] = "idle"
    if running:
        running = False
    if hand_mode["on"]:
        hand_mode["on"] = False
    try:
        if screen_recorder.recording:
            screen_recorder.stop()
    except Exception as e:
        log(f"Emergency screen recorder stop error: {e}")
    set_status("Emergency Stop")
    log("Jarvis: EMERGENCY STOP activated — speech, listening, agents, approvals, and capture halted.")
    if "hud_view" in globals():
        hud_view.refresh_dynamic()


def take_control():
    if flags["locked"]:
        unlock_via_face()
        return
    select_tab("COMMAND CENTER")
    if not running:
        toggle()
    hud_view.focus_chat_input("")
    log("Jarvis: Direct Command & Voice Control active.")


def _run_system_scan_sync(cancel_ev=None, log_fn=None, set_progress=None):
    if callable(set_progress):
        set_progress(20)
    h = get_pc_health()
    ol = offline_llm.status()
    _live_cache["ollama"] = ol
    mcp_h = mcp_mgr.health_check(reconnect=False)
    if callable(set_progress):
        set_progress(100)
    msg = (
        f"System Scan Complete — {format_pc_health(h)} "
        f"Ollama: {ol['model'] if ol.get('available') else 'Standby'} | "
        f"Security Alerts: {len(_live_cache['alert_files'])} | "
        f"RAG Docs: {_live_cache['rag_files']} | MCP: {len(mcp_h)}."
    )
    if callable(log_fn):
        log_fn(msg)
    log("Jarvis: " + msg)
    if "root" in globals():
        root.after(0, lambda: hud_view.refresh_dynamic() if "hud_view" in globals() else None)
    return msg


def run_rag_sync_job():
    def _do_rag(cancel_ev=None, log_fn=None, set_progress=None):
        if callable(set_progress):
            set_progress(25)
        st = rag.sync()
        if callable(set_progress):
            set_progress(100)
        _live_cache["rag_files"] = st.get("files", 0)
        msg = f"RAG sync finished: {st.get('files', 0)} indexed, {st.get('updated', 0)} updated."
        if callable(log_fn):
            log_fn(msg)
        return st

    return job_runner.submit("RAG Document Sync", _do_rag)


def run_system_scan():
    log("Jarvis: Running full system diagnostics scan...")
    job_runner.submit("System Diagnostics Scan", _run_system_scan_sync)


def prompt_new_task():
    if flags["locked"]:
        sync_lock_overlay()
        return
    pal = THEMES[theme_state["mode"]]
    win = tk.Toplevel(root)
    win.title("New JARVIS Task")
    win.geometry("420x200")
    win.configure(bg=pal["panel"])
    win.transient(root)
    win.grab_set()

    tk.Label(win, text="+ NEW ACTIVE TASK", bg=pal["panel"], fg=pal["cyan_bright"], font=px_font(FONT_DISPLAY, 13, "bold")).pack(anchor="w", padx=16, pady=(14, 6))
    ent = tk.Entry(win, bg=pal["entry"], fg=pal["text_hi"], insertbackground=pal["cyan"], relief="flat", highlightbackground=pal["edge"], highlightthickness=1, font=px_font(FONT_UI, 11))
    ent.pack(fill="x", padx=16, pady=(0, 8), ipady=5)
    tk.Label(win, text="Tip: Include 'high priority' or 'due today' / 'due tomorrow'", bg=pal["panel"], fg=pal["dim"], font=px_font(FONT_UI, 9)).pack(anchor="w", padx=16, pady=(0, 12))

    def _submit(_ev=None):
        val = ent.get().strip()
        if val:
            add_task(val)
            activate("Task Agent")
        win.destroy()

    bar = tk.Frame(win, bg=pal["panel"])
    bar.pack(fill="x", padx=16)
    tk.Button(bar, text="Add Task", command=_submit, bg=pal["blue_top"], fg="white", relief="flat", font=px_font(FONT_DISPLAY, 10, "bold"), padx=14, pady=5, cursor="hand2").pack(side="left")
    tk.Button(bar, text="Cancel", command=win.destroy, bg=pal["entry"], fg=pal["text"], relief="flat", font=px_font(FONT_DISPLAY, 10, "bold"), padx=12, pady=5, cursor="hand2").pack(side="right")
    ent.bind("<Return>", _submit)
    win.bind("<Escape>", lambda e: win.destroy())
    ent.focus_set()


def open_help_dialog():
    pal = THEMES[theme_state["mode"]]
    win = tk.Toplevel(root)
    win.title("J.A.R.V.I.S. Command Guide & Shortcuts")
    win.geometry("500x360")
    win.configure(bg=pal["panel"])
    win.transient(root)

    tk.Label(win, text=f"J.A.R.V.I.S. {HUD_VERSION}  //  QUICK GUIDE", bg=pal["panel"], fg=pal["cyan_bright"], font=px_font(FONT_DISPLAY, 13, "bold")).pack(anchor="w", padx=16, pady=(14, 6))
    tb = tk.Text(win, wrap="word", bg=pal["entry"], fg=pal["text"], bd=0, highlightbackground=pal["edge"], highlightthickness=1, font=px_font(FONT_UI, 10), padx=10, pady=8)
    tb.pack(fill="both", expand=True, padx=16, pady=(0, 12))
    tb.insert("1.0", (
        "KEYBOARD SHORTCUTS\n"
        "  • Ctrl + K : Open Fuzzy Command Palette\n"
        "  • Esc      : Stop JARVIS Speaking Immediately\n"
        "  • Ctrl + Q : Exit JARVIS Completely\n\n"
        "VOICE & TEXT COMMANDS\n"
        "  • 'Good morning' — Full Weather, Calendar, Tasks, Mail & News Briefing\n"
        "  • 'Start hand control' / 'Free Hand' — Air Mouse & Gestures\n"
        "  • 'Show phone QR' — Mobile PWA Companion Bridge\n"
        "  • 'Lock Jarvis' — Face + Liveness Security Lock\n"
        "  • '/task ...', '/note ...', '/timer ...', '/calc ...', '/memory ...'\n"
    ))
    tb.configure(state="disabled")
    tk.Button(win, text="Close", command=win.destroy, bg=pal["blue_top"], fg="white", relief="flat", font=px_font(FONT_DISPLAY, 10, "bold"), padx=14, pady=5, cursor="hand2").pack(pady=(0, 12))


def _toggle_auto_approve():
    st = load_json(SETTINGS_FILE, {})
    nxt = not bool(st.get("auto_approve", False))
    st["auto_approve"] = nxt
    save_json(SETTINGS_FILE, st)
    log(
        "Jarvis: Scoped Auto-Approve ENABLED (low-risk app controls only; wipes, vault, outbound sends, and git push remain gated)."
        if nxt else "Jarvis: Auto-approve confirmations OFF."
    )
    hud_view.refresh_dynamic()


def _toggle_local_only_mode():
    nxt = not privacy_ctrl.is_local_only()
    privacy_ctrl.set_local_only(nxt)
    log(
        "Privacy: LOCAL-ONLY PRIVATE MODE ON — all cloud APIs (Groq, Google STT, Edge TTS, Cloud Vision) blocked."
        if nxt else "Privacy: Hybrid Cloud + Local mode restored (with secret redaction active)."
    )
    if "hud_view" in globals():
        hud_view.refresh_dynamic()
    if "dashboard" in globals() and dashboard.active_tab != "Command Center":
        dashboard.refresh_active()


def _cycle_permission_mode():
    modes = ("workspace_write", "read_only", "explicit_confirm")
    cur = permission_policy.mode()
    nxt = modes[(modes.index(cur) + 1) % len(modes)] if cur in modes else "workspace_write"
    permission_policy.set_mode(nxt)
    log(f"Permissions: File/tool scope mode set to {nxt.upper()}.")
    if "hud_view" in globals():
        hud_view.refresh_dynamic()


def _undo_last_ui():
    res = undo_mgr.undo_last()
    if res.get("ok"):
        _reload_state_after_undo(res.get("restored_paths") or [])
    log("Undo: " + res.get("message", "Done"))
    if "hud_view" in globals():
        hud_view.refresh_dynamic()


def _cycle_model_tier_mode():
    modes = ("auto", "fast", "reasoning", "local")
    cur = model_router.mode()
    nxt = modes[(modes.index(cur) + 1) % len(modes)] if cur in modes else "auto"
    model_router.set_mode(nxt)
    log(f"Model Router: Tier mode set to {nxt.upper()}.")
    if "hud_view" in globals():
        hud_view.refresh_dynamic()
    if "dashboard" in globals() and dashboard.active_tab != "Command Center":
        dashboard.refresh_active()


def _toggle_speak_responses():
    tts_muted["on"] = not tts_muted["on"]
    if tts_muted["on"]:
        stop_speaking()
    log(f"Jarvis: Spoken voice responses {'MUTED' if tts_muted['on'] else 'ENABLED'}.")
    hud_view.refresh_dynamic()


def _toggle_task_item(item):
    item["done"] = not item.get("done", False)
    save_tasks()
    refresh_tasks()


def _set_commander_name(name):
    st = load_json(SETTINGS_FILE, {})
    st["commander_name"] = name
    save_json(SETTINGS_FILE, st)
    hud_view.refresh_dynamic()


def _approve_pending_confirm():
    res = approval_gate.resolve(True)
    if res:
        log(f"Approved: {res['label']}")
    hud_view.refresh_dynamic()


def _decline_pending_confirm():
    res = approval_gate.resolve(False)
    if res:
        log(f"Declined: {res['label']}")
    hud_view.refresh_dynamic()


def _build_hud_snapshot():
    cpu = _live_cache["cpu"]
    ram = _live_cache["ram"]
    disk = _live_cache["disk"]
    bat = _live_cache["battery"]
    cpu_v = cpu if cpu is not None else 18
    ram_v = ram if ram is not None else 42
    disk_v = disk if disk is not None else 40
    net_pen = 0 if _live_cache["net_online"] else 12
    health = max(10, min(100, int(round(100 - max(0, cpu_v - 25) * 0.25 - max(0, ram_v - 50) * 0.20 - max(0, disk_v - 75) * 0.30 - net_pen))))

    sys_up_secs = (time.time() - psutil.boot_time()) if psutil else (time.time() - _session_start_ts)
    pwr_txt = f"{int(bat)}%" if bat is not None else "100%"

    settings = load_json(SETTINGS_FILE, {})
    cfg_mail = _get_email_cfg()
    cal_url = bool(os.getenv("CALENDAR_ICS_URL") or os.getenv("CALENDER_ICS_URL"))
    mail_ok = bool(cfg_mail.get("email") and cfg_mail.get("password"))
    tg_ok = telegram_bridge.running if "telegram_bridge" in globals() else False
    ph_ok = mobile_bridge.is_phone_connected() or (phone["server"] is not None)
    mcp_cnt = len(mcp_mgr.servers)
    rag_cnt = _live_cache["rag_files"]

    devices = [
        {"name": "Google Calendar", "icon": "calendar", "color": "#4da6ff", "online": cal_url, "status": "Online" if cal_url else "Setup", "action": lambda: select_tab("Settings") or dashboard.show_schedule_page()},
        {"name": "Gmail (Inbox)", "icon": "mail", "color": "#ff6b6b", "online": mail_ok, "status": "Online" if mail_ok else "Setup", "action": open_gmail_setup_dialog},
        {"name": "WhatsApp", "icon": "whatsapp", "color": "#2de89d", "online": True, "status": "Online", "action": lambda: dashboard.show_smart_messaging() or select_tab("AI Voice")},
        {"name": "Phone Bridge", "icon": "phone", "color": "#27d3ff", "online": ph_ok, "status": "Online" if ph_ok else "Standby", "action": show_phone_qr_popup},
        {"name": "Telegram Bot", "icon": "telegram", "color": "#38bdf8", "online": tg_ok, "status": "Online" if tg_ok else "Standby", "action": open_telegram_dialog},
        {"name": "MCP Servers", "icon": "mcp", "color": "#a78bfa", "online": mcp_cnt > 0, "status": f"{mcp_cnt} Active" if mcp_cnt else "Ready", "action": lambda: select_tab("AI Core")},
        {"name": "Local RAG", "icon": "disk", "color": "#2de89d", "online": rag_cnt > 0, "status": f"{rag_cnt} Docs" if rag_cnt else "Online", "action": lambda: select_tab("Memory")},
    ]
    online_devs = sum(1 for d in devices if d["online"])

    alerts = []
    afiles = _live_cache["alert_files"]
    if afiles:
        alerts.append({"title": f"{len(afiles)} Security Audit Event(s)", "sub": "Numeric biometric audit log (zero images)", "icon": "warn", "btn": "View", "action": lambda: (select_tab("Settings"), dashboard.show_security_alerts())})
    for blk in (_live_cache.get("blockers") or [])[:2]:
        alerts.append({"title": blk.get("title", "Blocker"), "sub": blk.get("message", "")[:46], "icon": "warn", "btn": "Check", "action": lambda: (select_tab("Settings"), dashboard.show_schedule_page())})
    um = _live_cache["unread_mail"]
    if isinstance(um, tuple) and um[0] > 0:
        first_s = um[1][0][0] if um[1] else "Inbox"
        alerts.append({"title": f"{um[0]} Unread Email(s)", "sub": f"Latest from {first_s}", "icon": "mail", "btn": "View", "action": lambda: (select_tab("AI Voice"), dashboard.show_smart_messaging())})
    high_tasks = [t for t in tasks if not t.get("done") and t.get("priority") == "high"]
    if high_tasks:
        alerts.append({"title": high_tasks[0]["text"], "sub": "High priority task pending", "icon": "list", "btn": "View", "action": lambda: (select_tab("Settings"), dashboard.show_tasks_page())})
    if len(alerts) < 3:
        alerts.append({"title": f"Disk at {int(disk_v)}% capacity", "sub": "Run system & RAG check", "icon": "disk", "btn": "Run", "action": run_system_scan})
    if len(alerts) < 3:
        alerts.append({"title": "Voice & Face Biometrics", "sub": f"Voice samples: {voice_auth.sample_count()}", "icon": "shield", "btn": "View", "action": open_voice_enroll_dialog})

    has_groq = bool(os.getenv("GROQ_API_KEY"))
    ol_avail = bool(_live_cache["ollama"].get("available"))
    prov_cnt = (2 if has_groq else 0) + 1 + (1 if ol_avail else 0)
    router_sum = model_router.summary()
    last_dec = router_sum.get("last") or {}
    active_m = str(last_dec.get("model") or MODEL).split("/")[-1][:16]
    l_mode = _get_listening_mode()
    diagnostics = [
        {"label": "AI MODEL", "sub": f"Tier: {last_dec.get('tier', 'auto').upper()}", "value": active_m, "icon": "spark"},
        {"label": "AI PROVIDERS", "sub": "Ready", "value": f"{prov_cnt} available", "icon": "brain"},
        {"label": "VOICE", "sub": f"Mode: {l_mode.upper()}" if running else "Standby", "value": "On" if running else "Off", "icon": "mic"},
        {"label": "CONNECTED APPS", "sub": "Linked", "value": f"{online_devs} of {len(devices)}", "icon": "apps"},
        {"label": "MEMORY", "sub": "In use", "value": f"{int(ram_v)}%", "icon": "ram"},
        {"label": "STORAGE", "sub": "Used", "value": f"{int(disk_v)}%", "icon": "disk"},
        {"label": "RUNNING FOR", "sub": "Since start", "value": _format_uptime(time.time() - _session_start_ts), "icon": "clock"},
    ]

    ops = []
    try:
        ops.extend(live_planner.snapshot_for_hud(limit=3))
    except Exception:
        pass
    try:
        ops.extend(job_runner.active_hud_ops(limit=2))
    except Exception:
        pass
    if not ops:
        pres_on = bool(settings.get("presence_guard", True))
        ops = [
            {
                "title": "Presence & Security Guard",
                "sub": "Monitoring active session" if pres_on else "Paused in settings",
                "pct": 100 if pres_on else 0,
                "right_label": "ACTIVE" if pres_on else "PAUSED",
                "state": "done" if pres_on else "pending",
            },
            {
                "title": f"Local RAG ({rag_cnt} indexed)",
                "sub": state["text"] if running else "Hybrid BM25 + semantic index ready",
                "pct": 100 if rag_cnt else 0,
                "right_label": "READY" if rag_cnt else "EMPTY",
                "state": "done" if rag_cnt else "pending",
            },
        ]

    drafts = messaging_hub.list_items(status="draft") if "messaging_hub" in globals() else []
    pending_list = approval_gate.list_pending()
    if pending_list:
        head_req = pending_list[0]
        crit_tag = "CRITICAL • " if head_req.get("critical") else ""
        ny = {
            "count": len(pending_list) + len(drafts) + len(afiles),
            "kind": "warn",
            "title": head_req.get("label", "Confirm action"),
            "sub": f"{crit_tag}Queue: {len(pending_list)} awaiting confirmation",
            "approve_lbl": "Approve",
            "decline_lbl": "Decline",
            "on_approve": _approve_pending_confirm,
            "on_decline": _decline_pending_confirm,
        }
    elif drafts:
        d0 = drafts[0]
        ny = {
            "count": len(drafts) + len(afiles),
            "kind": "mail",
            "title": f"{d0.get('channel', 'msg').title()} to {d0.get('recipient', 'Contact')}",
            "sub": "Draft ready for approval",
            "approve_lbl": "Approve",
            "decline_lbl": "Decline",
            "on_approve": lambda item=d0: threading.Thread(target=lambda: messaging_hub.send_item_now(item["channel"], item.get("recipient", ""), item.get("body", ""), subject=item.get("subject", ""), target=item.get("target", ""), item_id=item["id"]), daemon=True).start(),
            "on_decline": lambda item=d0: (messaging_hub.cancel_item(item["id"]), hud_view.refresh_dynamic()),
        }
    elif afiles:
        ny = {
            "count": len(afiles),
            "kind": "warn",
            "title": f"{len(afiles)} Security Audit Event(s)",
            "sub": "Review numeric log in Security Alerts",
            "approve_lbl": "View",
            "decline_lbl": "Clear",
            "on_approve": lambda: (select_tab("Settings"), dashboard.show_security_alerts()),
            "on_decline": lambda: _live_cache.update({"alert_files": []}),
        }
    else:
        ny = {
            "count": 0,
            "kind": "mail",
            "title": "No pending approvals",
            "sub": "All systems autonomous",
            "approve_lbl": "Messages",
            "decline_lbl": "Dismiss",
            "on_approve": lambda: (select_tab("AI Voice"), dashboard.show_smart_messaging()),
            "on_decline": lambda: log("Jarvis: Queue clear."),
        }

    pend_tasks = [t for t in tasks if not t.get("done")]
    next_ev = _live_cache["cal_events"][0] if _live_cache["cal_events"] else None
    right_now = [
        {
            "icon": "check",
            "title": f"Best next step: {pend_tasks[0]['text']}" if pend_tasks else "Best next step: Voice Briefing",
            "sub": f"{len(pend_tasks)} task(s) pending" if pend_tasks else "Tap to start morning briefing",
            "action": (lambda: (select_tab("Settings"), dashboard.show_tasks_page())) if pend_tasks else (lambda: _execute_command_text("good morning")),
        },
        {
            "icon": "cpu",
            "title": f"CPU usage at {int(cpu_v)}%",
            "sub": "System load elevated" if cpu_v > 75 else "System load normal",
            "action": lambda: select_tab("AI Core"),
        },
        {
            "icon": "calendar" if next_ev else "spark",
            "title": f"Next: {next_ev['title']}" if next_ev else (_live_cache["last_reply"] or "Ready for voice or text"),
            "sub": f"{next_ev['time']} — {next_ev['sub']}" if next_ev else f"{len(memory['facts'])} learned memory facts",
            "action": (lambda: (select_tab("Settings"), dashboard.show_schedule_page())) if next_ev else (lambda: select_tab("AI Voice")),
        },
    ]

    providers = [
        {"name": "Groq Cloud", "icon": "spark", "color": "#a78bfa", "online": has_groq and (ai_stats["ok"] is not False), "standby": False, "status": "Connected" if has_groq else "No API Key"},
        {"name": "Whisper STT", "icon": "mic", "color": "#38bdf8", "online": has_groq, "standby": False, "status": "Connected" if has_groq else "No API Key"},
        {"name": "Edge Neural TTS", "icon": "speaker", "color": "#2de89d", "online": not tts_muted["on"], "standby": tts_muted["on"], "status": "Muted" if tts_muted["on"] else "Connected"},
        {"name": "Ollama Local", "icon": "brain", "color": "#f5b041", "online": ol_avail, "standby": not ol_avail, "status": f"Connected ({_live_cache['ollama'].get('model')})" if ol_avail else "Standby"},
        {"name": "Agent Tools", "icon": "mcp", "color": "#60a5fa", "online": True, "standby": False, "status": f"Connected ({len(loaded_features)} modules)"},
    ]

    freq_cmds = [(h.title()[:24], h) for h in top_habits(4)]
    if len(freq_cmds) < 4:
        freq_cmds.extend([("Morning Briefing", "good morning"), ("Check Tasks", "my tasks"), ("PC Health", "pc health"), ("Read Email", "read my email")][:4 - len(freq_cmds)])
    voice_cmds = {
        "Today": [("Check my tasks", "my tasks"), ("Open Calendar", "show my schedule"), ("Morning briefing", "good morning"), ("PC Health check", "pc health")],
        "Frequent": freq_cmds[:4],
        "System": [("Show phone QR", "show phone qr"), ("Start Hand Mode", "start hand control"), ("Take Screenshot", "take a screenshot"), ("Lock Jarvis", "lock jarvis")],
    }

    priv_summary = privacy_ctrl.status_summary()
    return {
        "commander_name": settings.get("commander_name") or "Muhammad Ali",
        "running": running,
        "locked": flags["locked"],
        "asleep": flags["asleep"],
        "hand_on": hand_mode["on"],
        "phone_connected": ph_ok,
        "tts_muted": tts_muted["on"],
        "auto_approve": bool(settings.get("auto_approve", False)),
        "privacy": priv_summary,
        "permission_mode": permission_policy.mode(),
        "model_router": router_sum,
        "undo_count": len(undo_mgr.list_entries(limit=50)),
        "alert_count": len(afiles) + len(pending_list),
        "weather": _live_cache["weather"],
        "net_online": _live_cache["net_online"],
        "metrics": {
            "cpu": int(round(cpu)) if cpu is not None else None,
            "ram": int(round(ram)) if ram is not None else None,
            "disk": int(round(disk)) if disk is not None else None,
            "net_speed": _live_cache["net_speed"],
            "power": pwr_txt,
            "uptime": _format_uptime(sys_up_secs),
            "health": health,
        },
        "devices": devices,
        "schedule": _live_cache["cal_events"],
        "alerts": alerts,
        "diagnostics": diagnostics,
        "tasks": tasks,
        "operations": ops,
        "needs_you": ny,
        "right_now": right_now,
        "providers": providers,
        "voice_cmds": voice_cmds,
    }


root = tk.Tk()
root.title(f"J.A.R.V.I.S. {HUD_VERSION} — Command Center")
try:
    _ico_path = os.path.join(_RESOURCE_DIR, "jarvis.ico")
    if os.path.isfile(_ico_path):
        root.iconbitmap(_ico_path)
except Exception:
    pass
_sw, _sh = root.winfo_screenwidth(), root.winfo_screenheight()
_win_w = min(1520, max(1080, _sw - 36))
_win_h = min(870, max(650, _sh - 64))
root.geometry(f"{_win_w}x{_win_h}+{max(0, (_sw - _win_w) // 2)}+{max(0, (_sh - _win_h) // 2 - 10)}")
root.configure(bg=BG)
root.minsize(1040, 640)
root.bind("<Control-k>", open_command_palette)
root.bind("<Control-K>", open_command_palette)
root.bind("<Control-q>", lambda e: on_close(force_exit=True))
root.bind("<Control-Q>", lambda e: on_close(force_exit=True))
root.bind("<Escape>", lambda e: stop_speaking())

hud_view = JarvisHudView(root, {
    "get_snapshot": _build_hud_snapshot,
    "get_audio_meter": lambda: audio_meter,
    "select_tab": select_tab,
    "get_dashboard_frame": lambda internal_name: dashboard.show(internal_name) if "dashboard" in globals() else None,
    "hide_dashboard": lambda: dashboard.hide() if "dashboard" in globals() else None,
    "toggle_mic": toggle,
    "send_chat": send_typed_chat,
    "cmd_palette": open_command_palette,
    "open_help": open_help_dialog,
    "hide_tray": lambda: hide_to_tray(),
    "lock_jarvis": lambda: lock_jarvis(),
    "show_phone_qr": lambda: show_phone_qr_popup(),
    "open_alerts": lambda: (select_tab("Settings"), dashboard.show_security_alerts()),
    "open_schedule": lambda: (select_tab("Settings"), dashboard.show_schedule_page()),
    "add_folder": add_study_folder,
    "prompt_new_task": prompt_new_task,
    "toggle_task": _toggle_task_item,
    "run_system_scan": run_system_scan,
    "test_llm": test_llm,
    "run_command": _execute_command_text,
    "emergency_stop": emergency_stop,
    "take_control": take_control,
    "toggle_hand": toggle_hand_control,
    "toggle_speak": _toggle_speak_responses,
    "toggle_auto_approve": _toggle_auto_approve,
    "toggle_local_only": _toggle_local_only_mode,
    "undo_last": _undo_last_ui,
})

feed = hud_view.feed
chat_entry = hud_view.chat_entry
task_box = hud_view.task_box
task_entry = hud_view.task_entry

proactive = ProactiveWatcher(
    os.path.join(_BASE_DIR, "watchers.json"),
    lambda: running,
    speak_queue.append,
    log,
    get_settings_fn=lambda: load_json(SETTINGS_FILE, {}),
    get_events_fn=lambda off=0: calendar_mgr.list_events(day_offset=off),
    get_tasks_fn=lambda: tasks,
    get_jobs_fn=lambda limit=12: job_runner.list_jobs(limit=limit),
    trigger_briefing_fn=morning_briefing,
)


def _get_idle_lock_minutes():
    try:
        return max(0, int(load_json(SETTINGS_FILE, {}).get("idle_lock_minutes", DEFAULT_IDLE_LOCK_MINUTES)))
    except Exception:
        return DEFAULT_IDLE_LOCK_MINUTES


def _set_idle_lock_minutes(mins):
    st = load_json(SETTINGS_FILE, {})
    st["idle_lock_minutes"] = max(0, int(mins))
    save_json(SETTINGS_FILE, st)


def _cycle_idle_lock_setting():
    opts = [0, 2, 5, 10, 15]
    cur = _get_idle_lock_minutes()
    nxt = opts[(opts.index(cur) + 1) % len(opts)] if cur in opts else 5
    _set_idle_lock_minutes(nxt)
    log(f"Jarvis: Idle auto-lock {'disabled' if nxt == 0 else f'set to {nxt} minutes'}.")


def _toggle_tray_close_setting():
    st = load_json(SETTINGS_FILE, {})
    nxt = not bool(st.get("minimize_to_tray", True))
    st["minimize_to_tray"] = nxt
    save_json(SETTINGS_FILE, st)
    log(f"Jarvis: Close button will {'minimize to System Tray' if nxt else 'exit Jarvis'}.")


def _toggle_win_startup_setting():
    cur = get_startup_enabled()
    ok = set_startup_enabled(not cur, os.path.abspath(__file__))
    if ok:
        log(f"Jarvis: Windows startup {'enabled' if not cur else 'disabled'}.")
    else:
        log("Jarvis: Could not update Windows startup registry entry.")


def _cycle_walkaway_setting():
    st = load_json(SETTINGS_FILE, {})
    cur_on = bool(st.get("presence_guard", True))
    cur_s = int(st.get("walkaway_seconds", 45))
    opts = [0, 30, 45, 60, 90]
    cur_val = cur_s if cur_on else 0
    nxt = opts[(opts.index(cur_val) + 1) % len(opts)] if cur_val in opts else 45
    if nxt == 0:
        st["presence_guard"] = False
        log("Jarvis: Presence Guard (walk-away & shoulder-surfer) disabled.")
    else:
        st["presence_guard"] = True
        st["walkaway_seconds"] = nxt
        log(f"Jarvis: Presence Guard enabled (walk-away lock: {nxt}s).")
    save_json(SETTINGS_FILE, st)
    if "presence_guard" in globals():
        presence_guard.reset()


def _toggle_surfer_lock_setting():
    st = load_json(SETTINGS_FILE, {})
    nxt = not bool(st.get("surfer_autolock", False))
    st["surfer_autolock"] = nxt
    save_json(SETTINGS_FILE, st)
    log(f"Jarvis: Shoulder-surfer auto-lock {'ON' if nxt else 'OFF'}.")


def _get_voice_auth_mode():
    if not voice_auth.has_profile():
        return "off"
    st = load_json(SETTINGS_FILE, {})
    m = str(st.get("voice_auth_mode", "sensitive")).lower().strip()
    return m if m in ("off", "sensitive", "strict") else "sensitive"


def _record_voice_clip(timeout_s=8.5, max_speech_s=4.5):
    """Capture one spoken phrase via sounddevice with simple energy VAD."""
    chunk = int(0.1 * fs)
    # Brief ambient noise calibration (0.35s)
    cal = sd.rec(int(0.35 * fs), samplerate=fs, channels=1, dtype="int16")
    sd.wait()
    noise_lvl = float(np.sqrt(np.mean(cal.astype("float32") ** 2)))
    threshold = max(min(noise_lvl, 700.0) * 2.6, 130.0)

    frames = []
    started = False
    loud = 0
    quiet = 0.0
    waited = 0.0
    spoken = 0.0
    with sd.InputStream(samplerate=fs, channels=1, dtype="int16", blocksize=chunk) as stream:
        while True:
            data, _ = stream.read(chunk)
            lvl = float(np.sqrt(np.mean(data.astype("float32") ** 2)))
            if not started:
                waited += 0.1
                frames.append(data.copy())
                frames = frames[-4:]
                loud = loud + 1 if lvl > threshold else 0
                if loud >= 2:
                    started = True
                elif waited >= timeout_s:
                    return None
            else:
                frames.append(data.copy())
                spoken += 0.1
                if lvl < threshold * 0.7:
                    quiet += 0.1
                    if quiet >= 0.9 and spoken >= 0.7:
                        break
                else:
                    quiet = 0.0
                if spoken >= max_speech_s:
                    break
    return np.concatenate(frames).reshape(-1) if frames else None


def enroll_voice(speak=None, update=False, on_progress=None):
    """Enroll or update the owner's voiceprint using 4 spoken phrases."""
    prompts = VOICE_ENROLL_PROMPTS[:2] if update else VOICE_ENROLL_PROMPTS
    vectors = []
    stop_speaking()
    mic_enroll_event.set()
    try:
        with mic_capture_lock:
            if speak and not on_progress:
                speak(f"Voice {'update' if update else 'enrollment'} starting. Please repeat {len(prompts)} short phrases clearly.")
            for idx, phrase in enumerate(prompts, start=1):
                if on_progress:
                    on_progress(idx, len(prompts), phrase, "listening")
                elif speak:
                    speak(f"Phrase {idx} of {len(prompts)}: {phrase}")
                else:
                    log(f"Voice Enroll ({idx}/{len(prompts)}): Say -> {phrase}")

                captured = None
                for attempt in range(2):
                    clip = _record_voice_clip(timeout_s=8.5, max_speech_s=4.5)
                    emb, info = extract_voice_embedding(clip, sample_rate=fs) if clip is not None else (None, {"reason": "timeout"})
                    if emb is not None:
                        captured = emb
                        break
                    if attempt == 0:
                        msg = "Too quiet or short — please speak that phrase again clearly."
                        if on_progress:
                            on_progress(idx, len(prompts), phrase, msg)
                        elif speak:
                            speak(msg)
                if captured is None:
                    err = f"Voice enrollment stopped at phrase {idx}: no clear speech detected."
                    if on_progress:
                        on_progress(idx, len(prompts), phrase, "failed")
                    elif speak:
                        speak(err)
                    else:
                        log("Jarvis: " + err)
                    return False
                vectors.append(captured)
                if on_progress:
                    on_progress(idx, len(prompts), phrase, "captured")

        total = voice_auth.save_embeddings(vectors, append=update)
        st = load_json(SETTINGS_FILE, {})
        if not update and st.get("voice_auth_mode") in (None, "", "off"):
            st["voice_auth_mode"] = "sensitive"
            save_json(SETTINGS_FILE, st)
        root.after(0, lambda: dashboard.refresh_active() if "dashboard" in globals() else None)
        ok_msg = f"Voiceprint saved ({total} samples). Voice Guard is active in {_get_voice_auth_mode().upper()} mode."
        if speak:
            speak(ok_msg)
        else:
            log("Jarvis: " + ok_msg)
        return True
    finally:
        mic_enroll_event.clear()


def _cycle_voice_guard_setting():
    if not voice_auth.has_profile():
        log("Jarvis: No voiceprint enrolled yet. Click '🎙 Enroll Voice' or say 'enroll my voice' first.")
        return
    cur = _get_voice_auth_mode()
    order = ["off", "sensitive", "strict"]
    nxt = order[(order.index(cur) + 1) % len(order)] if cur in order else "sensitive"
    st = load_json(SETTINGS_FILE, {})
    st["voice_auth_mode"] = nxt
    save_json(SETTINGS_FILE, st)
    desc = {
        "off": "OFF",
        "sensitive": "SENSITIVE (sensitive commands only)",
        "strict": "STRICT (all voice commands)",
    }[nxt]
    log(f"Jarvis: Voice Biometric Guard set to {desc}.")


def open_voice_enroll_dialog():
    pal = THEMES[theme_state["mode"]]
    win = tk.Toplevel(root)
    win.title("JARVIS Voice Biometric Enrollment")
    win.geometry("500x310")
    win.configure(bg=pal["panel"])
    win.transient(root)
    win.lift()

    has_prof = voice_auth.has_profile()
    tk.Label(win, text="🎙  VOICE BIOMETRIC ENROLLMENT", bg=pal["panel"], fg=pal["cyan"],
             font=("Consolas", 13, "bold")).pack(pady=(14, 4))
    sub_lbl = tk.Label(
        win,
        text=(f"Current profile: {voice_auth.sample_count()} samples ({_get_voice_auth_mode().upper()})"
              if has_prof else "Enroll 4 short phrases so sensitive commands only run for your voice."),
        bg=pal["panel"], fg=pal["dim"], font=("Consolas", 9),
    )
    sub_lbl.pack(pady=(0, 10))

    card = tk.Frame(win, bg=pal["bg"], highlightbackground=pal["edge"], highlightthickness=1)
    card.pack(fill="both", expand=True, padx=16, pady=(0, 10))
    step_lbl = tk.Label(card, text="Click Start and read each prompt aloud when asked.",
                        bg=pal["bg"], fg=pal["cyan"], font=("Consolas", 10, "bold"))
    step_lbl.pack(pady=(12, 6))
    phrase_lbl = tk.Label(card, text=f'"{VOICE_ENROLL_PROMPTS[0]}"', bg=pal["bg"], fg=pal["text"],
                          font=("Segoe UI", 12, "bold"), wraplength=430, justify="center")
    phrase_lbl.pack(padx=12, pady=(4, 8))
    prog_lbl = tk.Label(card, text="Ready", bg=pal["bg"], fg=pal["dim"], font=("Consolas", 9))
    prog_lbl.pack(pady=(0, 10))

    btns = tk.Frame(win, bg=pal["panel"])
    btns.pack(fill="x", padx=16, pady=(0, 12))
    start_btn = tk.Button(btns, text="Start 4-Phrase Enrollment", bg="#0b3a5e", fg="#ffffff",
                          relief="flat", font=("Consolas", 9, "bold"), padx=12, pady=5, cursor="hand2")
    start_btn.pack(side="left", padx=(0, 6))

    def _run_enroll(update=False):
        start_btn.config(state="disabled")

        def _prog(i, total, phrase, state_txt):
            def _ui():
                if not win.winfo_exists():
                    return
                step_lbl.config(text=f"Phrase {i} of {total}")
                phrase_lbl.config(text=f'"{phrase}"')
                if state_txt == "listening":
                    prog_lbl.config(text="🔴 Listening... Speak naturally now.", fg="#37e6a0")
                elif state_txt == "captured":
                    prog_lbl.config(text="✔ Captured!", fg="#37e6a0")
                elif state_txt == "failed":
                    prog_lbl.config(text="✖ Failed — no clear speech detected. Click Start to retry.", fg="#ff6b6b")
                else:
                    prog_lbl.config(text=state_txt, fg="#ffb347")
            root.after(0, _ui)

        def _bg():
            ok = enroll_voice(speak=None, update=update, on_progress=_prog)
            def _done():
                if not win.winfo_exists():
                    return
                start_btn.config(state="normal")
                if ok:
                    step_lbl.config(text="Enrollment Complete ✔")
                    prog_lbl.config(text=f"Saved {voice_auth.sample_count()} voiceprint samples.", fg="#37e6a0")
                    sub_lbl.config(text=f"Current profile: {voice_auth.sample_count()} samples ({_get_voice_auth_mode().upper()})")
            root.after(0, _done)

        threading.Thread(target=_bg, daemon=True).start()

    start_btn.config(command=lambda: _run_enroll(update=False))
    if has_prof:
        tk.Button(btns, text="+ Add 2 Samples", command=lambda: _run_enroll(update=True),
                  bg=pal["entry"], fg=pal["text"], relief="flat", font=("Consolas", 9, "bold"),
                  padx=10, pady=5, cursor="hand2").pack(side="left", padx=(0, 6))

        def _reset_prof():
            voice_auth.clear_profile()
            st = load_json(SETTINGS_FILE, {})
            st["voice_auth_mode"] = "off"
            save_json(SETTINGS_FILE, st)
            dashboard.refresh_active()
            sub_lbl.config(text="Voice profile cleared.")
            prog_lbl.config(text="Deleted voice_embeddings.npy", fg="#ff7878")

        tk.Button(btns, text="Reset Profile", command=_reset_prof, bg=pal["entry"], fg="#ff7878",
                  relief="flat", font=("Consolas", 9, "bold"), padx=10, pady=5, cursor="hand2").pack(side="left")

    tk.Button(btns, text="Close", command=win.destroy, bg=pal["entry"], fg=pal["text"],
              relief="flat", font=("Consolas", 9, "bold"), padx=10, pady=5, cursor="hand2").pack(side="right")


def _ask_clip_text(prompt):
    msgs = [{"role": "user", "content": prompt}]
    return groq_chat(msgs) or offline_llm.chat(msgs)


def _get_clip_text():
    try:
        import pyperclip
        txt = (pyperclip.paste() or "").strip()
        if txt:
            return txt
    except Exception:
        pass
    items = clip_history.list_items(1)
    return items[0]["text"] if items else ""


def _set_clip_text(text):
    try:
        import pyperclip
        pyperclip.copy(text)
    except Exception:
        pass


screen_clip_ai = ScreenClipboardAI(
    ask_text_fn=_ask_clip_text,
    ask_vision_fn=ask_vision,
    get_clipboard_fn=_get_clip_text,
    set_clipboard_fn=_set_clip_text,
    privacy_ctrl=privacy_ctrl,
)


def _on_scheduled_message_dispatch(item, ok, msg):
    who = item.get("recipient") or item.get("target")
    ch_name = "WhatsApp" if item.get("channel") == "whatsapp" else "Email"
    text = f"Scheduled {ch_name} sent to {who}." if ok else f"Scheduled {ch_name} to {who} failed: {msg}"
    if running:
        speak_queue.append(text)
    try:
        root.after(0, lambda: dashboard.refresh_active() if "dashboard" in globals() else None)
    except Exception:
        pass


messaging_hub = MessagingHub(
    os.path.join(_BASE_DIR, "scheduled_messages.json"),
    ask_text_fn=_ask_clip_text,
    resolve_contact_fn=find_contact,
    send_whatsapp_fn=do_whatsapp,
    send_email_fn=do_email,
    get_email_cfg_fn=_get_email_cfg,
    log_fn=log,
    on_dispatch=_on_scheduled_message_dispatch,
)


def _run_hud_routine(name):
    def _sp(msg):
        if running:
            speak_queue.append(msg)
        else:
            log("Jarvis: " + msg)

    ok, msg = routine_mgr.run_routine(name, run_chain_any, _sp)
    log("Routines: " + msg)
    root.after(0, lambda: dashboard.refresh_active() if "dashboard" in globals() else None)


def _clear_chat_history():
    history.clear()
    memory["last_chat"] = []
    save_memory(memory)


dashboard = HudDashboard(hud_view.canvas, {
    "base_dir": _BASE_DIR,
    "theme": lambda: THEMES[theme_state["mode"]],
    "get_state": lambda: {
        "model": MODEL,
        "ai_stats": ai_stats,
        "running": running,
        "voice": EDGE_VOICE,
        "lang": user_lang,
        "friend_mode": friend_mode,
        "hand_mode": hand_mode,
        "flags": flags,
        "agent_names": AGENT_NAMES,
        "agent_state": agent_state,
        "face_ready": _biometric_ready(),
        "face_enrolled": _has_biometric_profile(),
        "biometric_error": biometric_init_error,
        "biometric_audit": biometric_auth.audit if biometric_auth is not None else None,
        "biometric_session": biometric_auth.session_manager if biometric_auth is not None else None,
        "biometric_cfg": biometric_cfg,
        "voice_samples": voice_auth.sample_count(),
        "settings": load_json(SETTINGS_FILE, {}),
        "win_startup": get_startup_enabled(),
        "telegram_running": telegram_bridge.running if "telegram_bridge" in globals() else False,
        "telegram_user": telegram_bridge.bot_username if "telegram_bridge" in globals() else "",
        "loaded_features": loaded_features,
        "mcp_mgr": mcp_mgr,
        "proactive": proactive,
        "tasks": tasks,
        "reminders": reminders,
    },
    "offline_llm": offline_llm,
    "memory": memory,
    "save_memory": save_memory,
    "sem_mem": sem_mem,
    "rag": rag,
    "add_study_folder": add_study_folder,
    "get_history": lambda: history,
    "clear_history": _clear_chat_history,
    "load_json": lambda name, default: load_json(os.path.join(_BASE_DIR, name), default),
    "save_json": lambda name, data: save_json(os.path.join(_BASE_DIR, name), data),
    "add_reminder": add_reminder,
    "project_vault": project_vault,
    "verify_face": verify_face,
    "update_face": lambda: threading.Thread(target=lambda: enroll_face(lambda m: speak_queue.append(m) if running else log("Jarvis: " + m), update=True), daemon=True).start(),
    "face_diag": face_diag,
    "test_llm": test_llm,
    "refresh_info": refresh_info,
    "log": log,
    "speak": lambda msg: speak_queue.append(msg) if running else log("Jarvis: " + msg),
    "cycle_idle_lock": _cycle_idle_lock_setting,
    "toggle_tray_close": _toggle_tray_close_setting,
    "toggle_win_startup": _toggle_win_startup_setting,
    "show_phone_qr": lambda: show_phone_qr_popup(),
    "open_telegram": lambda: open_telegram_dialog(),
    "open_gmail_setup": lambda: open_gmail_setup_dialog(),
    "get_contacts": lambda: contacts,
    "save_contact": _save_contact_entry,
    "delete_contact": _delete_contact_entry,
    "cycle_walkaway": _cycle_walkaway_setting,
    "toggle_surfer_lock": _toggle_surfer_lock_setting,
    "open_voice_enroll": open_voice_enroll_dialog,
    "cycle_voice_guard": _cycle_voice_guard_setting,
    "routine_mgr": routine_mgr,
    "run_routine": _run_hud_routine,
    "clip_history": clip_history,
    "screen_clip_ai": screen_clip_ai,
    "messaging_hub": messaging_hub,
    "parse_schedule_time": parse_schedule_time,
    "toggle_mic": toggle,
    "toggle_hand": toggle_hand_control,
    "toggle_friend": toggle_friend_mode,
    "stop_speaking": stop_speaking,
    "toggle_theme": lambda: apply_theme("light" if theme_state["mode"] == "dark" else "dark"),
    "lock_jarvis": lambda: lock_jarvis(),
    "save_tasks": save_tasks,
    "refresh_tasks": refresh_tasks,
    "add_task": add_task,
    "finish_task": finish_task,
    "set_commander_name": _set_commander_name,
    "privacy_ctrl": privacy_ctrl,
    "permission_policy": permission_policy,
    "undo_mgr": undo_mgr,
    "approval_gate": approval_gate,
    "audit_logger": audit_logger,
    "model_router": model_router,
    "project_notes": project_notes,
    "memory_file": MEMORY_FILE,
    "toggle_local_only": _toggle_local_only_mode,
    "cycle_permission_mode": _cycle_permission_mode,
    "cycle_model_tier": _cycle_model_tier_mode,
    "cycle_listening_mode": _cycle_listening_mode,
    "cycle_ptt_hotkey": _cycle_ptt_hotkey,
    "toggle_barge_in": _toggle_barge_in,
    "get_listening_mode": _get_listening_mode,
    "get_ptt_hotkey_label": ptt_monitor.hotkey_label,
    "is_barge_in": _is_barge_in_enabled,
    "run_morning_briefing": lambda: threading.Thread(target=lambda: morning_briefing(lambda m: speak_queue.append(m) if running else log("Briefing: " + m), mode="morning"), daemon=True).start(),
    "run_evening_briefing": lambda: threading.Thread(target=lambda: morning_briefing(lambda m: speak_queue.append(m) if running else log("Wrap-Up: " + m), mode="evening"), daemon=True).start(),
    "undo_last": _undo_last_ui,
    "reload_state_fn": _reload_state_after_undo,
    "live_planner": live_planner,
    "job_runner": job_runner,
    "calendar_mgr": calendar_mgr,
    "mcp_health_check": lambda: mcp_mgr.health_check(reconnect=True),
    "run_rag_sync_job": run_rag_sync_job,
    "run_system_scan": run_system_scan,
})

lock_overlay = tk.Frame(root, bg="#030a16")
tk.Label(lock_overlay, text="\U0001F512  J.A.R.V.I.S. SECURITY LOCK", bg="#030a16", fg=CYAN,
         font=px_font(FONT_DISPLAY, 24, "bold")).pack(pady=(38, 4))
tk.Label(lock_overlay, text="REAL-TIME NEURAL FACE + LIVENESS AUTHENTICATION (ANTI-PHOTO / ANTI-CARD)", bg="#030a16", fg=DIM,
         font=px_font(FONT_DISPLAY, 11)).pack(pady=(0, 14))
lock_cam_box = tk.Frame(lock_overlay, bg="#061529", highlightbackground=CYAN, highlightthickness=2, width=456, height=342)
lock_cam_box.pack(pady=(0, 14))
lock_cam_box.pack_propagate(False)
lock_cam_lbl = tk.Label(lock_cam_box, text="Camera ready.\nClick 'SCAN FACE TO UNLOCK' below.", bg="#061529", fg=DIM,
                        font=px_font(FONT_MONO, 12))
lock_cam_lbl.pack(fill="both", expand=True)
lock_status_lbl = tk.Label(lock_overlay, text="Look at the webcam to verify your face...", bg="#030a16", fg=TEXT,
                           font=px_font(FONT_UI, 13, "bold"))
lock_status_lbl.pack(pady=(0, 14))

_cam_ui = {"last_ts": 0.0, "img": None, "popup": None, "pop_lbl": None, "pop_status": None, "pop_img": None}


def _set_lock_status(msg):
    try:
        root.after(0, lambda m=msg: lock_status_lbl.config(text=m))
    except Exception:
        pass


def _push_cam_frame(bgr_frame, prompt=""):
    now = time.time()
    if now - _cam_ui["last_ts"] < 0.045:
        return
    _cam_ui["last_ts"] = now
    try:
        import cv2
        from PIL import Image, ImageTk
        # Mirror horizontally for display only so user left/right matches the on-screen preview.
        rgb = cv2.cvtColor(bgr_frame[:, ::-1, :], cv2.COLOR_BGR2RGB)
        pil_img = Image.fromarray(rgb).resize((440, 330))
    except Exception:
        return

    def _render():
        try:
            tk_img = ImageTk.PhotoImage(pil_img)
            if flags["locked"]:
                _cam_ui["img"] = tk_img
                lock_cam_lbl.config(image=tk_img, text="")
                if prompt:
                    lock_status_lbl.config(text=prompt)
            else:
                if _cam_ui["popup"] is None or not _cam_ui["popup"].winfo_exists():
                    pop = tk.Toplevel(root)
                    pop.title("JARVIS Real-Time Face Check")
                    pop.geometry("480x420")
                    pop.configure(bg="#040a14")
                    pop.transient(root)
                    _cam_ui["pop_status"] = tk.Label(pop, text="Look at camera...", bg="#040a14", fg=CYAN,
                                                     font=("Consolas", 11, "bold"))
                    _cam_ui["pop_status"].pack(pady=(10, 6))
                    _cam_ui["pop_lbl"] = tk.Label(pop, bg="#08172b", width=440, height=330)
                    _cam_ui["pop_lbl"].pack(padx=12, pady=(0, 12))
                    _cam_ui["popup"] = pop
                _cam_ui["pop_img"] = tk_img
                _cam_ui["pop_lbl"].config(image=tk_img)
                if prompt and _cam_ui["pop_status"] is not None:
                    _cam_ui["pop_status"].config(text=prompt)
        except Exception:
            pass

    try:
        root.after(0, _render)
    except Exception:
        pass


def _clear_cam_preview():
    def _clr():
        _cam_ui["img"] = None
        try:
            lock_cam_lbl.config(image="", text="Camera standby.\nClick 'SCAN FACE TO UNLOCK' to retry.")
        except Exception:
            pass
        if _cam_ui["popup"] is not None:
            try:
                _cam_ui["popup"].destroy()
            except Exception:
                pass
            _cam_ui["popup"] = None
            _cam_ui["pop_lbl"] = None
            _cam_ui["pop_status"] = None
            _cam_ui["pop_img"] = None

    try:
        root.after(0, _clr)
    except Exception:
        pass


def sync_lock_overlay():
    try:
        if flags["locked"]:
            lock_overlay.place(relx=0, rely=0, relwidth=1, relheight=1)
            lock_overlay.lift()
        else:
            lock_overlay.place_forget()
            _clear_cam_preview()
    except Exception:
        pass


def _check_and_show_intruder_alerts(speak_fn=None):
    with _face_sec_lock:
        pending = list(face_sec.get("pending_alerts", []))
        if not pending:
            return
        face_sec["pending_alerts"] = []

    msg = f"Security notice: {len(pending)} failed or spoofed biometric event(s) logged while locked."
    log("Jarvis: " + msg)
    if speak_fn:
        try:
            speak_fn(msg)
        except Exception:
            pass


def _on_jarvis_unlocked(speak_fn=None):
    last_activity["ts"] = time.time()
    if "presence_guard" in globals():
        presence_guard.reset()
    sync_lock_overlay()
    root.after(200, lambda: _check_and_show_intruder_alerts(speak_fn))


def lock_jarvis(reason=None):
    if biometric_auth is not None:
        try:
            biometric_auth.session_manager.lock(reason or "manual_lock")
        except Exception:
            pass
    flags["locked"] = True
    _set_lock_status(reason or "Jarvis is locked (ONNX Biometrics). Look at the camera to unlock.")
    sync_lock_overlay()
    threading.Thread(target=project_vault.auto_relock_session, daemon=True).start()
    return True


def show_hud_window():
    try:
        root.deiconify()
        root.state("normal")
        root.lift()
        root.focus_force()
        sync_lock_overlay()
    except Exception:
        pass


def hide_to_tray():
    try:
        root.withdraw()
        if "tray_icon" in globals() and tray_icon is not None:
            tray_icon.notify("JARVIS Command Center", "Running in background. Double-click the tray icon to reopen.")
    except Exception:
        pass


def _open_alerts_from_tray():
    show_hud_window()
    if not flags["locked"]:
        select_tab("Productivity & Vault")
        dashboard.show_security_alerts()


def _check_idle_autolock():
    try:
        if not flags["locked"] and _face_lock_enabled():
            if not _has_active_biometric_session():
                lock_jarvis("Biometric session token expired. Re-authenticate.")
            else:
                mins = _get_idle_lock_minutes()
                if mins > 0:
                    win_idle = get_windows_idle_seconds()
                    voice_idle = time.time() - last_activity["ts"]
                    idle_s = min(win_idle, voice_idle)
                    if idle_s >= mins * 60:
                        if lock_jarvis(f"Auto-locked after {mins} min inactivity (Biometric-Only)."):
                            log(f"Security: Auto-locked after {mins} min inactivity.")
                            if "tray_icon" in globals() and tray_icon is not None:
                                tray_icon.notify("JARVIS Security Lock", f"Auto-locked after {mins} min inactivity.")
    except Exception:
        pass
    root.after(15000, _check_idle_autolock)


_phone_qr_win = {"win": None, "img": None}


def show_phone_qr_popup(port=8765):
    if flags["locked"]:
        sync_lock_overlay()
        return
    if not phone["server"]:
        start_phone_server(lambda m: log("Jarvis: " + m), port=port)
    if not phone["server"]:
        return

    existing = _phone_qr_win.get("win")
    if existing is not None and existing.winfo_exists():
        existing.lift()
        existing.focus_force()
        return

    settings = load_json(SETTINGS_FILE, {})
    url = f"http://{lan_ip()}:{port}/?key={settings.get('phone_token', '')}"
    pal = THEMES[theme_state["mode"]]

    win = tk.Toplevel(root)
    win.title("JARVIS Phone Companion — Scan QR")
    win.geometry("420x500")
    win.configure(bg=pal["panel"])
    win.transient(root)
    _phone_qr_win["win"] = win

    tk.Label(win, text="📱  SCAN TO CONNECT PHONE", bg=pal["panel"], fg=pal["cyan"],
             font=("Consolas", 13, "bold")).pack(pady=(14, 2))
    tk.Label(win, text="Point your phone camera at this QR code (same Wi-Fi)",
             bg=pal["panel"], fg=pal["dim"], font=("Segoe UI", 9)).pack(pady=(0, 10))

    qr_lbl = tk.Label(win, bg="#ffffff", bd=2, relief="flat")
    qr_lbl.pack(pady=(0, 10))
    try:
        from PIL import ImageTk
        pil_qr = generate_qr_pil(url, size=240, border=20)
        tk_qr = ImageTk.PhotoImage(pil_qr)
        _phone_qr_win["img"] = tk_qr
        qr_lbl.config(image=tk_qr)
    except Exception as e:
        qr_lbl.config(text=f"QR Error: {e}", bg=pal["bg"], fg=pal["text"])

    status_lbl = tk.Label(win, text="", bg=pal["panel"], fg=pal["dim"], font=("Consolas", 9, "bold"))
    status_lbl.pack(pady=(0, 6))
    tk.Label(win, text=url, bg=pal["bg"], fg=pal["text"], font=("Consolas", 8),
             wraplength=380, padx=8, pady=6).pack(fill="x", padx=18, pady=(0, 10))

    def _poll_conn():
        if not win.winfo_exists():
            return
        if not phone["server"]:
            status_lbl.config(text="○ Phone Server Stopped", fg="#ff6b6b")
        elif mobile_bridge.is_phone_connected():
            status_lbl.config(text="● Phone Connected", fg=GREEN)
        else:
            status_lbl.config(text="○ Waiting for phone scan...", fg=pal["dim"])
        win.after(1200, _poll_conn)

    def _copy_link():
        root.clipboard_clear()
        root.clipboard_append(url)
        log("Jarvis: Phone Companion URL copied to clipboard.")

    def _ring():
        if mobile_bridge.is_phone_connected():
            mobile_bridge.push_command("ring")
            log("Jarvis: Sent ring signal to connected phone.")
        else:
            status_lbl.config(text="Scan the QR on your phone first!", fg="#ffd327")

    def _stop_srv():
        stop_phone_server(lambda m: log("Jarvis: " + m))
        win.destroy()

    bar = tk.Frame(win, bg=pal["panel"])
    bar.pack(fill="x", padx=18, pady=(0, 12))
    tk.Button(bar, text="Copy Link", command=_copy_link, bg="#0b3a5e", fg="#ffffff",
              relief="flat", font=("Consolas", 9, "bold"), padx=10, pady=4, cursor="hand2").pack(side="left", padx=(0, 6))
    tk.Button(bar, text="Ring Phone", command=_ring, bg=pal["entry"], fg=pal["text"],
              relief="flat", font=("Consolas", 9, "bold"), padx=10, pady=4, cursor="hand2").pack(side="left", padx=(0, 6))
    tk.Button(bar, text="Stop Hub", command=_stop_srv, bg=pal["entry"], fg="#ff7878",
              relief="flat", font=("Consolas", 9, "bold"), padx=8, pady=4, cursor="hand2").pack(side="left")
    tk.Button(bar, text="Close", command=win.destroy, bg=pal["entry"], fg=pal["text"],
              relief="flat", font=("Consolas", 9, "bold"), padx=10, pady=4, cursor="hand2").pack(side="right")
    _poll_conn()


def _get_telegram_token():
    return (os.getenv("TELEGRAM_BOT_TOKEN") or load_json(SETTINGS_FILE, {}).get("telegram_token", "")).strip()


def _get_telegram_chat_id():
    return str(os.getenv("TELEGRAM_CHAT_ID") or load_json(SETTINGS_FILE, {}).get("telegram_chat_id", "")).strip()


def _on_telegram_paired(cid):
    st = load_json(SETTINGS_FILE, {})
    st["telegram_chat_id"] = str(cid)
    save_json(SETTINGS_FILE, st)


def _handle_telegram_cmd(text, cid, bridge):
    raw = text.strip()
    low = raw.lower()
    log("Telegram: " + raw)

    if low in ("/start", "/help", "help"):
        bridge.send_message(
            "JARVIS Remote Commands:\n"
            "/status - PC health, lock & task count\n"
            "/lock - Lock Jarvis (Face-Only) & Vault\n"
            "/lockpc - Lock Windows workstation\n"
            "/screenshot - Capture & send laptop screen\n"
            "/alerts - Check & send latest Security Alert photo\n"
            "/find <name> - Search laptop files\n"
            "/tasks - Pending tasks\n"
            "/addtask <text> - Add task\n"
            "/say <text> - Speak aloud on laptop\n"
            "Or send any Jarvis command (when unlocked).",
            chat_id=cid,
        )
        return

    if low == "/status":
        h = get_pc_health()
        bat = f"{h['battery']}%" if h.get("battery") is not None else "AC/NA"
        pend = sum(1 for t in tasks if not t.get("done"))
        bridge.send_message(
            f"JARVIS Status:\n"
            f"Lock: {'LOCKED (Face-Only)' if flags['locked'] else 'Unlocked'}\n"
            f"Voice: {'Listening' if running else 'Standby'}\n"
            f"CPU: {h.get('cpu')}% | RAM: {h.get('ram')}% | Disk: {h.get('disk')}%\n"
            f"Battery: {bat} | Net: {'Online' if h.get('online') else 'Offline'}\n"
            f"Pending Tasks: {pend}",
            chat_id=cid,
        )
        return

    if low in ("/lock", "lock", "lock jarvis"):
        root.after(0, lambda: lock_jarvis("Locked remotely via Telegram (Biometric-Only)."))
        bridge.send_message("Locked Jarvis (revoked session token) and re-locked Project Vault.", chat_id=cid)
        return

    if low in ("/lockpc", "lock pc", "lock laptop"):
        root.after(0, lambda: lock_jarvis("Locked remotely via Telegram (Biometric-Only)."))
        try:
            ctypes.windll.user32.LockWorkStation()
            bridge.send_message("Windows workstation and Jarvis locked.", chat_id=cid)
        except Exception as e:
            bridge.send_message(f"LockWorkStation error: {e}", chat_id=cid)
        return

    if low == "/alerts":
        events = biometric_auth.audit.read_recent(limit=8) if biometric_auth is not None else []
        if not events:
            bridge.send_message("No biometric audit events recorded.", chat_id=cid)
        else:
            lines = [
                f"- {ev.get('ts_utc', '')[:19]} [{ev.get('event')}] stage={ev.get('stage')} reason={ev.get('reason')}"
                for ev in events
            ]
            bridge.send_message("Recent biometric audit log:\n" + "\n".join(lines), chat_id=cid)
        return

    if flags["locked"] or not _has_active_biometric_session():
        bridge.send_message(
            "Jarvis is locked on the laptop (biometric session expired or locked). Remote security commands (/status, /lock, /lockpc, /alerts) still work.",
            chat_id=cid,
        )
        return

    if low in ("/screenshot", "screenshot"):
        path = take_screenshot()
        if path and os.path.isfile(path):
            ok = bridge.send_photo(path, caption="Laptop Screenshot", chat_id=cid)
            if not ok:
                bridge.send_message(f"Screenshot saved at {path}, but upload failed.", chat_id=cid)
        else:
            bridge.send_message("Could not capture screenshot.", chat_id=cid)
        return

    if low.startswith("/find "):
        q = raw[6:].strip()
        hits = find_on_laptop(q, project_dir=_BASE_DIR, max_results=8,
                              exclude_fn=lambda p: bool(project_vault.is_protected_path(p))) if q else []
        if not hits:
            bridge.send_message(f"No files found matching '{q}'.", chat_id=cid)
        else:
            lines = [f"- {h['path']}" for h in hits]
            bridge.send_message("Found:\n" + "\n".join(lines), chat_id=cid)
        return

    if low == "/tasks":
        pend = [t["text"] for t in tasks if not t.get("done")]
        bridge.send_message(("Pending tasks:\n- " + "\n- ".join(pend[:15])) if pend else "No pending tasks.", chat_id=cid)
        return

    if low.startswith("/addtask "):
        txt = raw[9:].strip()
        if txt:
            root.after(0, lambda t=txt: add_task(t))
            bridge.send_message(f"Added task: {txt}", chat_id=cid)
        return

    if low.startswith("/say "):
        txt = raw[5:].strip()
        if txt:
            if running:
                speak_queue.append(txt)
            log("Telegram Say: " + txt)
            bridge.send_message("Spoken on laptop.", chat_id=cid)
        return

    reply = run_phone_command(raw)
    bridge.send_message(reply or "Done.", chat_id=cid)


def _on_telegram_approval(req_id, approved, cid):
    if flags["locked"] or not _has_active_biometric_session():
        telegram_bridge.send_message(
            "Jarvis is locked on the laptop. Remote approval denied (fail-closed).",
            chat_id=cid,
        )
        return
    try:
        res = approval_gate.resolve(bool(approved))
        log(f"Telegram: Approval {req_id} -> {'APPROVED' if approved else 'DENIED'} ({res})")
    except Exception as exc:
        log(f"Telegram approval resolve error: {exc}")


safety_policy = SafetyPolicy()
session_compactor = SessionCompactor(max_tokens=100_000, keep_recent_turns=6)
owner_profile_md = load_owner_profile(_BASE_DIR)
cron_routines = load_cron_yaml(os.path.join(_BASE_DIR, "workspace", "CRON.yaml"))


def _run_subagent_task(spec, task, _ctx):
    if spec.allowed_tier.value == "READ_ONLY":
        hits = rag.search(task, k=3) if "rag" in globals() and rag is not None else []
        if hits:
            return f"[{spec.name}] Top local matches:\n" + "\n".join(
                f"- {h.get('path', 'doc')}: {str(h.get('snippet', ''))[:160]}" for h in hits
            )
    return f"[{spec.name} | tier={spec.allowed_tier.value} | thinking={spec.default_thinking_level}] Queued task: {task}"


subagent_orchestrator = SubAgentOrchestrator(runner_fn=_run_subagent_task)


telegram_bridge = TelegramBridge(
    _get_telegram_token,
    _get_telegram_chat_id,
    _on_telegram_paired,
    _handle_telegram_cmd,
    log,
    on_approval=_on_telegram_approval,
)


def open_telegram_dialog():
    if flags["locked"]:
        sync_lock_overlay()
        return
    pal = THEMES[theme_state["mode"]]
    st = load_json(SETTINGS_FILE, {})
    win = tk.Toplevel(root)
    win.title("JARVIS Telegram Remote Bridge")
    win.geometry("470x370")
    win.configure(bg=pal["panel"])
    win.transient(root)

    tk.Label(win, text="✈  TELEGRAM REMOTE BOT (OUTSIDE WI-FI)", bg=pal["panel"], fg=pal["cyan"],
             font=("Consolas", 12, "bold")).pack(anchor="w", padx=16, pady=(14, 4))
    tk.Label(win, text="Create a bot with @BotFather on Telegram, paste the token below, then send the pairing code.",
             bg=pal["panel"], fg=pal["dim"], font=("Segoe UI", 9), wraplength=430, justify="left").pack(anchor="w", padx=16, pady=(0, 10))

    tk.Label(win, text="Bot Token:", bg=pal["panel"], fg=pal["text"], font=("Consolas", 9, "bold")).pack(anchor="w", padx=16)
    tok_ent = tk.Entry(win, bg=pal["entry"], fg=pal["text"], insertbackground=pal["cyan"],
                       relief="flat", font=("Consolas", 9), show="*")
    tok_ent.pack(fill="x", padx=16, pady=(2, 8), ipady=4)
    cur_tok = _get_telegram_token()
    if cur_tok:
        tok_ent.insert(0, cur_tok)

    auto_var = tk.BooleanVar(value=bool(st.get("telegram_autostart", True)))
    tk.Checkbutton(win, text="Auto-start Telegram bot when JARVIS launches", variable=auto_var,
                   bg=pal["panel"], fg=pal["text"], selectcolor=pal["bg"],
                   activebackground=pal["panel"], activeforeground=pal["text"],
                   font=("Segoe UI", 9)).pack(anchor="w", padx=14, pady=(0, 8))

    info_lbl = tk.Label(win, text="", bg=pal["bg"], fg=pal["text"], font=("Consolas", 9),
                        justify="left", anchor="w", padx=10, pady=8)
    info_lbl.pack(fill="x", padx=16, pady=(0, 12))

    def _refresh_tg_lbl():
        cid = _get_telegram_chat_id()
        pair_line = f"Authorized Chat ID: {cid}" if cid else f"Pair Command: /pair {telegram_bridge.pair_code}"
        bot_line = f"Running (@{telegram_bridge.bot_username})" if telegram_bridge.running else "Stopped"
        err_line = f"\nLast Error: {telegram_bridge.last_error}" if telegram_bridge.last_error else ""
        info_lbl.config(text=f"Status: {bot_line}\n{pair_line}{err_line}")

    def _save_and_start():
        tok = tok_ent.get().strip()
        cfg = load_json(SETTINGS_FILE, {})
        if tok and tok != os.getenv("TELEGRAM_BOT_TOKEN", ""):
            cfg["telegram_token"] = tok
        cfg["telegram_autostart"] = bool(auto_var.get())
        save_json(SETTINGS_FILE, cfg)
        info_lbl.config(text="Connecting to Telegram API...")
        win.update_idletasks()

        def _go():
            ok, msg = telegram_bridge.start()
            log(f"Telegram: {'Started (' + msg + ')' if ok else 'Failed: ' + msg}")
            try:
                win.after(0, _refresh_tg_lbl)
                root.after(0, dashboard.refresh_active)
            except Exception:
                pass

        threading.Thread(target=_go, daemon=True).start()

    def _stop_tg():
        telegram_bridge.stop()
        log("Telegram: Bot stopped.")
        _refresh_tg_lbl()
        dashboard.refresh_active()

    def _reset_pair():
        cfg = load_json(SETTINGS_FILE, {})
        cfg.pop("telegram_chat_id", None)
        save_json(SETTINGS_FILE, cfg)
        _refresh_tg_lbl()

    bar = tk.Frame(win, bg=pal["panel"])
    bar.pack(fill="x", padx=16, pady=(0, 12))
    tk.Button(bar, text="Save & Start", command=_save_and_start, bg="#0b3a5e", fg="#ffffff",
              relief="flat", font=("Consolas", 9, "bold"), padx=10, pady=4, cursor="hand2").pack(side="left", padx=(0, 6))
    tk.Button(bar, text="Stop Bot", command=_stop_tg, bg=pal["entry"], fg="#ff7878",
              relief="flat", font=("Consolas", 9, "bold"), padx=8, pady=4, cursor="hand2").pack(side="left", padx=(0, 6))
    tk.Button(bar, text="Reset Pair", command=_reset_pair, bg=pal["entry"], fg=pal["text"],
              relief="flat", font=("Consolas", 9, "bold"), padx=8, pady=4, cursor="hand2").pack(side="left")
    tk.Button(bar, text="Close", command=win.destroy, bg=pal["entry"], fg=pal["text"],
              relief="flat", font=("Consolas", 9, "bold"), padx=10, pady=4, cursor="hand2").pack(side="right")
    _refresh_tg_lbl()


def open_gmail_setup_dialog():
    if flags["locked"]:
        sync_lock_overlay()
        return
    pal = THEMES[theme_state["mode"]]
    cfg = _get_email_cfg()
    win = tk.Toplevel(root)
    win.title("JARVIS Gmail / SMTP & IMAP Setup")
    win.geometry("540x520")
    win.configure(bg=pal["panel"])
    win.transient(root)

    tk.Label(win, text="✉  GMAIL / EMAIL PROTOCOLS (SMTP + IMAP)", bg=pal["panel"], fg=pal["cyan"],
             font=("Consolas", 12, "bold")).pack(anchor="w", padx=16, pady=(14, 4))
    tk.Label(
        win,
        text="Configure sending (SMTP SSL 465 / STARTTLS 587) & reading (IMAP SSL 993). Saves to .env and settings.",
        bg=pal["panel"], fg=pal["dim"], font=("Segoe UI", 9), wraplength=500, justify="left",
    ).pack(anchor="w", padx=16, pady=(0, 10))

    form = tk.Frame(win, bg=pal["panel"])
    form.pack(fill="x", padx=16)

    def _row(label, initial="", show=""):
        r = tk.Frame(form, bg=pal["panel"])
        r.pack(fill="x", pady=3)
        tk.Label(r, text=label, width=18, anchor="w", bg=pal["panel"], fg=pal["text"],
                 font=("Consolas", 9, "bold")).pack(side="left")
        ent = tk.Entry(r, bg=pal["entry"], fg=pal["text"], insertbackground=pal["cyan"],
                       relief="flat", font=("Consolas", 9), show=show)
        ent.pack(side="left", fill="x", expand=True, ipady=4)
        if initial:
            ent.insert(0, str(initial))
        return ent

    ent_email = _row("Email Address:", cfg.get("email", ""))
    ent_name = _row("Display Name:", cfg.get("from_name", ""))
    ent_pwd = _row("App Password:", cfg.get("password", ""), show="*")
    ent_smtp_h = _row("SMTP Host:", cfg.get("smtp_host", "smtp.gmail.com"))
    ent_smtp_p = _row("SMTP Port:", cfg.get("smtp_port", 465))
    ent_smtp_s = _row("SMTP Security:", cfg.get("smtp_security", "ssl"))
    ent_imap_h = _row("IMAP Host:", cfg.get("imap_host", "imap.gmail.com"))
    ent_imap_p = _row("IMAP Port:", cfg.get("imap_port", 993))
    ent_imap_f = _row("IMAP Folder:", cfg.get("imap_folder", "INBOX"))

    presets = tk.Frame(win, bg=pal["panel"])
    presets.pack(fill="x", padx=16, pady=(8, 6))

    def _apply_preset(port, sec):
        ent_smtp_h.delete(0, tk.END)
        ent_smtp_h.insert(0, "smtp.gmail.com")
        ent_smtp_p.delete(0, tk.END)
        ent_smtp_p.insert(0, str(port))
        ent_smtp_s.delete(0, tk.END)
        ent_smtp_s.insert(0, sec)
        ent_imap_h.delete(0, tk.END)
        ent_imap_h.insert(0, "imap.gmail.com")
        ent_imap_p.delete(0, tk.END)
        ent_imap_p.insert(0, "993")
        ent_imap_f.delete(0, tk.END)
        ent_imap_f.insert(0, "INBOX")

    def _toggle_pwd():
        cur = ent_pwd.cget("show")
        ent_pwd.config(show="" if cur else "*")

    tk.Button(presets, text="Gmail SSL (465)", command=lambda: _apply_preset(465, "ssl"),
              bg=pal["entry"], fg=pal["text"], relief="flat", font=("Consolas", 8, "bold"),
              padx=8, pady=3, cursor="hand2").pack(side="left", padx=(0, 5))
    tk.Button(presets, text="Gmail STARTTLS (587)", command=lambda: _apply_preset(587, "starttls"),
              bg=pal["entry"], fg=pal["text"], relief="flat", font=("Consolas", 8, "bold"),
              padx=8, pady=3, cursor="hand2").pack(side="left", padx=(0, 5))
    tk.Button(presets, text="Show/Hide Password", command=_toggle_pwd,
              bg=pal["entry"], fg=pal["text"], relief="flat", font=("Consolas", 8, "bold"),
              padx=8, pady=3, cursor="hand2").pack(side="right")

    status_lbl = tk.Label(
        win,
        text="Tip: Use a 16-character Google App Password (2-Step Verification must be ON, and IMAP enabled in Gmail).",
        bg=pal["bg"], fg=pal["text"], font=("Consolas", 8), justify="left", anchor="w", padx=10, pady=8, wraplength=490,
    )
    status_lbl.pack(fill="x", padx=16, pady=(4, 10))

    def _collect():
        try:
            sp = int(ent_smtp_p.get().strip() or 465)
        except ValueError:
            sp = 465
        try:
            ip = int(ent_imap_p.get().strip() or 993)
        except ValueError:
            ip = 993
        sec = (ent_smtp_s.get().strip().lower() or "ssl")
        if sec not in ("ssl", "starttls", "none"):
            sec = "ssl"
        return {
            "email": ent_email.get().strip(),
            "from_name": ent_name.get().strip(),
            "password": ent_pwd.get().strip(),
            "smtp_host": ent_smtp_h.get().strip() or "smtp.gmail.com",
            "smtp_port": sp,
            "smtp_security": sec,
            "imap_host": ent_imap_h.get().strip() or "imap.gmail.com",
            "imap_port": ip,
            "imap_folder": ent_imap_f.get().strip() or "INBOX",
        }

    def _save_cfg():
        d = _collect()
        st = load_json(SETTINGS_FILE, {})
        st.update({
            "email_address": d["email"],
            "email_from_name": d["from_name"],
            "smtp_host": d["smtp_host"],
            "smtp_port": d["smtp_port"],
            "smtp_security": d["smtp_security"],
            "imap_host": d["imap_host"],
            "imap_port": d["imap_port"],
            "imap_folder": d["imap_folder"],
        })
        save_json(SETTINGS_FILE, st)
        env_updates = {
            "EMAIL_ADDRESS": d["email"],
            "EMAIL_FROM_NAME": d["from_name"],
            "SMTP_HOST": d["smtp_host"],
            "SMTP_PORT": str(d["smtp_port"]),
            "SMTP_SECURITY": d["smtp_security"],
            "IMAP_HOST": d["imap_host"],
            "IMAP_PORT": str(d["imap_port"]),
            "IMAP_FOLDER": d["imap_folder"],
        }
        if d["password"]:
            env_updates["EMAIL_APP_PASSWORD"] = d["password"]
        save_env_keys(os.path.join(_BASE_DIR, ".env"), env_updates)
        status_lbl.config(text="Saved SMTP + IMAP settings to .env and settings.json.")
        log(f"Email Setup: Saved SMTP ({d['smtp_host']}:{d['smtp_port']} {d['smtp_security']}) & IMAP ({d['imap_host']}:{d['imap_port']}).")

    def _test_both():
        d = _collect()
        status_lbl.config(text="Testing SMTP & IMAP connections...")
        win.update_idletasks()

        def _bg():
            res = test_email_protocols(d)
            msg = f"{res['smtp_msg']}\n{res['imap_msg']}"
            log("Email Protocol Test:\n" + msg)
            try:
                win.after(0, lambda: status_lbl.config(text=msg))
            except Exception:
                pass

        threading.Thread(target=_bg, daemon=True).start()

    bar = tk.Frame(win, bg=pal["panel"])
    bar.pack(fill="x", padx=16, pady=(0, 12))
    tk.Button(bar, text="💾 Save Config", command=_save_cfg, bg="#0b3a5e", fg="#ffffff",
              relief="flat", font=("Consolas", 9, "bold"), padx=10, pady=4, cursor="hand2").pack(side="left", padx=(0, 6))
    tk.Button(bar, text="🔌 Test SMTP + IMAP", command=_test_both, bg=pal["entry"], fg=pal["cyan"],
              relief="flat", font=("Consolas", 9, "bold"), padx=10, pady=4, cursor="hand2").pack(side="left")
    tk.Button(bar, text="Close", command=win.destroy, bg=pal["entry"], fg=pal["text"],
              relief="flat", font=("Consolas", 9, "bold"), padx=10, pady=4, cursor="hand2").pack(side="right")


def _toggle_presence_from_tray():
    st = load_json(SETTINGS_FILE, {})
    nxt = not bool(st.get("presence_guard", True))
    st["presence_guard"] = nxt
    save_json(SETTINGS_FILE, st)
    presence_guard.reset()
    log(f"Jarvis: Presence Guard {'enabled' if nxt else 'disabled'}.")


def _on_presence_walkaway(secs):
    def _do():
        if flags["locked"]:
            return
        if lock_jarvis(f"Walk-away auto-lock ({secs}s absent, Face-Only)."):
            log(f"Security: Walk-away auto-lock triggered ({secs}s absent).")
            if "tray_icon" in globals() and tray_icon is not None:
                tray_icon.notify("JARVIS Walk-Away Lock", f"Locked automatically after {secs}s away.")

    root.after(0, _do)


def _on_presence_surfer(frame, count, do_lock, scores=None):
    _record_security_event("presence_alert", "presence", "shoulder_surfer", scores=scores or {"face_count": count})
    msg = f"Security Alert: {count} faces detected behind screen! Logged in audit trail."
    log(msg)
    if "tray_icon" in globals() and tray_icon is not None:
        tray_icon.notify("JARVIS Shoulder-Surfer Alert", "Someone else is looking at your screen!")
    if do_lock:
        root.after(0, lambda: lock_jarvis("Locked: Shoulder-surfer detected (Biometric-Only)."))
    elif running:
        speak_queue.append("Heads up Ali, someone else appears to be looking at your screen.")


def _on_presence_stranger(frame, scores=None):
    _record_security_event("presence_alert", "presence", "unrecognized_person", scores=scores)
    log("Security Alert: Unrecognized/spoofed person at unlocked laptop! Locking JARVIS (no image saved).")
    if "tray_icon" in globals() and tray_icon is not None:
        tray_icon.notify("JARVIS Security Lock", "Unrecognized person detected — locking Jarvis!")
    root.after(0, lambda: lock_jarvis("Locked: Unrecognized person detected (Biometric-Only)."))


presence_guard = PresenceWatcher(
    base_dir=_RESOURCE_DIR,
    profile_path=biometric_cfg.profile_path,
    is_enabled=lambda: bool(load_json(SETTINGS_FILE, {}).get("presence_guard", True)),
    is_busy=lambda: (
        flags["locked"]
        or hand_mode["on"]
        or (biometric_auth is not None and biometric_auth.lockout.is_locked())
    ),
    acquire_cam_mutex=lambda: face_scan_mutex.acquire(blocking=False),
    release_cam_mutex=face_scan_mutex.release,
    open_cam=open_camera,
    get_walkaway_sec=lambda: int(load_json(SETTINGS_FILE, {}).get("walkaway_seconds", 45)),
    get_surfer_autolock=lambda: bool(load_json(SETTINGS_FILE, {}).get("surfer_autolock", False)),
    get_idle_sec=get_windows_idle_seconds,
    on_walkaway=_on_presence_walkaway,
    on_surfer=_on_presence_surfer,
    on_stranger=_on_presence_stranger,
    cfg=biometric_cfg,
    shared_auth=biometric_auth,
)


tray_icon = WinTrayIcon(
    "JARVIS Command Center",
    actions=[
        ("Show JARVIS HUD", lambda: root.after(0, show_hud_window)),
        (lambda: "Stop Listening" if running else "Start Listening", lambda: root.after(0, toggle)),
        ("Lock JARVIS (Face-Only)", lambda: root.after(0, lambda: (show_hud_window(), lock_jarvis("Locked from System Tray (Face-Only).")))),
        (lambda: f"Presence Guard: {'ON' if load_json(SETTINGS_FILE, {}).get('presence_guard', True) else 'OFF'}", lambda: root.after(0, _toggle_presence_from_tray)),
        ("Security Alerts", lambda: root.after(0, _open_alerts_from_tray)),
        None,
        ("Exit JARVIS", lambda: root.after(0, lambda: on_close(force_exit=True))),
    ],
)


def unlock_via_face():
    if not flags["locked"]:
        sync_lock_overlay()
        return
    if not _biometric_ready():
        _set_lock_status(f"Fail-Closed: {biometric_init_error or 'Biometric pipeline unavailable.'}")
        return
    if not _has_biometric_profile():
        _set_lock_status("No encrypted profile enrolled. Starting first-time liveness enrollment...")

        def _enroll_first():
            stop_hand_control()
            if not face_scan_mutex.acquire(blocking=False):
                _set_lock_status("Biometric camera scanner is currently busy.")
                return
            try:
                ok, msg = biometric_auth.enroll_from_camera(
                    owner_name=load_json(SETTINGS_FILE, {}).get("commander_name") or biometric_cfg.owner_name,
                    camera_index=biometric_cfg.camera_index,
                    status_cb=lambda m: _set_lock_status(m),
                    frame_cb=_push_cam_frame,
                )
                _clear_cam_preview()
                face_diag["msg"] = "" if ok else msg
                if ok:
                    if "dashboard" in globals() and hasattr(dashboard, "refresh_active"):
                        root.after(0, dashboard.refresh_active)
                    _set_lock_status("Encrypted profile created! Click SCAN FACE TO UNLOCK to authenticate.")
                else:
                    _set_lock_status(msg or "Enrollment denied.")
            finally:
                face_scan_mutex.release()

        threading.Thread(target=_enroll_first, daemon=True).start()
        return

    _set_lock_status("Starting ONNX biometric check... Look directly at the webcam.")

    def _scan():
        if verify_face(speak_queue.append if running else None):
            flags["locked"] = False
            sp = speak_queue.append if running else None
            root.after(0, lambda: _on_jarvis_unlocked(sp))
            log("Jarvis: ONNX biometric pipeline & liveness verified. Session token issued.")
            if running:
                speak_queue.append("Welcome back Muhammad Ali.")
        else:
            _set_lock_status(face_diag.get("msg") or "Verification failed. Adjust lighting and click Scan Face again.")

    threading.Thread(target=_scan, daemon=True).start()


tk.Button(lock_overlay, text="\U0001F4F7  SCAN FACE TO UNLOCK", command=unlock_via_face,
          bg="#1267b5", fg="white", activebackground=CYAN, activeforeground="#030a16",
          relief="flat", highlightbackground=CYAN, highlightthickness=1,
          font=px_font(FONT_DISPLAY, 14, "bold"), padx=28, pady=12, cursor="hand2").pack()
tk.Label(lock_overlay, text="Or say: 'Jarvis, unlock'  (CLI: python -m security.biometric_auth --enroll)", bg="#030a16", fg=DIM,
         font=px_font(FONT_MONO, 11)).pack(pady=(14, 0))


def _auto_startup_face_check():
    if flags["locked"] and not running and _has_biometric_profile():
        unlock_via_face()


def _init_background_subsystems():
    try:
        clip_history.start()
    except Exception as e:
        print("Clipboard history error:", repr(e))
    try:
        run_rag_sync_job()
    except Exception as e:
        print("RAG sync error:", repr(e))
    try:
        srv = mcp_mgr.load()
        if srv:
            print("MCP servers loaded:", srv)
    except Exception as e:
        print("MCP init error:", repr(e))
    try:
        st = load_json(SETTINGS_FILE, {})
        if _get_telegram_token() and bool(st.get("telegram_autostart", True)):
            ok, msg = telegram_bridge.start()
            print("Telegram bridge:", msg if ok else ("error: " + msg))
    except Exception as e:
        print("Telegram init error:", repr(e))
    try:
        presence_guard.start(interval_s=8.0)
    except Exception as e:
        print("Presence guard init error:", repr(e))
    try:
        ptt_monitor.start()
    except Exception as e:
        print("PTT monitor init error:", repr(e))
    try:
        messaging_hub.start_scheduler(interval_s=5.0)
    except Exception as e:
        print("Messaging scheduler init error:", repr(e))


root.protocol("WM_DELETE_WINDOW", on_close)
audit_logger.install_exception_hooks(ui_log_fn=log)
tray_icon.start()
refresh_info()
update_clock()
_track_active_win()
update_gauges()
update_agents()
update_llm()
refresh_tasks()
check_reminders()
load_features()
threading.Thread(target=_init_background_subsystems, daemon=True).start()
root.after(500, init_hud_hwnd)
root.after(100, sync_lock_overlay)
root.after(900, _auto_startup_face_check)
root.after(2500, auto_start)
root.after(15000, _check_idle_autolock)
update_weather()
update_net()
root.after(800, _refresh_side_telemetry)
animate()
root.mainloop()