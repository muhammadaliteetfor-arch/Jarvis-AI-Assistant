# JARVIS Command Center

A bilingual (English + Urdu) voice- and HUD-controlled AI desktop assistant for Windows, built with Python, Tkinter, and a fail-closed local ONNX Runtime biometric security pipeline.

## Core Capabilities

- **Voice + Bilingual AI**: Wake-word (`Jarvis`) & Friend Mode listening via `sounddevice`, Groq Whisper + Google STT, `edge-tts` / `pyttsx3` speech, and Groq + local Ollama fallback.
- **Fail-Closed ONNX Biometric Security Suite** (`security/biometric_auth.py`):
  - **Stage A — SCRFD + Quality/Freeze Guards** (`models/buffalo_l/det_10g.onnx`): Rejects 0 faces, >1 face, low confidence, blur (Laplacian variance), bad lighting, extreme pose, black frames, and identical-hash frozen/virtual feeds.
  - **Stage B — Passive Anti-Spoofing Ensemble** (`MiniFASNetV2` + `MiniFASNetV1SE`): Averages per-model softmax probabilities across `2.7x` and `4.0x` crops to block print & screen replay attacks before identity matching.
  - **Stage C — Active Challenge-Response** (`2d106det.onnx` + 5-pt landmarks): Randomized short-timeout blink, left/right head turn, or nod check with anti-slide parallax check.
  - **Stage D — ResNet-50 ArcFace Verification** (`models/buffalo_l/w600k_r50.onnx`): L2-normalized 512-D cosine matching against AES-256-GCM encrypted embeddings (key stored in Windows Credential Vault via `keyring`, zero raw webcam photos on disk).
  - **Stage E — Multi-Frame Consensus & Expiring Session Token**: Requires 5 consecutive valid live frames within 2s before issuing an expiring in-memory session token that gates file writes, shell commands, app automation, and Project Vault.
  - **Startup Integrity, Lockout & Audit**: SHA-256 checksums verified for all 5 ONNX models at startup, exponential backoff lockout, and append-only numeric `.jarvis_logs/biometric_audit.jsonl`.
- **Presence Guard** (`core/presence_guard.py`): Background walk-away auto-lock, shoulder-surfer detection, and ONNX stranger alerts without saving photos.
- **Voice Biometrics** (`core/voice_auth.py`), **Project Vault** (`core/project_vault.py`), **Smart Messaging**, **HUD Dashboard**, **Phone QR & Telegram Bridges**.

## Setup (Python 3.13 Virtual Environment)

> Note: ONNX Runtime wheels target Python 3.11–3.14; Python 3.13 is used in `.venv` (which `Launch_JARVIS.bat` and `Launch_JARVIS.vbs` select automatically).

1. Create `.venv` (Python 3.13) and install dependencies:
   ```powershell
   uv venv --python 3.13 .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   ```
2. Verify ONNX models & SHA-256 checksums:
   ```powershell
   .\.venv\Scripts\python.exe -m security.biometric_auth --status
   ```
3. Enroll encrypted owner biometrics via live webcam (multi-angle after liveness):
   ```powershell
   .\.venv\Scripts\python.exe -m security.biometric_auth --enroll --owner "Muhammad Ali"
   ```
4. Calibrate ArcFace cosine threshold (optional `--impostors <dir_or_npy>` and `--apply` to save):
   ```powershell
   .\.venv\Scripts\python.exe -m security.biometric_auth --calibrate --impostors path\to\impostor_faces --apply
   ```
5. Create `.env` in the project folder with your Groq / SMTP / IMAP credentials, then launch via `Launch_JARVIS.vbs`, `Launch_JARVIS.bat`, or `.\.venv\Scripts\python.exe Assistant-hud.py`.

## Offline Tests

Run all offline unit tests (no camera/mic required):
```powershell
.\.venv\Scripts\python.exe run_all_tests.py
```

*(Earlier prototype scripts are preserved in `legacy/`.)*

## Author

Muhammad Ali