# J.A.R.V.I.S. Command Center

[![CI](https://github.com/muhammadaliteetfor-arch/Jarvis-AI-Assistant/actions/workflows/ci.yml/badge.svg)](https://github.com/muhammadaliteetfor-arch/Jarvis-AI-Assistant/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/Python-3.13-3776AB?logo=python&logoColor=white)
![Platform](https://img.shields.io/badge/Platform-Windows-0078D6?logo=windows&logoColor=white)
![Security](https://img.shields.io/badge/Auth-ONNX%20Biometric%20Fail--Closed-00B894)
![Tests](https://img.shields.io/badge/Tests-142%20Passed%20%7C%201%20Opt--In-2EA44F)
[![Live Demo](https://img.shields.io/badge/Live%20Demo-Coming%20Soon-orange)](#live-demo)

A bilingual (**English + Urdu**) voice- and HUD-controlled AI desktop assistant for Windows—built with Python, Tkinter, direct pooled HTTP LLM orchestration (Groq + local Ollama fallback), hybrid SQLite FTS5 RAG memory, MCP tool integration, and a **fail-closed local ONNX biometric security pipeline**.

---

## Live Demo

> **[Live Demo]** — *Deployment / video walkthrough URL placeholder: paste your live demo or YouTube showcase link here.*

---

## Executive Summary

- **Problem:** Most desktop AI assistants either lack real security boundaries around file/shell/messaging actions, suffer from slow/bloated orchestration frameworks, or fail silently on API limits and network hiccups.
- **Solution:** JARVIS combines a lean, zero-bloat direct HTTP tool-calling engine with tiered model routing, per-turn latency telemetry, human-in-the-loop safety gating, and a 5-stage local ONNX biometric lock—zero raw webcam images or plaintext embeddings ever touch disk.
- **Key Highlights:**
  - **Voice + Bilingual AI:** Wake-word (`Jarvis`) & Friend Mode via `sounddevice`, Groq Whisper + Google STT (`first_win_transcribe`), `edge-tts` / `pyttsx3` neural speech with `miniaudio` PCM streaming, and English/Urdu script-aware routing.
  - **Fail-Closed Biometric Lock:** 5-stage ONNX Runtime pipeline (SCRFD + quality/freeze guards → MiniFASNet passive anti-spoofing → active blink/head-turn challenge → ResNet-50 ArcFace 512-D cosine match → multi-frame consensus & expiring session token).
  - **Hardened Agent Engine:** Dynamic tool pruning (max 5 relevant schemas), bounded 4-turn history trimming, strict JSON-schema argument validation, friendly `HTTP 404` / `HTTP 413` HUD errors, and local Ollama TTL-cached fallback.
  - **Per-Turn Latency Telemetry:** Zero-dependency `TurnLatencyTracker` logs `stt_ms`, `route_ms`, `llm_ms`, `tools_ms`, `tts_ms`, and `total_ms` to `logs/voice_latency.jsonl` across both shortcut and agent turns—with zero prompt, audio, or secret data logged.
  - **Safety Tiers & Approval Gate:** Classifies every tool call as `READ_ONLY`, `WORKSPACE_WRITE` (undo-tracked), or `EXTERNAL_OR_DESTRUCTIVE` (gated by explicit human approval).
  - **Hybrid Local RAG & Integrations:** SQLite FTS5 BM25 + 128-D dense embeddings (RRF), MCP (`stdio` & HTTP/SSE), Google Workspace, browser control, messaging hub, calendar, and Telegram / Phone QR bridges.

---

## System Architecture & Workflow Diagram

```mermaid
flowchart TD
    A["User Input (Voice Mic / Typed HUD)"] --> B["STT Capture: Whisper + Google (first_win_transcribe)"]
    B --> C["TurnLatencyTracker Start (stt_ms)"]
    C --> D["Command Dispatcher: handle()"]
    D --> E{"Biometric Session Valid?"}
    E -- "No (Fail-Closed)" --> F["Security Lock Screen (5-Stage ONNX Pipeline)"]
    E -- "Yes" --> G{"Deterministic Shortcut Match?"}
    G -- "Yes (route=shortcut)" --> H["Local Handler (Tasks / Apps / System / Undo)"]
    G -- "No" --> I["ModelRouter.select_route() (route_ms)"]
    I --> J{"Cloud Key & Online?"}
    J -- "Cloud" --> K["Groq Pooled HTTP (Fast / Reasoning / Vision)"]
    J -- "Local / Offline" --> L["Ollama Local Fallback (TTL-Cached Tags)"]
    K --> M["Bounded Tool-Calling Loop (max 5 tools, 4 turns)"]
    L --> M
    M --> N{"SafetyPolicy Tier Check"}
    N -- "READ_ONLY / WORKSPACE_WRITE" --> O["Execute Tool + UndoManager Snapshot"]
    N -- "EXTERNAL_OR_DESTRUCTIVE" --> P["ApprovalGate (HUD / Telegram Confirm)"]
    P -- "Approved" --> O
    P -- "Denied / Timeout" --> Q["Safe Abort & Audit Log"]
    O --> R["Synthesize & Stream Reply (edge-tts / miniaudio)"]
    H --> R
    Q --> R
    R --> S["Emit Idempotent JSONL Telemetry (logs/voice_latency.jsonl)"]
```

### Step-by-Step Pipeline Explanation
1. **Capture & Transcription:** Audio enters via `sounddevice` and is transcribed by `first_win_transcribe` (racing Groq Whisper with Google STT). `stt_ms` is recorded monotonically.
2. **Command Dispatch & Biometric Gate:** `handle()` starts a single `TurnLatencyTracker` before routing. Privileged operations fail closed unless an unexpired in-memory session token issued by `security/biometric_auth.py` is active.
3. **Shortcut Fast-Path:** Deterministic commands (time, volume, tasks, undo, memory queries, local features) execute immediately with `route="shortcut"` and zero LLM latency.
4. **Tiered Model Routing:** Open-ended or multi-step requests flow into `ModelRouter.select_route()` (skipping Ollama probes on cloud turns to eliminate dead-socket stalls).
5. **Tool Execution & Safety Gating:** `run_tool_agent()` prunes tool schemas (max 5), trims chat history (last 4 turns), validates JSON arguments, enforces `SafetyPolicy` / `ApprovalGate`, and surfaces clear HUD errors on `HTTP 404` or `HTTP 413`.
6. **Playback & Telemetry:** Replies stream via `edge-tts` / `miniaudio` while recording `tts_ms`. A `finally:` block emits exactly one idempotent, privacy-safe summary record to `logs/voice_latency.jsonl`.

---

## Screenshots / UI Showcase

| Command Center Dashboard | AI Core — Subsystems & LLM |
| --- | --- |
| ![Command Center](screenshots/01_command_center.jpg) | ![AI Core Subsystems](screenshots/02_ai_core_subsystems.png) |

| AI Voice & Biometrics | Smart Messaging |
| --- | --- |
| ![AI Voice & Biometrics](screenshots/03_ai_voice_biometrics.png) | ![Smart Messaging](screenshots/04_smart_messaging.png) |

| Settings & Security | Biometric Security Lock |
| --- | --- |
| ![Settings & Security](screenshots/05_settings_security.png) | ![Security Lock](screenshots/06_security_lock.png) |

*(Private memory/phone-number screens were intentionally excluded from `screenshots/`.)*

---

## Project Structure

```text
Jarvis-AI-Assistant/
├── .github/
│   └── workflows/
│       └── ci.yml                # Automated syntax, lint & offline unit tests
├── docs/
│   └── REPORT.md                 # Technical report & evaluation summary
├── legacy/                       # Archived earlier prototype scripts
├── screenshots/                  # Safe, curated HUD screenshots (6 images)
├── src/
│   ├── Assistant-hud.py          # Primary desktop Command Center entry point
│   ├── core/                     # Modular runtime engine
│   │   ├── agent_tools.py        # Bounded tool-calling loop, schema validator, HTTP pool
│   │   ├── approval_gate.py      # Human-in-the-loop approval gate
│   │   ├── latency_telemetry.py  # Zero-dependency per-turn JSONL latency tracker
│   │   ├── mcp_client.py         # MCP JSON-RPC 2.0 client (stdio + HTTP/SSE)
│   │   ├── memory_rag.py         # Hybrid SQLite FTS5 + 128-D dense RRF memory
│   │   ├── model_router.py       # Adaptive fast/reasoning/vision/local router
│   │   ├── offline_ai.py         # Pooled Ollama fallback with TTL tag cache
│   │   ├── orchestrator.py       # Isolated researcher/coder/reviewer sub-agents
│   │   ├── safety_policy.py      # 3-tier tool safety classification
│   │   └── voice_pipeline.py     # First-win STT & miniaudio streaming TTS
│   ├── Features/                 # Built-in plugins (study, coding, office, translate, etc.)
│   └── security/                 # Fail-closed ONNX biometric auth & config schema
├── tests/
│   ├── fixtures/audio_check.mp3  # Offline deterministic MP3 fixture
│   └── test_*.py                 # All 23 offline unit test modules (143 tests)
├── Launch_JARVIS.bat             # Windows launcher (auto-selects .venv -> src/)
├── Launch_JARVIS.vbs             # Silent Windows launcher
├── run_all_tests.py              # Offline unit test runner (adds src/ to sys.path)
├── requirements.txt              # Pinned Python 3.13 dependencies
├── .env.example                  # Non-secret environment variable template
└── .gitignore                    # Excludes secrets, biometrics, logs & ML weights
```

---

## Installation & Usage

> **Note:** Tested on **Windows** with **Python 3.13** inside `.venv`. Heavy ONNX model weights are intentionally excluded from Git (see below).

### 1. Clone & Create Virtual Environment
```powershell
git clone https://github.com/muhammadaliteetfor-arch/Jarvis-AI-Assistant.git
cd Jarvis-AI-Assistant
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### 2. Configure Environment Variables
Copy `.env.example` to `.env` and fill in your own keys (never commit `.env`):
```powershell
copy .env.example .env
```
Key optional overrides:
- `GROQ_API_KEY` — Enables cloud LLM & Whisper STT (local Ollama works offline).
- `JARVIS_FAST_MODEL` — Defaults to `openai/gpt-oss-20b`.
- `JARVIS_REASONING_MODEL` — Defaults to `openai/gpt-oss-120b`.

### 3. Download / Place Local ONNX Biometric Models (Not Stored in Git)
Because `w600k_r50.onnx` is `166.3 MB` (over GitHub's 100 MB limit), model weights are excluded via `.gitignore`. Place the pinned ONNX files locally under:
- `models/buffalo_l/` (`det_10g.onnx`, `2d106det.onnx`, `w600k_r50.onnx` — InsightFace `buffalo_l` pack)
- `models/anti_spoof/` (`2.7_80x80_MiniFASNetV2.onnx`, `4_0_0_80x80_MiniFASNetV1SE.onnx` — Silent-Face MiniFASNet)

Verify checksums & enroll your encrypted local profile:
```powershell
.\.venv\Scripts\python.exe -m security.biometric_auth --status
.\.venv\Scripts\python.exe -m security.biometric_auth --enroll --owner "Your Name"
```

### 4. Launch JARVIS
Double-click `Launch_JARVIS.vbs` (silent) or `Launch_JARVIS.bat`, or run directly:
```powershell
.\.venv\Scripts\python.exe src\Assistant-hud.py
```

---

## Testing & CI

Run the full offline unit test suite (no webcam, microphone, or API keys required):
```powershell
.\.venv\Scripts\python.exe run_all_tests.py
```
- **Latest result:** `143` discovered — **`142 passed`, `1 opt-in skipped` (`JARVIS_LIVE_TTS_TEST=1`), `0 failed`** in `~13s`.
- Every push/PR to `main` runs `.github/workflows/ci.yml` (`py_compile`, `flake8` critical checks, advisory style checks, and `run_all_tests.py`).

---

## Technical Report & Evaluation Summary

See the full engineering report in [`docs/REPORT.md`](docs/REPORT.md) covering:
- Why direct pooled HTTP orchestration beat LangChain/LangGraph (`840 ms` cold start in `.venv`).
- Biometric model selection, anti-spoofing ensemble design, and fail-closed guarantees.
- Per-turn latency instrumentation (`logs/voice_latency.jsonl`) and request-size budgeting.
- Known limitations and roadmap.

---

## License & Author

Built and maintained by **Muhammad Ali** — [GitHub](https://github.com/muhammadaliteetfor-arch/Jarvis-AI-Assistant).
