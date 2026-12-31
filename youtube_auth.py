"""Simple OAuth 2.0 helper for connecting JARVIS to the YouTube Data API v3.

Usage:
    python youtube_auth.py

Other JARVIS modules can import:
    from youtube_auth import get_youtube_service
"""
from __future__ import annotations

import os
from typing import Any, Optional

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

# YouTube scopes: general management + force-ssl required for reading/replying to comments.
SCOPES = [
    "https://www.googleapis.com/auth/youtube",
    "https://www.googleapis.com/auth/youtube.force-ssl",
]

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CLIENT_SECRET_FILE = os.path.join(BASE_DIR, "client_secret.json")
TOKEN_FILE = os.path.join(BASE_DIR, "token.json")


def get_youtube_service(
    client_secret_file: Optional[str] = None,
    token_file: Optional[str] = None,
) -> Any:
    """Authenticate with OAuth 2.0 and return a YouTube Data API v3 client.

    - Loads cached credentials from `token.json` when available.
    - Refreshes the token automatically if expired and a refresh token exists.
    - Opens a local browser login flow (`run_local_server(port=0)`) on first run.
    - Never prints or logs secret file contents.
    """
    secret_path = os.path.abspath(client_secret_file or CLIENT_SECRET_FILE)
    tok_path = os.path.abspath(token_file or TOKEN_FILE)

    creds: Optional[Credentials] = None

    # Reuse saved token if it already exists.
    if os.path.isfile(tok_path):
        creds = Credentials.from_authorized_user_file(tok_path, SCOPES)

    # Refresh expired credentials or launch interactive OAuth login.
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not os.path.isfile(secret_path):
                raise FileNotFoundError(
                    f"Missing OAuth client file: {secret_path}\n"
                    "Download your Desktop app OAuth JSON from Google Cloud Console "
                    "and save it as 'client_secret.json' in the JARVIS folder."
                )
            flow = InstalledAppFlow.from_client_secrets_file(secret_path, SCOPES)
            print("Opening your browser for Google OAuth login...")
            creds = flow.run_local_server(port=0)

        # Persist credentials for future runs so you do not have to log in each time.
        with open(tok_path, "w", encoding="utf-8") as fh:
            fh.write(creds.to_json())

    return build("youtube", "v3", credentials=creds)


def main() -> int:
    """Connect to YouTube Data API v3 and print the authenticated channel title."""
    try:
        youtube = get_youtube_service()
        response = youtube.channels().list(part="snippet", mine=True).execute()
    except FileNotFoundError as exc:
        print(f"[MISSING CREDENTIALS] {exc}")
        return 1
    except HttpError as exc:
        print(f"[YOUTUBE API ERROR] HTTP {exc.resp.status}: {exc}")
        return 1

    items = response.get("items") or []
    if not items:
        print("Authenticated successfully, but no YouTube channel was found on this account.")
        return 0

    channel_title = items[0].get("snippet", {}).get("title", "Unknown Channel")
    print(f"Connected to YouTube channel: {channel_title}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
