"""Agentic LLM tool-calling router, schema validator, retry logic, offline tool loop, and streaming helper."""
import json
import os
import random
import re
import shlex
import subprocess
import threading
import time
import urllib.parse
import requests

from core.laptop_ops import (
    create_file_smart,
    create_folder_smart,
    find_on_laptop,
    install_python_package,
    install_windows_app,
)
from core.privacy import redact_messages, redact_secrets
from core.text_encoding import decode_http_utf8, fix_mojibake


BUILTIN_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "manage_tasks",
            "description": "Add, list, complete, or clear the user's to-do tasks.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["list", "add", "complete", "clear"]},
                    "text": {"type": "string", "description": "Task description for add/complete."},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "manage_reminders",
            "description": "Set an alarm, timer, or reminder, or list/clear active ones.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["set", "list", "clear"]},
                    "when_text": {"type": "string", "description": "Natural time like 'in 10 minutes' or 'at 9 pm'."},
                    "text": {"type": "string", "description": "What to remind about."},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "app_control",
            "description": "Open a desktop app, folder, or URL, or close an app (close asks confirmation).",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["open_app", "close_app", "open_url"]},
                    "target": {"type": "string", "description": "App name, folder name, or URL."},
                },
                "required": ["action", "target"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "system_control",
            "description": "Control laptop volume, brightness, media play/pause, screenshot, weather, or current time.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["volume_up", "volume_down", "mute", "brightness_up", "brightness_down",
                                 "screenshot", "play_pause", "next_track", "prev_track", "lock_screen",
                                 "virtual_desktop_next", "virtual_desktop_prev", "virtual_desktop_new",
                                 "weather", "time"],
                    },
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "media_and_search",
            "description": "Search Google for live facts, look up Wikipedia, or play a song/video on YouTube.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["search_web", "play_youtube", "wiki"]},
                    "query": {"type": "string"},
                },
                "required": ["action", "query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_local_files",
            "description": "Search the user's indexed PDFs, lecture notes, Documents/Jarvis files, and project code.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Topic or keywords to find in local documents."},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "memory_tool",
            "description": "Save a new personal fact/goal about the user or recall relevant stored memories.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["remember", "recall"]},
                    "text": {"type": "string"},
                },
                "required": ["action", "text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "screen_computer_use",
            "description": "Look at the laptop screen (read errors/UI), click a visible button/link, type text, press keys, or scroll.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["inspect", "click", "type", "press", "scroll"]},
                    "target": {"type": "string", "description": "Question for inspect, UI element for click, or key combo like 'ctrl+s'."},
                    "text": {"type": "string", "description": "Text to type or scroll amount (e.g. '-500')."},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "feature_action",
            "description": "Run a Jarvis feature command: start/stop pomodoro, flashcards, quiz me, expenses/breakdown, word/excel doc, translate, email, calendar, hand control, friend mode, face-only lock (enroll my face, face login on, lock jarvis), protected projects vault (protect project, unlock project, project vault), calculator, unit/currency/timezone convert, habits, daily schedule, focus timer/stats, snippets, work/study/night mode, pc health, screen recording, clipboard history, ring my phone, call/sms contact.",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "Normalized command like 'start pomodoro', 'read my email', 'start hand control', 'pc health', 'ring my phone'."},
                },
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_folder_or_file",
            "description": "Create a new folder or file on the laptop. Automatically uses VS Code / Desktop / active window context when location is not stated.",
            "parameters": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": ["folder", "file"]},
                    "name": {"type": "string", "description": "Name of folder or file (e.g. 'Python' or 'app.py')."},
                    "location": {"type": "string", "description": "Optional location like 'desktop', 'documents', 'vs code', or a folder path."},
                    "content": {"type": "string", "description": "Optional initial content if kind='file'."},
                },
                "required": ["kind", "name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "find_and_open_on_laptop",
            "description": "Find a misplaced file or folder anywhere across Desktop, Documents, Downloads, OneDrive, and drives, and optionally open it.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "File or folder name (or partial name) to find."},
                    "open_first": {"type": "boolean", "description": "Whether to open the best match automatically (default true)."},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "install_package_or_app",
            "description": "Install a Python package (via pip) or a Windows app (via winget) after asking user confirmation.",
            "parameters": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": ["python", "app"]},
                    "name": {"type": "string", "description": "Package or app name (e.g. 'pandas', 'vlc', 'git')."},
                },
                "required": ["kind", "name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "research_in_app",
            "description": "Search or research inside a specific app (youtube, chrome, google, explorer, spotify, files) and return/open results.",
            "parameters": {
                "type": "object",
                "properties": {
                    "app_name": {"type": "string", "description": "Target app: youtube, chrome, google, explorer, spotify, or files."},
                    "query": {"type": "string", "description": "What to search or research."},
                },
                "required": ["app_name", "query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "undo_last_action",
            "description": "List reversible file/folder/state operations or roll back the latest JARVIS action.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["list", "undo"]},
                    "entry_id": {"type": "string", "description": "Optional specific journal entry ID to undo."},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "workspace_command",
            "description": "Run an allowlisted workspace developer command (git status/diff/log/branch/add/commit/push, pytest, python -m unittest, python -m py_compile, npm test/build, pip list/check, rg).",
            "parameters": {
                "type": "object",
                "properties": {
                    "cmd": {"type": "string", "description": "Allowlisted command to run inside the workspace."},
                    "cwd": {"type": "string", "description": "Optional workspace subfolder (defaults to active project root)."},
                    "background": {"type": "boolean", "description": "Run asynchronously in BackgroundJobRunner and return job_id."},
                    "timeout": {"type": "integer", "description": "Timeout in seconds (default 45, max 180)."},
                },
                "required": ["cmd"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "manage_calendar",
            "description": "List, create, reschedule, or cancel calendar events across Google/Outlook/Local calendars with transactional rollback backup.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["list", "create", "reschedule", "cancel"]},
                    "day_offset": {"type": "integer", "description": "Day offset from today for listing (0=today, 1=tomorrow)."},
                    "title": {"type": "string", "description": "Event title (required for create)."},
                    "day_iso": {"type": "string", "description": "YYYY-MM-DD date string (defaults to today)."},
                    "time_str": {"type": "string", "description": "Start time, e.g. '03:00 PM'."},
                    "duration_min": {"type": "integer", "description": "Duration in minutes (default 30)."},
                    "attendees": {"type": "array", "items": {"type": "string"}, "description": "Optional attendee emails."},
                    "event_id": {"type": "string", "description": "Event ID or exact title to reschedule or cancel."},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "background_jobs",
            "description": "List, inspect stdout/stderr logs, cancel, or start long-running background jobs (RAG sync, system scan).",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["list", "get", "cancel", "submit_rag_sync", "submit_system_scan"]},
                    "job_id": {"type": "string", "description": "Background job ID for get or cancel."},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "delegate_subagent",
            "description": "Delegate a bounded, isolated sub-task to a specialized role (researcher, coder, or reviewer) and get a concise structured report.",
            "parameters": {
                "type": "object",
                "properties": {
                    "role": {"type": "string", "enum": ["researcher", "coder", "reviewer"]},
                    "task": {"type": "string", "description": "Clear task description for the sub-agent."},
                },
                "required": ["role", "task"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "window_control",
            "description": "Inspect, list, focus/switch, minimize, maximize, restore, snap left/right, or close Windows desktop windows.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["info", "list", "focus", "switch", "minimize", "maximize", "restore", "snap_left", "snap_right", "close"]},
                    "target": {"type": "string", "description": "Optional window title or process name."},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "file_ops",
            "description": "Smart reversible file/folder operations (rename, copy, move, organize, clipboard transform) with UndoManager snapshots.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["rename", "copy", "move", "organize", "clipboard"]},
                    "src": {"type": "string", "description": "Source file or folder path."},
                    "dest": {"type": "string", "description": "Destination folder path or new name for rename."},
                    "transform": {"type": "string", "enum": ["read", "upper", "lower", "title", "strip"], "description": "Clipboard transform action."},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "google_workspace",
            "description": "Control Google Workspace (Drive, Sheets, Docs, Calendar, Gmail). Write/send/delete actions require explicit ApprovalGate confirmation.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": [
                            "status", "drive_list", "drive_search", "drive_create_folder", "drive_delete",
                            "sheets_read", "sheets_update", "sheets_append",
                            "docs_read", "docs_create", "docs_append",
                            "calendar_list", "calendar_create", "calendar_cancel",
                            "gmail_list", "gmail_read", "gmail_send", "gmail_trash",
                        ],
                    },
                    "id": {"type": "string", "description": "File, spreadsheet, document, event, or message ID."},
                    "query": {"type": "string", "description": "Search query for Drive or Gmail."},
                    "title": {"type": "string", "description": "Folder name, doc title, or event summary."},
                    "range": {"type": "string", "description": "Sheet A1 range like 'Sheet1!A1:D10'."},
                    "values": {"type": "array", "description": "2D array of rows for Sheets update/append."},
                    "text": {"type": "string", "description": "Text body for Docs append or Gmail send."},
                    "to": {"type": "string", "description": "Recipient email for gmail_send."},
                    "subject": {"type": "string", "description": "Email subject for gmail_send."},
                    "start_iso": {"type": "string", "description": "ISO start datetime for calendar_create."},
                    "end_iso": {"type": "string", "description": "ISO end datetime for calendar_create."},
                    "parent_id": {"type": "string", "description": "Optional parent folder ID for Drive."},
                    "page_size": {"type": "integer", "description": "Max items to return."},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "browser_control",
            "description": "Control Chrome browser tabs and live web-page DOM elements via Playwright/CDP. Mutating actions (click, fill, press, close_tab) require ApprovalGate confirmation.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": [
                            "status", "list_tabs", "switch_tab", "close_tab",
                            "open_url", "get_url", "get_title", "read_text",
                            "list_elements", "click", "fill", "press",
                            "go_back", "reload", "screenshot",
                        ],
                    },
                    "url": {"type": "string", "description": "http:// or https:// URL for open_url."},
                    "selector": {"type": "string", "description": "CSS selector for click, fill, or list_elements."},
                    "value": {"type": "string", "description": "Text value for fill."},
                    "key": {"type": "string", "description": "Keyboard key name for press (e.g. 'Enter')."},
                    "index": {"type": "integer", "description": "Tab index for switch_tab or close_tab."},
                    "max_chars": {"type": "integer", "description": "Max text characters for read_text."},
                },
                "required": ["action"],
            },
        },
    },
]


