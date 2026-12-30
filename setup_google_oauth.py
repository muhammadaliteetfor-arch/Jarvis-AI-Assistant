"""One-time Google Workspace OAuth setup helper for JARVIS.

Usage:
  1. Download OAuth Desktop App credentials JSON from Google Cloud Console.
  2. Save it as:  workspace/google_credentials.json
  3. Run:         .venv\\Scripts\\python.exe setup_google_oauth.py
"""
import os
import sys

from core.google_control import GoogleWorkspaceController


def main() -> int:
    ctrl = GoogleWorkspaceController(base_dir=os.path.dirname(os.path.abspath(__file__)))
    st = ctrl.status()
    if not st["credentials_file_exists"]:
        print(f"[MISSING] Put your Google Cloud OAuth Desktop JSON at:\n  {st['credentials_path']}")
        print("Steps: Google Cloud Console -> APIs & Services -> Credentials -> Create OAuth Client ID (Desktop app) -> Download JSON.")
        print("Enable APIs: Google Drive, Google Sheets, Google Docs, Google Calendar, Gmail.")
        return 1

    print(f"Found credentials at: {st['credentials_path']}")
    print("Opening browser for Google OAuth consent...")
    res = ctrl.authenticate_interactive()
    if res.get("ok"):
        print(f"[OK] Google Workspace connected! Token saved to: {res['token_file']}")
        return 0
    print(f"[ERROR] {res.get('error', 'OAuth failed')}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
