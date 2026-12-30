# JARVIS Architecture & Engineering Rules (`AGENTS.md`)

These rules apply to all changes in this repository.

## 1. Non-Negotiable Security & Biometrics
- **Do NOT replace, swap, uninstall, or downgrade** the local ONNX biometric models in `models/buffalo_l/` or `models/anti_spoof/`.
- Keep biometric verification fail-closed (`security/biometric_auth.py`): unknown faces, multiple faces, empty/corrupt frames, camera glitches, timeouts, missing/mismatched templates, or runtime exceptions must return denied/`False` without crashing the assistant.
- Never store raw webcam images or plaintext embeddings on disk.
- Reuse the single `biometric_auth` model instance across subsystems (never instantiate duplicate ONNX sessions).

## 2. Type Hints, Validation & Schemas
- Add type hints to all new public functions, classes, and methods.
- Validate all tool inputs/outputs and config files before execution.
- Fail closed on missing, corrupted, or unexpected schemas.

## 3. Secrets & Sandboxing
- **Zero hardcoded secrets.** Load credentials and API keys from `.env` via environment variables only.
- Never log secrets, API keys, tokens, or raw biometric vectors; route log payloads through `core.privacy.redact_secrets`.
- Restrict file write operations using `core.permissions.PermissionPolicy` (default workspace scope).

## 4. Safety Tier Classification (`SafetyPolicy`)
Every tool call belongs to one of three tiers (`core/safety_policy.py`):
- `READ_ONLY`: inspection, search, status, listing (no side effects).
- `WORKSPACE_WRITE`: reversible edits inside the active workspace (tracked by `UndoManager`).
- `EXTERNAL_OR_DESTRUCTIVE`: outbound messages/emails, git push, shell commands outside allowlist, file deletes/overwrites, MCP write/mutate tools. Always requires explicit human approval via `ApprovalGate` (HUD or Telegram inline Approve/Deny).

## 5. Testing & Verification
- Every new module in `core/` must include offline unit tests (`test_*.py`) discovered by `run_all_tests.py`.
- Never require a live webcam, microphone, or external API key for unit tests.
- Run `python run_all_tests.py` after changes and fix any failures before finishing.