def _type_matches(val, expected):
    if expected == "string":
        return isinstance(val, str)
    if expected == "boolean":
        return isinstance(val, bool)
    if expected == "integer":
        return isinstance(val, int) and not isinstance(val, bool)
    if expected == "number":
        return isinstance(val, (int, float)) and not isinstance(val, bool)
    if expected == "object":
        return isinstance(val, dict)
    if expected == "array":
        return isinstance(val, list)
    return True


def validate_tool_args(name, args, tools):
    """Validate parsed tool arguments against JSON Schema and semantic rules.

    Returns (clean_args, None) if valid, or (None, structured_error_dict) if invalid.
    """
    if not isinstance(args, dict):
        return None, {
            "ok": False,
            "error": "validation_error",
            "tool": name,
            "field_errors": [{"field": "<root>", "message": f"Arguments must be a JSON object, got {type(args).__name__}."}],
        }

    schema = None
    for t in (tools or []):
        fn = (t or {}).get("function") or {}
        if fn.get("name") == name:
            schema = fn.get("parameters") or {}
            break

    if not schema:
        return dict(args), None

    errors = []
    props = schema.get("properties") or {}
    required = schema.get("required") or []

    for req in required:
        if req not in args or args[req] is None or (isinstance(args[req], str) and not args[req].strip()):
            errors.append({"field": req, "message": f"Missing required parameter '{req}'."})

    for k, val in args.items():
        if props and k not in props:
            errors.append({"field": k, "message": f"Unknown parameter '{k}'. Allowed: {sorted(props.keys())}."})
            continue
        p_spec = props.get(k) or {}
        exp_type = p_spec.get("type")
        if exp_type and val is not None and not _type_matches(val, exp_type):
            errors.append({"field": k, "message": f"Expected type '{exp_type}', got {type(val).__name__}."})
        allowed_enum = p_spec.get("enum")
        if allowed_enum and val not in allowed_enum:
            errors.append({"field": k, "message": f"Invalid value {val!r}. Must be one of {allowed_enum}."})

    # Conditional semantic validation for key multi-action tools
    act = args.get("action")
    if name == "manage_tasks" and act in ("add", "complete") and not (args.get("text") or "").strip():
        errors.append({"field": "text", "message": f"Parameter 'text' is required when action='{act}'."})
    if name == "manage_reminders" and act == "set" and not (args.get("when_text") or "").strip():
        errors.append({"field": "when_text", "message": "Parameter 'when_text' is required when action='set'."})
    if name == "screen_computer_use":
        if act == "click" and not (args.get("target") or "").strip():
            errors.append({"field": "target", "message": "Parameter 'target' is required when action='click'."})
        if act == "type" and not (args.get("text") or "").strip():
            errors.append({"field": "text", "message": "Parameter 'text' is required when action='type'."})
        if act == "press" and not (args.get("target") or "").strip():
            errors.append({"field": "target", "message": "Parameter 'target' is required when action='press'."})
    if name == "workspace_command" and not (args.get("cmd") or "").strip():
        errors.append({"field": "cmd", "message": "Parameter 'cmd' must not be empty."})
    if name == "manage_calendar":
        if act == "create":
            if not (args.get("title") or "").strip():
                errors.append({"field": "title", "message": "Parameter 'title' is required when action='create'."})
            if not (args.get("time_str") or "").strip():
                errors.append({"field": "time_str", "message": "Parameter 'time_str' is required when action='create'."})
        if act in ("reschedule", "cancel") and not (args.get("event_id") or "").strip():
            errors.append({"field": "event_id", "message": f"Parameter 'event_id' is required when action='{act}'."})
    if name == "background_jobs" and act in ("get", "cancel") and not (args.get("job_id") or "").strip():
        errors.append({"field": "job_id", "message": f"Parameter 'job_id' is required when action='{act}'."})

    if errors:
        return None, {
            "ok": False,
            "error": "validation_error",
            "tool": name,
            "field_errors": errors,
            "hint": "Fix the listed fields and retry the tool call.",
        }
    return dict(args), None


_HTTP_SESSION = requests.Session()
_HTTP_SESSION_LOCK = threading.Lock()
_ORIG_REQUESTS_POST = requests.post


def get_shared_http_session():
    """Return the shared pooled requests.Session for Groq/LLM calls."""
    with _HTTP_SESSION_LOCK:
        return _HTTP_SESSION


def _http_post(*args, **kwargs):
    """Use the pooled Session in production while honoring patched requests.post in tests."""
    if requests.post is not _ORIG_REQUESTS_POST:
        return requests.post(*args, **kwargs)
    return get_shared_http_session().post(*args, **kwargs)


def _post_with_retry(url, headers, json_payload, timeout=25, max_retries=1, retry_after_cap=4.0, stop_check=None):
    """POST via pooled session with bounded exponential backoff + jitter on 429, 5xx, and transient network errors."""
    last_exc = None
    last_resp = None
    retries = max(0, min(1, int(max_retries)))
    for attempt in range(retries + 1):
        if stop_check and stop_check():
            return None, "cancelled"
        try:
            resp = _http_post(url, headers=headers, json=json_payload, timeout=timeout)
            last_resp = resp
            if resp.status_code == 200:
                return resp, ""
            if resp.status_code not in (429, 500, 502, 503, 504) or attempt == retries:
                return resp, f"HTTP {resp.status_code}"
            ra = resp.headers.get("Retry-After")
            delay = None
            if ra:
                try:
                    delay = min(retry_after_cap, max(0.1, float(ra)))
                except ValueError:
                    delay = None
            if delay is None:
                delay = min(retry_after_cap, (0.4 * (2 ** attempt)) + random.uniform(0.05, 0.25))
        except requests.RequestException as exc:
            last_exc = exc
            if attempt == retries:
                return None, str(exc)
            delay = min(retry_after_cap, (0.4 * (2 ** attempt)) + random.uniform(0.05, 0.25))
        time.sleep(delay)
    return last_resp, str(last_exc or "request_failed")


