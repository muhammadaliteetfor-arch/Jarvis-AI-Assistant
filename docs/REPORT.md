# JARVIS Command Center — Technical Report & Evaluation Summary

## 1. Problem Statement
Personal desktop AI assistants typically suffer from three structural gaps:
1. **Unverified Execution Risk:** Voice commands or LLM hallucinations can trigger destructive shell commands, file deletions, or outbound messages without cryptographic user verification or human-in-the-loop approval.
2. **Latency & Token Bloat:** Sending full chat histories and all tool schemas on every turn causes high latency, `HTTP 413` payload overflows on free-tier APIs, and unnecessary cloud round-trips.
3. **Opaque Failures & Brittle Orchestration:** Heavy abstraction frameworks (such as LangChain/LangGraph) add cold-start overhead on Windows Python 3.13 without solving local biometric gating, offline Ollama fallback, or deterministic tool validation.

## 2. Methodology & System Architecture
JARVIS uses a **direct, zero-bloat HTTP execution layer** (`requests.Session` connection pooling + strict per-tier timeouts and bounded retries) instead of LangChain/LangGraph:

- **Adaptive Tiered Model Routing (`core/model_router.py`):** Routes lightweight queries to the fast model (`openai/gpt-oss-20b` default, configurable via `JARVIS_FAST_MODEL`), complex/tool/Urdu-script requests to the reasoning tier (`openai/gpt-oss-120b`), vision requests to `meta-llama/llama-4-scout-17b-16e-instruct`, and offline/local-only turns to Ollama. Local `/api/tags` probing is skipped on cloud turns and TTL-cached (`15.0s`) when used.
- **Bounded Tool-Calling Agent (`core/agent_tools.py`):**
  - Dynamic tool pruning (`select_relevant_tools`, capped at 5 schemas per turn).
  - Bounded history trimming (`_trim_history`: last 4 turns, 1,000-char cap per message).
  - Tool result truncation (`1,500` chars) to stay under Groq's free-tier ~8,000 TPM budget.
  - Strict JSON schema + semantic validation (`validate_tool_args`) and malformed `tool_calls` guards.
  - Friendly HUD error mapping (`format_groq_http_error`) for `HTTP 404` (retired/invalid model) and `HTTP 413` (oversized request), with no blind streaming retries.
- **Hybrid Local RAG (`core/memory_rag.py`):** Combines SQLite FTS5 BM25 keyword search with deterministic 128-D dense embeddings via Reciprocal Rank Fusion (RRF), excluding sensitive paths.
- **Safety Policy & Human Approval (`core/safety_policy.py`, `core/approval_gate.py`):** Classifies every tool call into `READ_ONLY`, `WORKSPACE_WRITE`, or `EXTERNAL_OR_DESTRUCTIVE` (gated by explicit approval).
- **Observability (`core/latency_telemetry.py`):** Zero-dependency monotonic tracker (`time.perf_counter()`) emitting idempotent, privacy-safe JSONL records (`logs/voice_latency.jsonl`) across **both** shortcut and agent paths (`stt_ms`, `route_ms`, `llm_ms`, `tools_ms`, `tts_ms`, `total_ms`, `route`, `tools_used`).

## 3. Model & Algorithm Choices (Weights Excluded from Git)
To keep the repository lightweight and within GitHub's 100 MB file limit, binary ONNX weights are excluded via `.gitignore` and verified locally at startup via SHA-256 checksums:

| Stage | Model / Algorithm | Purpose |
| --- | --- | --- |
| Stage A | SCRFD (`det_10g.onnx`) + Laplacian/hash checks | Face detection, multi-face rejection, blur/exposure/frozen-feed guards |
| Stage B | MiniFASNetV2 + MiniFASNetV1SE | Passive anti-spoofing ensemble (`2.7x` & `4.0x` crops) |
| Stage C | `2d106det.onnx` + 5-pt landmarks | Active blink / head-turn / nod challenge with anti-slide parallax check |
| Stage D | ResNet-50 ArcFace (`w600k_r50.onnx`) | L2-normalized 512-D cosine verification against AES-256-GCM encrypted embeddings |
| Stage E | Multi-frame consensus (5 frames / 6.5s) | Issues expiring in-memory session token gating privileged actions |
| Voice Auth | Acoustic speaker embedding (`core/voice_auth.py`) | Volume-invariant sensitive-command voice guard |

## 4. Evaluation Metrics & Verification Results
- **Automated Offline Test Suite:** `143` unit tests discovered by `run_all_tests.py` (`142 passed`, `1 opt-in skipped` via `JARVIS_LIVE_TTS_TEST=1`, `0 failed` in `12.89s` on Windows Python 3.13).
- **Cold-Start Overhead Audit (measured in `.venv`):** `import requests` (`480.3 ms`) + 6 core orchestration modules (`359.9 ms`) = **`840.2 ms` total**—far leaner than LangChain/LangGraph stacks.
- **Audio Decoder Determinism:** Offline MP3 fixture (`tests/fixtures/audio_check.mp3`, `11,232` bytes) decodes via `miniaudio` to `44,928` non-zero PCM samples with zero network dependency.
- **Biometric Security Posture:** Fail-closed on empty/corrupt frames, multi-face frames, camera disconnects, spoof scores, missing/tampered checksums, and expired session tokens; zero raw webcam images or plaintext embeddings stored on disk.

## 5. Limitations
- Desktop UI (`Assistant-hud.py`) and some OS automation (`pywin32`, `comtypes`, `pyautogui`) are **Windows-specific**.
- `Assistant-hud.py` is currently a large single-file entry point; incremental extraction into `src/` modules is planned.
- Free-tier Groq rate limits (~8,000 TPM on `gpt-oss` models) constrain very large multi-step prompts; local Ollama is recommended for unlimited offline sessions.
- Live `edge_tts` synthesis depends on external network reachability (covered by an opt-in smoke test).

## 6. Future Scope
- Incremental `src/` package refactor once launcher, Docker, and test import paths are updated together.
- In-HUD **p50 / p95 latency dashboard** powered by `logs/voice_latency.jsonl`.
- Skip redundant `to_english()` LLM round-trip for Urdu prompts already routed to the reasoning model.
- Unify `ask_ai()` in `Assistant-hud.py` with the pooled HTTP session, bounded retry, and friendly error helpers from `core/agent_tools.py`.