_TOOL_GROUP_PATTERNS = {
    "pc": (
        re.compile(r"\b(open|close|launch|switch|focus|minimize|maximize|snap|window|app|volume|mute|brightness|screenshot|lock|desktop|play|pause|next|prev|track|click|type|press|scroll|screen)\b", re.I),
        {"app_control", "system_control", "window_control", "screen_computer_use"},
    ),
    "files": (
        re.compile(r"\b(file|folder|dir|rename|copy|move|organize|find|search my|pdf|notes?|doc|document|undo|rollback|clipboard|git|test|pytest|compile|command|install|package|pip|winget)\b", re.I),
        {"create_folder_or_file", "find_and_open_on_laptop", "search_local_files", "file_ops", "undo_last_action", "workspace_command", "install_package_or_app"},
    ),
    "web": (
        re.compile(r"\b(search|google|web|wiki|wikipedia|youtube|weather|time|news|research|latest|who is|what is|price)\b", re.I),
        {"media_and_search", "research_in_app", "system_control"},
    ),
    "personal": (
        re.compile(r"\b(task|todo|to-do|remind|alarm|timer|calendar|meeting|event|schedule|memory|remember|recall|pomodoro|flashcard|quiz|expense|habit|briefing|email|whatsapp|message|call|sms|phone|mcp|job|background|delegate|review)\b", re.I),
        {"manage_tasks", "manage_reminders", "manage_calendar", "memory_tool", "feature_action", "background_jobs", "delegate_subagent"},
    ),
    "google": (
        re.compile(r"\b(google|drive|gdrive|sheet|sheets|gsheet|docs?|gdoc|gmail|calendar|gcal)\b", re.I),
        {"google_workspace"},
    ),
    "browser": (
        re.compile(r"\b(browser|chrome|tab|tabs|webpage|web page|dom|selector|fill|form|click on page|read page|reload|go back)\b", re.I),
        {"browser_control"},
    ),
}


def select_relevant_tools(question, raw_tools, max_tools=8):
    """Dynamically attach only the relevant tool schemas for this turn (avoids prompt bloat)."""
    q = (question or "").strip()
    if not raw_tools:
        return []
    matched = set()
    for _group, (pat, names) in _TOOL_GROUP_PATTERNS.items():
        if pat.search(q):
            matched.update(names)
    include_mcp = bool(re.search(r"\b(mcp|email|mail|whatsapp|calendar|drive|sheet|slack|notion|github)\b", q, re.I))
    selected = []
    for t in raw_tools:
        fn_name = (t.get("function") or {}).get("name") or ""
        if fn_name in matched or (include_mcp and fn_name.startswith("mcp__")):
            selected.append(t)
    # Simple conversational queries with no tool keywords get zero tool schemas (fast & light)
    if not selected:
        return []
    return selected[:max_tools]


def _confirm_sync(ctx, label, category, action_fn=None):
    """Run synchronous approval via ApprovalGate if wired, returning structured status dict."""
    fn = ctx.get("ask_confirm_sync")
    if callable(fn):
        return fn(label, category, action_fn)
    # Fallback when called with minimal test context
    ev = threading.Event()
    res = {"status": "pending"}

    def _wrapped():
        try:
            res["result"] = action_fn() if callable(action_fn) else None
            res["status"] = "approved"
        finally:
            ev.set()

    if callable(ctx.get("ask_confirm")):
        ctx["ask_confirm"](label, _wrapped, ctx.get("speak", lambda _m: None))
        if ev.wait(timeout=30.0):
            return res
        return {"status": "timed_out", "result": None}
    return {"status": "denied", "result": None}


PRIVILEGED_TOOLS = frozenset({
    "create_folder_or_file",
    "workspace_command",
    "install_package_or_app",
    "app_control",
    "system_control",
    "screen_computer_use",
    "undo_last_action",
    "feature_action",
    "manage_calendar",
    "background_jobs",
    "find_and_open_on_laptop",
})


def _is_privileged_call(name: str, args: dict) -> bool:
    if name not in PRIVILEGED_TOOLS:
        return False
    act = (args.get("action") or "").strip().lower()
    if name == "system_control" and act in ("time", "weather"):
        return False
    if name == "screen_computer_use" and act == "inspect":
        return False
    if name in ("manage_calendar", "background_jobs", "undo_last_action") and act in ("list", "get"):
        return False
    return True


def _exec_tool(name, args, ctx):
    t0 = time.time()
    args = args or {}
    perm = ctx.get("permission_policy")
    audit = ctx.get("audit_logger")
    sess_mgr = ctx.get("session_manager")
    if (sess_mgr is not None or ctx.get("enforce_biometric_session")) and _is_privileged_call(name, args):
        token = ctx.get("session_token")
        if callable(ctx.get("get_session_token")):
            token = ctx["get_session_token"]()
        if sess_mgr is None or not sess_mgr.authorize(token, action=f"tool:{name}", touch=True):
            out = json.dumps({
                "ok": False,
                "error": "biometric_session_locked",
                "message": (
                    f"Privileged action '{name}' blocked: valid unexpired biometric session required. "
                    "Re-authenticate to unlock."
                ),
            })
            if audit:
                audit.log_event("tool_call", route="local", tool_name=name, tool_args=args, tool_outcome=out, latency_ms=(time.time() - t0) * 1000)
            return out
    if perm and not perm.is_tool_enabled(name):
        out = json.dumps({"ok": False, "error": "tool_disabled", "message": f"Tool '{name}' is disabled in permission policy."})
        if audit:
            audit.log_event("tool_call", route="local", tool_name=name, tool_args=args, tool_outcome=out, latency_ms=(time.time() - t0) * 1000)
        return out

    safety_policy = ctx.get("safety_policy")
    is_mcp = str(name or "").startswith("mcp__")
    safety_decision = None
    if safety_policy is not None:
        safety_decision = safety_policy.classify(name, args=args, is_mcp=is_mcp)
        if is_mcp and safety_decision.requires_approval:
            gate = _confirm_sync(
                ctx,
                f"external MCP action '{name}' ({safety_decision.reason})",
                "outbound_send",
                lambda: _exec_tool_inner(name, args, ctx, perm),
            )
            if gate["status"] != "approved":
                out = json.dumps({
                    "ok": False,
                    "error": "approval_denied",
                    "safety_tier": safety_decision.tier.value,
                    "message": f"MCP action '{name}' {gate['status']}.",
                })
                if audit:
                    audit.log_event("tool_call", route="local", tool_name=name, tool_args=args, tool_outcome=out, latency_ms=(time.time() - t0) * 1000)
                return out
            result = gate.get("result")
            if audit:
                audit.log_event(
                    "tool_call",
                    route="local",
                    tool_name=name,
                    tool_args=args,
                    tool_outcome=str(result)[:800],
                    details={"safety_tier": safety_decision.tier.value},
                    latency_ms=(time.time() - t0) * 1000,
                )
            return result

    result = _exec_tool_inner(name, args, ctx, perm)
    if audit:
        touched = []
        if isinstance(result, str):
            m_p = re.search(r"(?:at|Found|saved):\s*([A-Za-z]:\\[^\n;]+|/[^\n;]+)", result)
            if m_p:
                touched.append(m_p.group(1).strip())
        extra_details = {"safety_tier": safety_decision.tier.value} if safety_decision is not None else None
        audit.log_event(
            "tool_call",
            route="local",
            tool_name=name,
            tool_args=args,
            tool_outcome=str(result)[:800],
            paths_touched=touched,
            details=extra_details,
            latency_ms=(time.time() - t0) * 1000,
        )
    return result


def _exec_tool_inner(name, args, ctx, perm=None):
    mcp = ctx.get("mcp")
    if mcp and name.startswith("mcp__"):
        return str(mcp.call_tool(name, args))

    if name == "delegate_subagent":
        orch = ctx.get("orchestrator")
        if orch is None:
            return json.dumps({"ok": False, "error": "Sub-agent orchestrator not configured."})
        report = orch.delegate(
            role=str(args.get("role") or ""),
            task=str(args.get("task") or ""),
            context={"project_dir": ctx.get("project_dir") or "."},
        )
        return json.dumps(report.to_dict())

    if name == "manage_tasks":
        act = args.get("action")
        txt = (args.get("text") or "").strip()
        if act == "list":
            pending = [t["text"] for t in ctx["tasks"] if not t["done"]]
            return "Pending tasks: " + (", ".join(pending) if pending else "none")
        if act == "add" and txt:
            ctx["add_task"](txt)
            return "Task added: " + txt
        if act == "complete" and txt:
            got = ctx["finish_task"](txt)
            return ("Marked done: " + got) if got else "Task not found"
        if act == "clear":
            def _do_clear_tasks():
                undo_mgr = ctx.get("undo_mgr")
                tasks_path = ctx.get("tasks_file")
                if undo_mgr and tasks_path:
                    undo_mgr.record_state_snapshot([tasks_path], label="Clear all tasks")
                ctx["clear_tasks"]()
                return "All tasks cleared"

            gate = _confirm_sync(ctx, "clear all tasks", "irreversible_wipe", _do_clear_tasks)
            return json.dumps({"status": gate["status"], "message": gate.get("result") or f"Clear tasks {gate['status']}."})
        return "Specify a task action and text."

    if name == "manage_reminders":
        act = args.get("action")
        if act == "list":
            rems = ctx["reminders"]
            return ("Active reminders: " + "; ".join(r["text"] + " " + ctx["when_words"](r["when"]) for r in rems[:5])) if rems else "No active reminders"
        if act == "clear":
            def _do_clear_rems():
                undo_mgr = ctx.get("undo_mgr")
                rem_path = ctx.get("reminders_file")
                if undo_mgr and rem_path:
                    undo_mgr.record_state_snapshot([rem_path], label="Clear all alarms and reminders")
                ctx["clear_reminders"]()
                return "All reminders and alarms cleared"

            gate = _confirm_sync(ctx, "clear all alarms and reminders", "irreversible_wipe", _do_clear_rems)
            return json.dumps({"status": gate["status"], "message": gate.get("result") or f"Clear reminders {gate['status']}."})
        if act == "set":
            when_str = (args.get("when_text") or "").strip()
            ts, _ = ctx["parse_when"]("remind me " + when_str)
            if not ts:
                return "Could not parse time: " + when_str
            what = (args.get("text") or "Reminder").strip()
            ctx["add_reminder"](ts, what)
            return "Reminder set for " + what + " " + ctx["when_words"](ts)

    if name == "app_control":
        act = args.get("action")
        target = (args.get("target") or "").strip()
        if act == "open_url":
            if perm:
                uchk = perm.check_url(target)
                if not uchk["allowed"]:
                    return json.dumps({"ok": False, "error": "url_blocked", "message": uchk["reason"]})
            elif not target.startswith(("http://", "https://")):
                return json.dumps({"ok": False, "error": "invalid_url", "message": "Only http:// or https:// URLs are allowed."})
            ctx["open_url"](target)
            return "Opened " + target
        if act == "open_app":
            folder = ctx["open_folder"](target.lower())
            if folder:
                return "Opened folder: " + folder
            got = ctx["launch_app"](target.lower())
            return ("Opened " + got) if got else ("Could not open " + target)
        if act == "close_app":
            gate = _confirm_sync(ctx, "close " + target, "app_control", lambda t=target.lower(): ctx["close_app"](t))
            return json.dumps({
                "status": gate["status"],
                "message": (f"Closed {gate.get('result') or target}" if gate["status"] == "approved" else f"Close {target} {gate['status']}."),
            })

    if name == "system_control":
        act = args.get("action")
        if act == "volume_up":
            for _ in range(5):
                ctx["press_key"]("volumeup")
            return "Volume increased"
        if act == "volume_down":
            for _ in range(5):
                ctx["press_key"]("volumedown")
            return "Volume decreased"
        if act == "mute":
            ctx["press_key"]("volumemute")
            return "Toggled mute"
        if act == "brightness_up":
            return "Brightness increased" if ctx["set_brightness"](20) else "Brightness control unavailable"
        if act == "brightness_down":
            return "Brightness decreased" if ctx["set_brightness"](-20) else "Brightness control unavailable"
        if act == "screenshot":
            p = ctx["take_screenshot"]()
            return ("Screenshot saved: " + p) if p else "Could not take screenshot"
        if act == "play_pause":
            ctx["press_key"]("playpause")
            return "Toggled play/pause"
        if act in ("next_track", "prev_track"):
            from core.device_control import media_control
            ok, msg = media_control(act)
            return msg if ok else f"Media control failed: {msg}"
        if act in ("virtual_desktop_next", "virtual_desktop_prev", "virtual_desktop_new"):
            from core.device_control import virtual_desktop
            vd_act = act.replace("virtual_desktop_", "")
            ok, msg = virtual_desktop(vd_act)
            return msg if ok else f"Virtual desktop failed: {msg}"
        if act == "lock_screen":
            from core.device_control import lock_screen
            gate = _confirm_sync(ctx, "lock the screen", "system_power", lambda: lock_screen()[1])
            return json.dumps({"status": gate["status"], "message": gate.get("result") or f"Lock screen {gate['status']}."})
        if act == "weather":
            priv = ctx.get("privacy_ctrl")
            if priv and not priv.can_use_cloud("weather"):
                return "Weather lookup blocked while Local-Only Private Mode is enabled."
            w = ctx["get_weather"]()
            return f"{w['temp']}°C and {w['desc']} in {w['city']}" if w else "Weather unavailable"
        if act == "time":
            return "Current time is " + ctx["now_time"]()

    if name == "media_and_search":
        act = args.get("action")
        q = (args.get("query") or "").strip()
        priv = ctx.get("privacy_ctrl")
        if priv and not priv.can_use_cloud(act or "web_search"):
            return f"Action '{act}' blocked while Local-Only Private Mode is enabled."
        if act == "play_youtube" and q:
            ctx["play_on_youtube"](q)
            return "Playing on YouTube: " + q
        if act == "wiki" and q:
            return ctx["wiki_summary"](q) or "No Wikipedia summary found"
        if act == "search_web" and q:
            ans = ctx["web_research"](q)
            return ans or "No direct web answer found"

    if name == "search_local_files":
        q = (args.get("query") or "").strip()
        rag = ctx.get("rag")
        if not rag or not q:
            return "Local file index unavailable."
        rag.sync()
        hits = rag.search(q, k=4)
        if not hits:
            return "No matching passages found in your indexed documents."
        return "\n".join(f"[{h['name']}] {h['snippet']}" for h in hits)

    if name == "memory_tool":
        act = args.get("action")
        txt = (args.get("text") or "").strip()
        mem = ctx.get("sem_mem")
        if not mem:
            return "Memory unavailable."
        if act == "remember" and txt:
            mem.add(txt, kind="fact")
            return "Remembered: " + txt
        if act == "recall":
            return mem.format_for_prompt(txt, k=6)

    if name == "screen_computer_use":
        act = args.get("action")
        target = (args.get("target") or "").strip()
        text = (args.get("text") or "").strip()
        if act == "inspect":
            return ctx["describe_screen"](target or "Describe what is on screen, including any error messages.")
        if act == "click" and target:
            if re.search(r"delete|remove|format|uninstall|pay|buy|purchase|transfer|send|shutdown", target.lower()):
                gate = _confirm_sync(ctx, "click " + target, "irreversible_wipe", lambda t=target: ctx["click_on"](t))
                return json.dumps({"status": gate["status"], "message": gate.get("result") or f"Click {target} {gate['status']}."})
            return ctx["click_on"](target)
        if act == "type" and text:
            ctx["type_text"](text)
            return "Typed text"
        if act == "press" and target:
            keys = [k.strip().lower() for k in re.split(r"[+,\s]+", target) if k.strip()]
            if keys:
                ctx["hotkey"](*keys)
                return "Pressed " + "+".join(keys)
        if act == "scroll":
            amt = int(text) if re.match(r"^-?\d+$", text) else -500
            ctx["scroll"](amt)
            return "Scrolled"

    if name == "feature_action":
        cmd = (args.get("command") or "").strip().lower()
        if cmd:
            ok = ctx["run_feature_cmd"](cmd)
            return "Executed: " + cmd if ok else "No matching built-in feature for: " + cmd

    if name == "create_folder_or_file":
        kind = args.get("kind", "folder")
        item_name = args.get("name", "")
        loc = args.get("location", "")
        active_title = ctx.get("active_window", "")
        proj = ctx.get("project_dir", ".")
        if kind == "file":
            tok = ctx["get_session_token"]() if callable(ctx.get("get_session_token")) else ctx.get("session_token")
            ok, res = create_file_smart(
                item_name,
                args.get("content", ""),
                loc,
                active_title,
                proj,
                permission_policy=perm,
                undo_mgr=ctx.get("undo_mgr"),
                confirm_fn=ctx.get("ask_confirm_sync"),
                session_manager=ctx.get("session_manager"),
                session_token=tok,
            )
        else:
            tok = ctx["get_session_token"]() if callable(ctx.get("get_session_token")) else ctx.get("session_token")
            ok, res = create_folder_smart(
                item_name,
                loc,
                active_title,
                proj,
                permission_policy=perm,
                confirm_fn=ctx.get("ask_confirm_sync"),
                session_manager=ctx.get("session_manager"),
                session_token=tok,
            )
        return (f"Created {kind} at: {res}") if ok else res

    if name == "find_and_open_on_laptop":
        q = (args.get("query") or "").strip()
        open_first = args.get("open_first", True)
        hits = find_on_laptop(
            q,
            project_dir=ctx.get("project_dir", "."),
            exclude_fn=ctx.get("exclude_fn"),
            permission_policy=perm,
        )
        if not hits:
            return f"Could not find anything matching '{q}' inside permitted directories."
        if open_first:
            try:
                os.startfile(hits[0]["path"])
            except OSError:
                pass
        return "Found: " + "; ".join(h["path"] for h in hits[:3])

    if name == "install_package_or_app":
        kind = args.get("kind", "python")
        pkg = (args.get("name") or "").strip()
        if not pkg:
            return "Tell me the package or app name to install."

        def _do_install():
            tok = ctx["get_session_token"]() if callable(ctx.get("get_session_token")) else ctx.get("session_token")
            fn = install_python_package if kind == "python" else install_windows_app
            ok, msg = fn(pkg, session_manager=ctx.get("session_manager"), session_token=tok)
            ctx["log"](msg)
            return msg

        gate = _confirm_sync(ctx, f"install {pkg}", "system_power", _do_install)
        return json.dumps({
            "status": gate["status"],
            "message": gate.get("result") or f"Install {pkg} {gate['status']}.",
        })

    if name == "research_in_app":
        app = (args.get("app_name") or "").strip().lower()
        q = (args.get("query") or "").strip()
        if not q:
            return "Specify what to search for."
        priv = ctx.get("privacy_ctrl")
        if "youtube" in app:
            url = "https://www.youtube.com/results?search_query=" + urllib.parse.quote(q)
            if perm and not perm.check_url(url)["allowed"]:
                return "YouTube URL blocked by permission policy."
            if priv and not priv.can_use_cloud("youtube_search"):
                return "External YouTube search blocked in Local-Only Private Mode."
            ctx["open_url"](url)
            return "Opened YouTube search for: " + q
        if "chrome" in app or "google" in app or "browser" in app:
            url = "https://www.google.com/search?q=" + urllib.parse.quote(q)
            if perm and not perm.check_url(url)["allowed"]:
                return "Google URL blocked by permission policy."
            if priv and not priv.can_use_cloud("web_research"):
                return "External web search blocked in Local-Only Private Mode."
            ctx["open_url"](url)
            ans = ctx["web_research"](q)
            return ans or ("Opened Google for: " + q)
        if "file" in app or "note" in app or "doc" in app:
            rag = ctx.get("rag")
            if rag:
                rag.sync()
                hits = rag.search(q, k=4)
                if hits:
                    return "\n".join(f"[{h['name']}] {h['snippet']}" for h in hits)
            hits = find_on_laptop(q, project_dir=ctx.get("project_dir", "."), exclude_fn=ctx.get("exclude_fn"), permission_policy=perm)
            return ("Found files: " + "; ".join(h["path"] for h in hits[:3])) if hits else "No matching files found."
        ctx["launch_app"](app)
        if priv and not priv.can_use_cloud("web_research"):
            return f"Opened {app}. External web lookup skipped in Local-Only Private Mode."
        ans = ctx["web_research"](q)
        return ans or f"Opened {app} for {q}."

    if name == "undo_last_action":
        undo_mgr = ctx.get("undo_mgr")
        if not undo_mgr:
            return "Undo engine is unavailable."
        act = args.get("action")
        if act == "list":
            items = undo_mgr.list_entries(limit=8)
            return json.dumps(items, ensure_ascii=False)
        if act == "undo":
            res = undo_mgr.undo_last(entry_id=args.get("entry_id") or None)
            if res.get("ok") and callable(ctx.get("reload_state_fn")):
                ctx["reload_state_fn"](res.get("restored_paths") or [])
            return json.dumps(res, ensure_ascii=False)

    if name == "window_control":
        from core.win_uia import control_window
        act = (args.get("action") or "info").strip().lower()
        target = (args.get("target") or "").strip()
        if act == "close":
            gate = _confirm_sync(ctx, f"close window {target or 'active window'}", "app_control", lambda: control_window("close", target))
            return json.dumps({"status": gate["status"], "result": gate.get("result")}, ensure_ascii=False)
        return json.dumps(control_window(act, target), ensure_ascii=False)

    if name == "file_ops":
        from core.device_control import copy_path, move_path, organize_folder, rename_path, transform_clipboard
        act = (args.get("action") or "").strip().lower()
        src = (args.get("src") or "").strip()
        dest = (args.get("dest") or "").strip()
        undo_mgr = ctx.get("undo_mgr")
        if act == "clipboard":
            ok, res = transform_clipboard(args.get("transform") or "read")
            return json.dumps({"ok": ok, "result": res}, ensure_ascii=False)
        if not src:
            return json.dumps({"ok": False, "error": "Parameter 'src' is required."})
        if perm:
            chk = perm.check_path(src, access="write")
            if not chk["allowed"]:
                return json.dumps({"ok": False, "error": chk["reason"]})
            src = chk["resolved"]
        if act == "rename":
            if not dest:
                return json.dumps({"ok": False, "error": "Parameter 'dest' (new name) is required."})
            ok, res = rename_path(src, dest, undo_mgr=undo_mgr)
            return json.dumps({"ok": ok, "result": res}, ensure_ascii=False)
        if act == "copy":
            if not dest:
                return json.dumps({"ok": False, "error": "Parameter 'dest' folder is required."})
            ok, res = copy_path(src, dest, undo_mgr=undo_mgr)
            return json.dumps({"ok": ok, "result": res}, ensure_ascii=False)
        if act == "move":
            if not dest:
                return json.dumps({"ok": False, "error": "Parameter 'dest' folder is required."})
            ok, res = move_path(src, dest, undo_mgr=undo_mgr)
            return json.dumps({"ok": ok, "result": res}, ensure_ascii=False)
        if act == "organize":
            moved, msg = organize_folder(src, undo_mgr=undo_mgr)
            return json.dumps({"ok": True, "moved": moved, "message": msg}, ensure_ascii=False)
        return json.dumps({"ok": False, "error": f"Unsupported file_ops action '{act}'."})

    if name == "google_workspace":
        from core.google_control import GoogleWorkspaceController, WRITE_ACTIONS
        gctrl = ctx.get("google_ctrl") or GoogleWorkspaceController(base_dir=ctx.get("project_dir") or ".")
        act = (args.get("action") or "status").strip().lower()
        if act in WRITE_ACTIONS:
            gate = _confirm_sync(
                ctx,
                f"Google Workspace write action '{act}'",
                "outbound_send",
                lambda: gctrl.execute(act, args),
            )
            return json.dumps({"status": gate["status"], "result": gate.get("result")}, ensure_ascii=False)
        return json.dumps(gctrl.execute(act, args), ensure_ascii=False)

    if name == "browser_control":
        from core.browser_control import BrowserController, MUTATING_BROWSER_ACTIONS
        bctrl = ctx.get("browser_ctrl") or BrowserController()
        act = (args.get("action") or "status").strip().lower()
        if act in MUTATING_BROWSER_ACTIONS:
            gate = _confirm_sync(
                ctx,
                f"browser action '{act}' on {args.get('selector') or args.get('key') or 'active tab'}",
                "outbound_send",
                lambda: bctrl.execute(act, args, permission_policy=perm),
            )
            return json.dumps({"status": gate["status"], "result": gate.get("result")}, ensure_ascii=False)
        return json.dumps(bctrl.execute(act, args, permission_policy=perm), ensure_ascii=False)

    if name == "workspace_command":
        return _run_workspace_command(args, ctx)

    if name == "manage_calendar":
        cal = ctx.get("calendar_mgr")
        if not cal:
            return json.dumps({"ok": False, "error": "Calendar manager unavailable."})
        act = args.get("action")
        if act == "list":
            off = int(args.get("day_offset") or 0)
            evs = cal.list_events(day_offset=off)
            return json.dumps({"ok": True, "day_offset": off, "events": evs}, ensure_ascii=False)
        if act == "create":
            import datetime as _dt
            day_iso = (args.get("day_iso") or "").strip() or _dt.date.today().isoformat()
            title = args.get("title", "").strip()
            tstr = args.get("time_str", "").strip()
            dur = int(args.get("duration_min") or 30)
            att = args.get("attendees") or []
            cat = "outbound_send" if att else "workspace_write"
            gate = _confirm_sync(
                ctx,
                f"create calendar event '{title}' on {day_iso} at {tstr}",
                cat,
                lambda: cal.create_event(title, day_iso, tstr, duration_min=dur, attendees=att),
            )
            return json.dumps({"status": gate["status"], "result": gate.get("result")}, ensure_ascii=False)
        if act == "reschedule":
            import datetime as _dt
            ev_id = args.get("event_id", "").strip()
            day_iso = (args.get("day_iso") or "").strip() or _dt.date.today().isoformat()
            tstr = (args.get("time_str") or "").strip()
            if not tstr:
                return json.dumps({"ok": False, "error": "time_str is required to reschedule."})
            gate = _confirm_sync(
                ctx,
                f"reschedule event '{ev_id}' to {day_iso} {tstr}",
                "outbound_send",
                lambda: cal.reschedule_event(ev_id, day_iso, tstr),
            )
            return json.dumps({"status": gate["status"], "result": gate.get("result")}, ensure_ascii=False)
        if act == "cancel":
            ev_id = args.get("event_id", "").strip()
            gate = _confirm_sync(
                ctx,
                f"cancel calendar event '{ev_id}'",
                "destructive_delete",
                lambda: cal.cancel_event(ev_id),
            )
            return json.dumps({"status": gate["status"], "result": gate.get("result")}, ensure_ascii=False)

    if name == "background_jobs":
        jr = ctx.get("job_runner")
        if not jr:
            return json.dumps({"ok": False, "error": "BackgroundJobRunner unavailable."})
        act = args.get("action")
        if act == "list":
            return json.dumps({"ok": True, "jobs": jr.list_jobs(limit=12)}, ensure_ascii=False)
        if act == "get":
            job = jr.get_job(args.get("job_id", ""))
            return json.dumps({"ok": bool(job), "job": job}, ensure_ascii=False)
        if act == "cancel":
            ok, msg = jr.cancel(args.get("job_id", ""))
            return json.dumps({"ok": bool(ok), "message": msg, "job_id": args.get("job_id", "")})
        if act == "submit_rag_sync":
            rag = ctx.get("rag")
            if not rag:
                return json.dumps({"ok": False, "error": "RAG engine unavailable."})
            def _do_sync(cancel_ev, log_fn, set_progress):
                set_progress(25)
                st = rag.sync()
                set_progress(100)
                log_fn(f"Indexed {st.get('files', 0)} files")
                return st
            jid = jr.submit("RAG Document Sync", _do_sync)
            return json.dumps({"ok": True, "job_id": jid, "label": "RAG Document Sync"})
        if act == "submit_system_scan":
            fn = ctx.get("run_system_scan_fn")
            if not callable(fn):
                return json.dumps({"ok": False, "error": "System scan handler unavailable."})
            jid = jr.submit("System Diagnostics Scan", lambda ce, lf, sp: fn(ce, lf, sp))
            return json.dumps({"ok": True, "job_id": jid, "label": "System Diagnostics Scan"})

    return "Tool action could not be completed."


_FORBIDDEN_SHELL_TOKENS = ("&&", "||", ";", "|", ">", "<", "`", "$(", "\n", "\r")
_READONLY_GIT_SUB = {"status", "diff", "log", "branch", "show", "rev-parse"}
_MUTATING_GIT_SUB = {"add", "commit", "checkout", "switch", "merge", "rebase", "reset"}


def _validate_ws_command(cmd_str: str):
    """Validate and parse an allowlisted developer command without shell expansion."""
    raw = (cmd_str or "").strip()
    if not raw or any(tok in raw for tok in _FORBIDDEN_SHELL_TOKENS):
        return None, "readonly", False, "Command rejected: empty or contains shell chaining/redirection operators."
    try:
        argv = shlex.split(raw, posix=False)
    except ValueError as exc:
        return None, "readonly", False, f"Malformed command quoting: {exc}"
    if not argv:
        return None, "readonly", False, "Empty command."
    # Strip symmetric quotes on Windows tokens if shlex kept them
    clean_argv = []
    for a in argv:
        if len(a) >= 2 and ((a[0] == a[-1] == '"') or (a[0] == a[-1] == "'")):
            clean_argv.append(a[1:-1])
        else:
            clean_argv.append(a)
    argv = clean_argv
    head = argv[0].lower()
    sub = argv[1].lower() if len(argv) > 1 else ""

    if head == "git":
        if sub in _READONLY_GIT_SUB:
            return argv, "readonly", False, ""
        if sub == "push":
            return argv, "code_push", True, ""
        if sub in _MUTATING_GIT_SUB:
            return argv, "workspace_write", True, ""
        return None, "readonly", False, f"Git subcommand '{sub}' is not on the allowlist."

    if head in ("python", "py"):
        # Allow unit tests and syntax compilation only (never arbitrary python -c)
        if len(argv) >= 3 and argv[1] == "-m" and argv[2] in ("unittest", "pytest", "py_compile"):
            return [os.sys.executable] + argv[1:] if hasattr(os, "sys") else argv, "workspace_write", False, ""
        if len(argv) >= 2 and os.path.basename(argv[1]).lower().startswith("run_all_tests"):
            return argv, "workspace_write", False, ""
        return None, "readonly", False, "Only 'python -m unittest|pytest|py_compile' or run_all_tests.py are allowlisted."

    if head == "pytest":
        return argv, "workspace_write", False, ""

    if head == "npm":
        if sub in ("test", "ci") or (sub == "run" and len(argv) >= 3 and argv[2].lower() in ("test", "build", "lint", "typecheck")):
            return argv, "workspace_write", False, ""
        return None, "readonly", False, "Only 'npm test' or 'npm run test|build|lint|typecheck' are allowlisted."

    if head == "pip":
        if sub in ("list", "check", "show"):
            return argv, "readonly", False, ""
        return None, "readonly", False, "Use install_package_or_app for pip installs; only list/check/show are allowed here."

    if head in ("rg",):
        return argv, "readonly", False, ""

    return None, "readonly", False, f"Command '{argv[0]}' is not on the workspace allowlist."


def _run_workspace_command(args: dict, ctx: dict) -> str:
    raw_cmd = (args.get("cmd") or "").strip()
    argv, category, needs_confirm, err = _validate_ws_command(raw_cmd)
    if err:
        return json.dumps({"ok": False, "error": err})

    if argv and argv[0].lower() in ("python", "py"):
        import sys as _sys
        argv[0] = _sys.executable

    proj_dir = os.path.abspath(ctx.get("project_dir") or ".")
    rel_cwd = (args.get("cwd") or "").strip()
    target_cwd = os.path.abspath(os.path.join(proj_dir, rel_cwd)) if rel_cwd else proj_dir

    perm = ctx.get("permission_policy")
    perm_requires_confirm = False
    if perm:
        chk = perm.check_path(target_cwd, access=("read" if category == "readonly" else "write"))
        if not chk.get("allowed"):
            return json.dumps({"ok": False, "error": chk.get("reason", "Workspace path blocked by PermissionPolicy.")})
        perm_requires_confirm = bool(chk.get("requires_confirm"))

    timeout = max(5, min(180, int(args.get("timeout") or 45)))
    bg = bool(args.get("background", False))
    jr = ctx.get("job_runner")

    def _exec(cancel_ev=None, log_fn=None, set_progress=None):
        t0 = time.time()
        try:
            if callable(set_progress):
                set_progress(20)
            proc = subprocess.run(
                argv,
                cwd=target_cwd,
                shell=False,
                capture_output=True,
                text=True,
                timeout=timeout,
                encoding="utf-8",
                errors="replace",
            )
            out, _ = redact_secrets((proc.stdout or "")[-4000:])
            err_s, _ = redact_secrets((proc.stderr or "")[-2000:])
            if callable(log_fn):
                if out:
                    log_fn(out)
                if err_s:
                    log_fn(err_s)
            if callable(set_progress):
                set_progress(100)
            return {
                "ok": proc.returncode == 0,
                "returncode": proc.returncode,
                "elapsed_s": round(time.time() - t0, 2),
                "stdout": out,
                "stderr": err_s,
            }
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": f"Command timed out after {timeout}s."}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def _dispatch():
        if bg and jr is not None:
            jid = jr.submit(f"Cmd: {raw_cmd[:36]}", _exec)
            return {"ok": True, "background": True, "job_id": jid, "status": "queued"}
        return _exec()

    if needs_confirm or (perm_requires_confirm and category != "readonly"):
        gate = _confirm_sync(ctx, f"run '{raw_cmd[:70]}'", category, _dispatch)
        return json.dumps({"status": gate["status"], "result": gate.get("result")}, ensure_ascii=False)

    return json.dumps(_dispatch(), ensure_ascii=False)


def stream_chat_sentences(messages, model, api_key, on_sentence, offline_llm=None, stop_check=None, temperature=0.85, privacy_ctrl=None, model_router=None, tier="reasoning"):
    """Stream tokens from Groq (or Ollama offline fallback) and emit complete sentences immediately."""
    buf = []
    full = []

    def _push_token(tok):
        full.append(tok)
        buf.append(tok)
        joined = "".join(buf)
        m = re.search(r"^(.*?[.!?])\s+(.*)$", joined, flags=re.DOTALL)
        if m and len(m.group(1).strip()) >= 12:
            on_sentence(m.group(1).strip())
            buf.clear()
            if m.group(2):
                buf.append(m.group(2))

    used_cloud = False
    cloud_allowed = bool(api_key) and (privacy_ctrl is None or privacy_ctrl.can_use_cloud("llm_stream"))
    if cloud_allowed:
        safe_msgs, redactions = redact_messages(messages)
        if privacy_ctrl:
            payload_bytes = len(json.dumps(safe_msgs, ensure_ascii=False).encode("utf-8"))
            privacy_ctrl.record_egress("Groq Cloud", "cloud", "llm_stream", payload_bytes, redactions, False)
        t0 = time.time()
        try:
            req_timeout = 12 if tier == "fast" else 25
            with _http_post(
                "https://api.groq.com/openai/v1/chat/completions",
                headers={"Authorization": "Bearer " + str(api_key)},
                json={"model": model, "temperature": temperature, "stream": True, "messages": safe_msgs},
                stream=True,
                timeout=req_timeout,
            ) as resp:
                if resp.status_code == 200:
                    used_cloud = True
                    for raw in resp.iter_lines(decode_unicode=True):
                        if stop_check and stop_check():
                            break
                        if not raw or not raw.startswith("data:"):
                            continue
                        payload = raw[5:].strip()
                        if payload == "[DONE]":
                            break
                        try:
                            delta = fix_mojibake((json.loads(payload)["choices"][0].get("delta") or {}).get("content", ""))
                        except Exception:
                            delta = ""
                        if delta:
                            _push_token(delta)
                    if model_router:
                        model_router.record_call(tier, "cloud", model, (time.time() - t0) * 1000, purpose="stream_chat")
                elif model_router:
                    model_router.record_call(tier, "cloud", model, (time.time() - t0) * 1000, purpose="stream_chat", error=f"HTTP {resp.status_code}")
        except Exception as e:
            if model_router:
                model_router.record_call(tier, "cloud", model, (time.time() - t0) * 1000, purpose="stream_chat", error=str(e))
            if privacy_ctrl:
                privacy_ctrl.record_egress("Groq Cloud", "cloud", f"llm_stream_error:{e}", 0, 0, False)

    if not used_cloud and offline_llm:
        t_loc = time.time()
        local_model = offline_llm.available_model() or "ollama"
        if privacy_ctrl:
            privacy_ctrl.record_egress("Ollama Local", "local", "llm_stream", 0, 0, False)
        res = offline_llm.stream_chat(messages, _push_token, stop_check=stop_check)
        if model_router:
            model_router.record_call("local", "local", local_model, (time.time() - t_loc) * 1000, purpose="stream_chat", error="" if res else "ollama_unavailable")
        if not res and not full:
            return None

    rem = "".join(buf).strip()
    if rem and not (stop_check and stop_check()):
        on_sentence(rem)
    return "".join(full).strip() or None


def _run_tool_calls_batch(tcalls, tools, msgs, ctx, planner=None):
    for tc in tcalls:
        if not isinstance(tc, dict):
            ctx["log"]("Tool schema error: malformed non-dict tool_call entry")
            continue
        tc_id = tc.get("id") or "missing_id"
        fn_obj = tc.get("function")
        if not isinstance(fn_obj, dict) or not fn_obj.get("name"):
            err_obj = {
                "ok": False,
                "error": "malformed_tool_call",
                "message": "Tool call entry missing function object or name.",
            }
            ctx["log"]("Tool schema error: missing function name")
            msgs.append({"role": "tool", "tool_call_id": tc_id, "content": json.dumps(err_obj)})
            continue
        fn = fn_obj["name"]
        raw_arg_str = fn_obj.get("arguments") or "{}"
        try:
            parsed = json.loads(raw_arg_str) if isinstance(raw_arg_str, str) else raw_arg_str
        except Exception as exc:
            err_obj = {
                "ok": False,
                "error": "invalid_json_arguments",
                "tool": fn,
                "message": f"Failed to parse arguments JSON: {exc}",
            }
            ctx["log"](f"Tool schema error ({fn}): invalid JSON")
            msgs.append({"role": "tool", "tool_call_id": tc_id, "content": json.dumps(err_obj)})
            continue

        clean_args, val_err = validate_tool_args(fn, parsed, tools)
        if val_err:
            ctx["log"](f"Tool validation error ({fn})")
            msgs.append({"role": "tool", "tool_call_id": tc_id, "content": json.dumps(val_err)})
            continue

        step_id = None
        if planner:
            step_id = planner.start_step(f"{fn}", tool_name=fn)
        ctx["log"](f"Tool: {fn}")
        try:
            result = _exec_tool(fn, clean_args, ctx)
            if planner and step_id:
                failed = isinstance(result, str) and ('"ok": false' in result.lower() or '"status": "denied"' in result.lower())
                planner.finish_step(step_id, ok=not failed, note=str(result)[:80])
        except Exception as exc:
            result = json.dumps({"ok": False, "error": "tool_execution_error", "tool": fn, "message": str(exc)})
            if planner and step_id:
                planner.finish_step(step_id, ok=False, note=str(exc)[:80])
        msgs.append({"role": "tool", "tool_call_id": tc_id, "content": str(result)[:1500]})


def format_groq_http_error(status_code: int, model: str) -> str:
    """Return a clear, user-friendly HUD message for known Groq HTTP errors."""
    if status_code == 404:
        return (
            f"The AI model '{model}' was not found or has been retired. "
            "Please update JARVIS_FAST_MODEL in your settings or .env file."
        )
    if status_code == 413:
        return (
            "That request was too large for the AI model's token limit. "
            "Try a shorter message or clear some chat history."
        )
    return ""


def _trim_history(history, max_turns: int = 4, max_chars: int = 1000) -> list:
    """Keep only the last few chat turns and cap oversized message text."""
    trimmed = []
    for item in list(history or [])[-max_turns:]:
        if not isinstance(item, dict):
            continue
        msg = dict(item)
        content = msg.get("content")
        if isinstance(content, str) and len(content) > max_chars:
            msg["content"] = content[:max_chars] + "..."
        trimmed.append(msg)
    return trimmed


def run_tool_agent(question, system_prompt, history, model, api_key, ctx, offline_llm=None, on_sentence=None, stop_check=None, max_retries=1, max_tool_steps=3):
    """Run bounded multi-step validated tool calling via Groq (with dynamic tool pruning & strict budgets) or OfflineLLM locally."""
    from core.model_router import get_tier_budget

    mcp = ctx.get("mcp")
    perm = ctx.get("permission_policy")
    priv = ctx.get("privacy_ctrl")
    router = ctx.get("model_router")
    planner = ctx.get("planner")
    tracker = ctx.get("latency_tracker")
    raw_tools = list(BUILTIN_TOOLS) + (mcp.openai_tools() if mcp else [])
    enabled_tools = [t for t in raw_tools if not perm or perm.is_tool_enabled(t["function"]["name"])]
    tools = select_relevant_tools(question, enabled_tools, max_tools=5)
    msgs = (
        [{"role": "system", "content": system_prompt}]
        + _trim_history(history, max_turns=4, max_chars=1000)
        + [{"role": "user", "content": question}]
    )

    chosen_tier = "reasoning" if tools else "fast"
    chosen_model = model
    if router:
        if tracker:
            tracker.start_stage("route")
        try:
            route_info = router.select_route(task_kind="tool_agent" if tools else "chat", text=question, has_tools=bool(tools), has_api_key=bool(api_key))
        finally:
            if tracker:
                tracker.stop_stage("route")
        chosen_tier = route_info.get("tier", chosen_tier)
        if route_info.get("route") == "cloud" and route_info.get("cloud_model"):
            chosen_model = route_info["cloud_model"]
        if tracker:
            tracker.set_meta(route=route_info.get("route", "cloud"))
    elif tracker:
        tracker.set_meta(route="cloud" if api_key else "local")

    budget = get_tier_budget(chosen_tier)
    eff_timeout = float(budget["timeout_s"])
    eff_retries = min(int(max_retries), int(budget["max_retries"]))
    eff_steps = max(1, min(int(max_tool_steps), int(budget["max_tool_steps"])))

    cloud_allowed = bool(api_key) and (priv is None or priv.can_use_cloud("tool_agent")) and (chosen_tier != "local")
    friendly_error = ""

    if cloud_allowed:
        try:
            used_tools = False
            for _ in range(eff_steps):
                if stop_check and stop_check():
                    return ""
                safe_msgs, redactions = redact_messages(msgs)
                if priv:
                    payload_bytes = len(json.dumps(safe_msgs, ensure_ascii=False).encode("utf-8"))
                    priv.record_egress("Groq Cloud", "cloud", "tool_agent", payload_bytes, redactions, False)
                t0 = time.time()
                payload = {
                    "model": chosen_model,
                    "temperature": 0.7,
                    "messages": safe_msgs,
                }
                if tools:
                    payload["tools"] = tools
                    payload["tool_choice"] = "auto"
                if tracker:
                    tracker.start_stage("llm")
                try:
                    resp, err_str = _post_with_retry(
                        "https://api.groq.com/openai/v1/chat/completions",
                        headers={"Authorization": "Bearer " + str(api_key)},
                        json_payload=payload,
                        timeout=eff_timeout,
                        max_retries=eff_retries,
                        stop_check=stop_check,
                    )
                finally:
                    if tracker:
                        tracker.stop_stage("llm")
                lat_ms = (time.time() - t0) * 1000
                if not resp or resp.status_code != 200:
                    if resp is not None:
                        friendly_error = format_groq_http_error(resp.status_code, chosen_model)
                        if friendly_error:
                            ctx["log"](f"Groq HTTP {resp.status_code}: {friendly_error}")
                    if router:
                        router.record_call(chosen_tier, "cloud", chosen_model, lat_ms, purpose="tool_agent", error=err_str or "http_error")
                    break
                if hasattr(resp, "content") and isinstance(getattr(resp, "content", None), (bytes, bytearray)):
                    payload_json = json.loads(decode_http_utf8(resp))
                else:
                    payload_json = resp.json()
                if router:
                    router.record_call(chosen_tier, "cloud", chosen_model, lat_ms, usage=payload_json.get("usage"), purpose="tool_agent")
                choices = payload_json.get("choices") if isinstance(payload_json, dict) else None
                if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
                    ctx["log"]("Tool agent warning: Groq response missing choices")
                    if router:
                        router.record_call(chosen_tier, "cloud", chosen_model, lat_ms, purpose="tool_agent", error="missing_choices")
                    break
                msg = choices[0].get("message") or {}
                tcalls = msg.get("tool_calls") or []
                if not tcalls:
                    content = fix_mojibake((msg.get("content") or "").strip())
                    if content:
                        if on_sentence:
                            on_sentence(content)
                        return content
                    break
                used_tools = True
                msgs.append({"role": "assistant", "content": msg.get("content") or "", "tool_calls": tcalls})
                if tracker:
                    tracker.set_meta(tools_used=True)
                    tracker.start_stage("tools")
                try:
                    _run_tool_calls_batch(tcalls, tools, msgs, ctx, planner=planner)
                finally:
                    if tracker:
                        tracker.stop_stage("tools")
            if used_tools and on_sentence and not friendly_error:
                return stream_chat_sentences(
                    msgs, chosen_model, api_key, on_sentence, offline_llm=offline_llm,
                    stop_check=stop_check, privacy_ctrl=priv, model_router=router, tier=chosen_tier,
                )
        except Exception as e:
            ctx["log"](f"Tool agent error: {e}")
            if router:
                router.record_call(chosen_tier, "cloud", chosen_model, 0.0, purpose="tool_agent", error=str(e))

    # Offline / Local-Only structured tool loop via Ollama
    if offline_llm and offline_llm.available_model():
        try:
            used_local_tools = False
            for _ in range(min(2, eff_steps)):
                if stop_check and stop_check():
                    return ""
                t_loc = time.time()
                if tracker:
                    tracker.set_meta(route="local")
                    tracker.start_stage("llm")
                try:
                    res = offline_llm.chat_with_tools(msgs, tools=tools) if tools else {"content": offline_llm.chat(msgs), "tool_calls": []}
                finally:
                    if tracker:
                        tracker.stop_stage("llm")
                lat_ms = (time.time() - t_loc) * 1000
                if not res:
                    break
                loc_model = res.get("model") or "ollama"
                if priv:
                    priv.record_egress(f"Ollama ({loc_model})", "local", "tool_agent", 0, 0, False)
                if router:
                    router.record_call("local", "local", loc_model, lat_ms, usage=res.get("usage"), purpose="tool_agent")
                tcalls = res.get("tool_calls") or []
                if not tcalls:
                    content = (res.get("content") or "").strip()
                    if content:
                        if on_sentence:
                            on_sentence(content)
                        return content
                    break
                used_local_tools = True
                msgs.append({"role": "assistant", "content": res.get("content") or "", "tool_calls": tcalls})
                if tracker:
                    tracker.set_meta(tools_used=True)
                    tracker.start_stage("tools")
                try:
                    _run_tool_calls_batch(tcalls, tools, msgs, ctx, planner=planner)
                finally:
                    if tracker:
                        tracker.stop_stage("tools")
            if used_local_tools:
                if on_sentence:
                    return stream_chat_sentences(msgs, chosen_model, "", on_sentence, offline_llm=offline_llm, stop_check=stop_check, privacy_ctrl=priv, model_router=router, tier="local")
                return offline_llm.chat(msgs)
        except Exception as e:
            ctx["log"](f"Offline tool agent error: {e}")

    if friendly_error:
        if on_sentence:
            on_sentence(friendly_error)
        return friendly_error
    if on_sentence:
        res = stream_chat_sentences(
            msgs, chosen_model, api_key if cloud_allowed else "", on_sentence,
            offline_llm=offline_llm, stop_check=stop_check, privacy_ctrl=priv, model_router=router, tier=chosen_tier,
        )
        return res
    return offline_llm.chat(msgs) if offline_llm else None


def run_batch_gated_tools(
    calls,
    executor_fn,
    safety_policy=None,
    approval_coordinator=None,
    speak_fn=None,
    listen_verdict_fn=None,
    cancel_event=None,
    lang="English",
):
    """Run READ_ONLY/WORKSPACE_WRITE actions immediately and batch-gate EXTERNAL_OR_DESTRUCTIVE/mcp write calls.

    Each call item is a dict: {'name': str, 'args': dict, 'label': str (optional), 'is_mcp': bool (optional)}.
    Model-supplied 'self_approved' or 'auto_approve' flags are strictly ignored.
    """
    from core.safety_policy import SafetyPolicy, SafetyTier

    policy = safety_policy or SafetyPolicy()
    immediate = []
    gated = []

    for item in (calls or []):
        name = str(item.get("name") or "").strip()
        args = dict(item.get("args") or {})
        is_mcp = bool(item.get("is_mcp") or name.startswith("mcp__"))
        dec = policy.classify(name, args=args, is_mcp=is_mcp)
        label = str(item.get("label") or f"{name} {args.get('action') or ''}".strip())
        entry = {"name": name, "args": args, "label": label, "decision": dec, "is_mcp": is_mcp}
        if dec.tier == SafetyTier.EXTERNAL_OR_DESTRUCTIVE or dec.requires_approval:
            gated.append(entry)
        else:
            immediate.append(entry)

    results = []
    # 1. Execute safe read & reversible local actions immediately
    for entry in immediate:
        if cancel_event is not None and cancel_event.is_set():
            results.append({"name": entry["name"], "status": "cancelled", "tier": entry["decision"].tier.value})
            break
        out = executor_fn(entry["name"], entry["args"])
        results.append({"name": entry["name"], "status": "executed", "tier": entry["decision"].tier.value, "result": out})

    if not gated:
        return {"ok": True, "approval": None, "results": results}

    # 2. Fail closed if no approval coordinator or listener is wired
    if approval_coordinator is None or not callable(listen_verdict_fn):
        for entry in gated:
            results.append({"name": entry["name"], "status": "denied", "tier": entry["decision"].tier.value, "reason": "no_approval_coordinator"})
        return {"ok": False, "approval": {"status": "denied", "approved": False, "verdict": "no_approval_coordinator"}, "results": results}

    # 3. Single crisp spoken summary for all gated actions in the batch
    batch_labels = [e["label"] for e in gated]
    verdict = approval_coordinator.request_batch_approval(
        batch_labels,
        speak_fn=speak_fn or (lambda _m: None),
        listen_verdict_fn=listen_verdict_fn,
        category="outbound_send",
        lang=lang,
        cancel_event=cancel_event,
    )
    if not verdict.get("approved"):
        for entry in gated:
            results.append({"name": entry["name"], "status": verdict.get("status", "denied"), "tier": entry["decision"].tier.value})
        return {"ok": False, "approval": verdict, "results": results}

    # 4. Execute approved gated actions sequentially with cancel check between each
    for entry in gated:
        if cancel_event is not None and cancel_event.is_set():
            results.append({"name": entry["name"], "status": "cancelled", "tier": entry["decision"].tier.value})
            break
        out = executor_fn(entry["name"], entry["args"])
        results.append({"name": entry["name"], "status": "executed", "tier": entry["decision"].tier.value, "result": out})

    return {"ok": True, "approval": verdict, "results": results}
