"""Unified Google Workspace REST controller (Drive, Sheets, Docs, Calendar, Gmail).

Security & Safety Rules:
- Zero hardcoded secrets. Loads OAuth client credentials/tokens from paths
  configured via env vars (`GOOGLE_CREDENTIALS_FILE`, `GOOGLE_TOKEN_FILE`)
  or default `workspace/google_credentials.json` & `workspace/google_token.json`.
- Never logs raw access/refresh tokens; routes error messages through `redact_secrets`.
- Fails closed with clear setup instructions when credentials/tokens are missing or invalid.
"""
from __future__ import annotations

import base64
from email.mime.text import MIMEText
import json
import os
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple
import urllib.parse

import requests

from core.privacy import redact_secrets


DEFAULT_SCOPES: Tuple[str, ...] = (
    "https://www.googleapis.com/auth/drive",
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/documents",
    "https://www.googleapis.com/auth/calendar",
    "https://www.googleapis.com/auth/gmail.modify",
)

READ_ONLY_ACTIONS = frozenset({
    "status",
    "drive_list",
    "drive_search",
    "sheets_read",
    "docs_read",
    "calendar_list",
    "gmail_list",
    "gmail_read",
})

WRITE_ACTIONS = frozenset({
    "drive_create_folder",
    "drive_upload",
    "drive_delete",
    "sheets_update",
    "sheets_append",
    "docs_create",
    "docs_append",
    "calendar_create",
    "calendar_reschedule",
    "calendar_cancel",
    "gmail_send",
    "gmail_trash",
})


class GoogleWorkspaceController:
    """Thread-safe REST wrapper for Google Drive, Sheets, Docs, Calendar, and Gmail."""

    def __init__(
        self,
        base_dir: str = ".",
        credentials_file: Optional[str] = None,
        token_file: Optional[str] = None,
        http_client: Any = None,
        timeout_s: float = 15.0,
    ) -> None:
        self.base_dir = os.path.abspath(base_dir)
        self.credentials_file = credentials_file or os.getenv(
            "GOOGLE_CREDENTIALS_FILE",
            os.path.join(self.base_dir, "workspace", "google_credentials.json"),
        )
        self.token_file = token_file or os.getenv(
            "GOOGLE_TOKEN_FILE",
            os.path.join(self.base_dir, "workspace", "google_token.json"),
        )
        self.timeout_s = float(timeout_s)
        self._http = http_client or requests.Session()
        self._lock = threading.Lock()
        self._access_token: str = ""
        self._expires_at: float = 0.0

    def status(self) -> Dict[str, Any]:
        """Return non-secret readiness status for Google Workspace OAuth."""
        has_creds = os.path.isfile(self.credentials_file)
        has_token = os.path.isfile(self.token_file) or bool(os.getenv("GOOGLE_ACCESS_TOKEN"))
        return {
            "ok": has_token,
            "credentials_file_exists": has_creds,
            "token_file_exists": os.path.isfile(self.token_file),
            "env_token_set": bool(os.getenv("GOOGLE_ACCESS_TOKEN")),
            "credentials_path": self.credentials_file,
            "token_path": self.token_file,
            "scopes": list(DEFAULT_SCOPES),
            "ready": has_token,
            "hint": (
                "Ready."
                if has_token
                else (
                    "Place your Google Cloud OAuth Desktop credentials JSON at "
                    f"'{self.credentials_file}' and run authenticate_interactive() "
                    "or set GOOGLE_ACCESS_TOKEN in .env."
                )
            ),
        }

    def _get_access_token(self) -> Tuple[Optional[str], Optional[str]]:
        """Load a valid OAuth access token (refreshing when needed); fail closed if unavailable."""
        env_tok = (os.getenv("GOOGLE_ACCESS_TOKEN") or "").strip()
        if env_tok:
            return env_tok, None

        with self._lock:
            if self._access_token and time.time() < (self._expires_at - 60):
                return self._access_token, None

            if not os.path.isfile(self.token_file):
                return None, (
                    "Google Workspace is not authenticated yet. Place OAuth credentials at "
                    f"{self.credentials_file} and authorize to create {self.token_file}."
                )

            try:
                with open(self.token_file, "r", encoding="utf-8") as f:
                    tok_data = json.load(f)
            except Exception as exc:
                safe_err, _ = redact_secrets(str(exc))
                return None, f"Failed to read Google token file: {safe_err}"

            access = str(tok_data.get("token") or tok_data.get("access_token") or "").strip()
            expiry = float(tok_data.get("expiry_ts") or 0.0)
            if access and (expiry == 0.0 or time.time() < (expiry - 60)):
                self._access_token = access
                self._expires_at = expiry or (time.time() + 1800)
                return self._access_token, None

            refresh_tok = str(tok_data.get("refresh_token") or "").strip()
            client_id = str(tok_data.get("client_id") or "").strip()
            client_secret = str(tok_data.get("client_secret") or "").strip()
            token_uri = str(tok_data.get("token_uri") or "https://oauth2.googleapis.com/token").strip()
            if not (refresh_tok and client_id and client_secret):
                return None, "Google token expired and missing refresh credentials. Re-authenticate."

            try:
                resp = self._http.post(
                    token_uri,
                    data={
                        "client_id": client_id,
                        "client_secret": client_secret,
                        "refresh_token": refresh_tok,
                        "grant_type": "refresh_token",
                    },
                    timeout=self.timeout_s,
                )
                if resp.status_code != 200:
                    return None, f"Google token refresh failed (HTTP {resp.status_code})."
                payload = resp.json()
                new_tok = str(payload.get("access_token") or "").strip()
                if not new_tok:
                    return None, "Google token refresh response missing access_token."
                expires_in = int(payload.get("expires_in") or 3600)
                tok_data["access_token"] = new_tok
                tok_data["expiry_ts"] = time.time() + expires_in
                os.makedirs(os.path.dirname(os.path.abspath(self.token_file)), exist_ok=True)
                with open(self.token_file, "w", encoding="utf-8") as f:
                    json.dump(tok_data, f, indent=2)
                self._access_token = new_tok
                self._expires_at = tok_data["expiry_ts"]
                return self._access_token, None
            except Exception as exc:
                safe_err, _ = redact_secrets(str(exc))
                return None, f"Google token refresh error: {safe_err}"

    def authenticate_interactive(self, scopes: Optional[Tuple[str, ...]] = None) -> Dict[str, Any]:
        """Run local browser OAuth flow using google-auth-oauthlib when installed."""
        if not os.path.isfile(self.credentials_file):
            return {"ok": False, "error": f"Credentials file not found: {self.credentials_file}"}
        try:
            from google_auth_oauthlib.flow import InstalledAppFlow
        except ImportError:
            return {
                "ok": False,
                "error": "Install google-auth-oauthlib to run interactive OAuth login: pip install google-auth-oauthlib",
            }
        try:
            flow = InstalledAppFlow.from_client_secrets_file(self.credentials_file, list(scopes or DEFAULT_SCOPES))
            creds = flow.run_local_server(port=0)
            os.makedirs(os.path.dirname(os.path.abspath(self.token_file)), exist_ok=True)
            data = json.loads(creds.to_json())
            with open(self.token_file, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
            with self._lock:
                self._access_token = str(data.get("token") or "")
                self._expires_at = time.time() + 3000
            return {"ok": True, "token_file": self.token_file}
        except Exception as exc:
            safe_err, _ = redact_secrets(str(exc))
            return {"ok": False, "error": safe_err}

    def _request(
        self,
        method: str,
        url: str,
        params: Optional[Dict[str, Any]] = None,
        json_body: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        token, err = self._get_access_token()
        if err or not token:
            return {"ok": False, "error": err or "not_authenticated"}
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        try:
            resp = self._http.request(
                method,
                url,
                headers=headers,
                params=params,
                json=json_body,
                timeout=self.timeout_s,
            )
            if resp.status_code == 204:
                return {"ok": True, "data": {}}
            if resp.status_code >= 400:
                snippet = ""
                try:
                    snippet = resp.content.decode("utf-8", errors="replace")[:260]
                except Exception:
                    snippet = str(getattr(resp, "text", ""))[:260]
                safe_snip, _ = redact_secrets(snippet)
                return {"ok": False, "error": f"HTTP {resp.status_code}: {safe_snip}"}
            try:
                return {"ok": True, "data": resp.json()}
            except Exception:
                return {"ok": True, "data": {}}
        except Exception as exc:
            safe_err, _ = redact_secrets(str(exc))
            return {"ok": False, "error": safe_err}

    # ---------- Google Drive ----------
    def drive_list(self, page_size: int = 15) -> Dict[str, Any]:
        res = self._request(
            "GET",
            "https://www.googleapis.com/drive/v3/files",
            params={"pageSize": max(1, min(50, int(page_size))), "fields": "files(id,name,mimeType,modifiedTime)"},
        )
        if not res["ok"]:
            return res
        return {"ok": True, "files": (res["data"] or {}).get("files", [])}

    def drive_search(self, query: str, page_size: int = 10) -> Dict[str, Any]:
        q = (query or "").replace("'", "").strip()
        if not q:
            return {"ok": False, "error": "query is required"}
        res = self._request(
            "GET",
            "https://www.googleapis.com/drive/v3/files",
            params={
                "q": f"name contains '{q}' and trashed = false",
                "pageSize": max(1, min(50, int(page_size))),
                "fields": "files(id,name,mimeType,modifiedTime)",
            },
        )
        if not res["ok"]:
            return res
        return {"ok": True, "files": (res["data"] or {}).get("files", [])}

    def drive_create_folder(self, name: str, parent_id: str = "") -> Dict[str, Any]:
        body: Dict[str, Any] = {
            "name": (name or "").strip(),
            "mimeType": "application/vnd.google-apps.folder",
        }
        if not body["name"]:
            return {"ok": False, "error": "name is required"}
        if parent_id:
            body["parents"] = [parent_id]
        return self._request("POST", "https://www.googleapis.com/drive/v3/files", json_body=body)

    def drive_delete(self, file_id: str) -> Dict[str, Any]:
        fid = (file_id or "").strip()
        if not fid:
            return {"ok": False, "error": "file_id is required"}
        return self._request("DELETE", f"https://www.googleapis.com/drive/v3/files/{urllib.parse.quote(fid)}")

    # ---------- Google Sheets ----------
    def sheets_read(self, spreadsheet_id: str, cell_range: str = "Sheet1!A1:Z50") -> Dict[str, Any]:
        sid = (spreadsheet_id or "").strip()
        if not sid:
            return {"ok": False, "error": "spreadsheet_id is required"}
        url = f"https://sheets.googleapis.com/v4/spreadsheets/{urllib.parse.quote(sid)}/values/{urllib.parse.quote(cell_range)}"
        res = self._request("GET", url)
        if not res["ok"]:
            return res
        return {"ok": True, "values": (res["data"] or {}).get("values", [])}

    def sheets_update(self, spreadsheet_id: str, cell_range: str, values: List[List[Any]]) -> Dict[str, Any]:
        sid = (spreadsheet_id or "").strip()
        if not sid or not cell_range:
            return {"ok": False, "error": "spreadsheet_id and cell_range are required"}
        url = f"https://sheets.googleapis.com/v4/spreadsheets/{urllib.parse.quote(sid)}/values/{urllib.parse.quote(cell_range)}"
        return self._request("PUT", url, params={"valueInputOption": "USER_ENTERED"}, json_body={"values": values})

    def sheets_append(self, spreadsheet_id: str, cell_range: str, values: List[List[Any]]) -> Dict[str, Any]:
        sid = (spreadsheet_id or "").strip()
        if not sid or not cell_range:
            return {"ok": False, "error": "spreadsheet_id and cell_range are required"}
        url = f"https://sheets.googleapis.com/v4/spreadsheets/{urllib.parse.quote(sid)}/values/{urllib.parse.quote(cell_range)}:append"
        return self._request("POST", url, params={"valueInputOption": "USER_ENTERED"}, json_body={"values": values})

    # ---------- Google Docs ----------
    def docs_read(self, document_id: str) -> Dict[str, Any]:
        did = (document_id or "").strip()
        if not did:
            return {"ok": False, "error": "document_id is required"}
        res = self._request("GET", f"https://docs.googleapis.com/v1/documents/{urllib.parse.quote(did)}")
        if not res["ok"]:
            return res
        doc = res["data"] or {}
        chunks: List[str] = []
        for elem in (doc.get("body") or {}).get("content", []):
            para = elem.get("paragraph") or {}
            for pe in para.get("elements", []):
                tr = (pe.get("textRun") or {}).get("content")
                if tr:
                    chunks.append(tr)
        return {"ok": True, "title": doc.get("title", ""), "text": "".join(chunks)}

    def docs_create(self, title: str) -> Dict[str, Any]:
        t = (title or "").strip()
        if not t:
            return {"ok": False, "error": "title is required"}
        return self._request("POST", "https://docs.googleapis.com/v1/documents", json_body={"title": t})

    def docs_append(self, document_id: str, text: str) -> Dict[str, Any]:
        did = (document_id or "").strip()
        if not did or not text:
            return {"ok": False, "error": "document_id and text are required"}
        body = {
            "requests": [
                {"insertText": {"endOfSegmentLocation": {}, "text": str(text)}},
            ]
        }
        return self._request("POST", f"https://docs.googleapis.com/v1/documents/{urllib.parse.quote(did)}:batchUpdate", json_body=body)

    # ---------- Google Calendar ----------
    def calendar_list(self, calendar_id: str = "primary", max_results: int = 10) -> Dict[str, Any]:
        url = f"https://www.googleapis.com/calendar/v3/calendars/{urllib.parse.quote(calendar_id)}/events"
        res = self._request(
            "GET",
            url,
            params={
                "maxResults": max(1, min(50, int(max_results))),
                "singleEvents": "true",
                "orderBy": "startTime",
                "timeMin": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            },
        )
        if not res["ok"]:
            return res
        return {"ok": True, "events": (res["data"] or {}).get("items", [])}

    def calendar_create(self, summary: str, start_iso: str, end_iso: str, calendar_id: str = "primary") -> Dict[str, Any]:
        if not (summary and start_iso and end_iso):
            return {"ok": False, "error": "summary, start_iso, and end_iso are required"}
        url = f"https://www.googleapis.com/calendar/v3/calendars/{urllib.parse.quote(calendar_id)}/events"
        body = {"summary": summary, "start": {"dateTime": start_iso}, "end": {"dateTime": end_iso}}
        return self._request("POST", url, json_body=body)

    def calendar_cancel(self, event_id: str, calendar_id: str = "primary") -> Dict[str, Any]:
        eid = (event_id or "").strip()
        if not eid:
            return {"ok": False, "error": "event_id is required"}
        url = f"https://www.googleapis.com/calendar/v3/calendars/{urllib.parse.quote(calendar_id)}/events/{urllib.parse.quote(eid)}"
        return self._request("DELETE", url)

    # ---------- Gmail ----------
    def gmail_list(self, query: str = "is:unread", max_results: int = 10) -> Dict[str, Any]:
        res = self._request(
            "GET",
            "https://gmail.googleapis.com/gmail/v1/users/me/messages",
            params={"q": query, "maxResults": max(1, min(30, int(max_results)))},
        )
        if not res["ok"]:
            return res
        return {"ok": True, "messages": (res["data"] or {}).get("messages", [])}

    def gmail_read(self, message_id: str) -> Dict[str, Any]:
        mid = (message_id or "").strip()
        if not mid:
            return {"ok": False, "error": "message_id is required"}
        return self._request("GET", f"https://gmail.googleapis.com/gmail/v1/users/me/messages/{urllib.parse.quote(mid)}", params={"format": "full"})

    def gmail_send(self, to: str, subject: str, body: str) -> Dict[str, Any]:
        if not (to and subject):
            return {"ok": False, "error": "to and subject are required"}
        msg = MIMEText(str(body or ""), _charset="utf-8")
        msg["to"] = to
        msg["subject"] = subject
        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")
        return self._request("POST", "https://gmail.googleapis.com/gmail/v1/users/me/messages/send", json_body={"raw": raw})

    def gmail_trash(self, message_id: str) -> Dict[str, Any]:
        mid = (message_id or "").strip()
        if not mid:
            return {"ok": False, "error": "message_id is required"}
        return self._request("POST", f"https://gmail.googleapis.com/gmail/v1/users/me/messages/{urllib.parse.quote(mid)}/trash")

    def execute(self, action: str, args: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Dispatch a schema-validated action name to the matching Google REST method."""
        act = (action or "").strip().lower()
        p = dict(args or {})
        if act == "status":
            return self.status()
        if act == "drive_list":
            return self.drive_list(int(p.get("page_size") or 15))
        if act == "drive_search":
            return self.drive_search(str(p.get("query") or ""), int(p.get("page_size") or 10))
        if act == "drive_create_folder":
            return self.drive_create_folder(str(p.get("title") or p.get("name") or ""), str(p.get("parent_id") or ""))
        if act == "drive_delete":
            return self.drive_delete(str(p.get("id") or ""))
        if act == "sheets_read":
            return self.sheets_read(str(p.get("id") or ""), str(p.get("range") or "Sheet1!A1:Z50"))
        if act == "sheets_update":
            return self.sheets_update(str(p.get("id") or ""), str(p.get("range") or "Sheet1!A1"), p.get("values") or [])
        if act == "sheets_append":
            return self.sheets_append(str(p.get("id") or ""), str(p.get("range") or "Sheet1!A1"), p.get("values") or [])
        if act == "docs_read":
            return self.docs_read(str(p.get("id") or ""))
        if act == "docs_create":
            return self.docs_create(str(p.get("title") or ""))
        if act == "docs_append":
            return self.docs_append(str(p.get("id") or ""), str(p.get("text") or ""))
        if act == "calendar_list":
            return self.calendar_list(max_results=int(p.get("page_size") or 10))
        if act == "calendar_create":
            return self.calendar_create(str(p.get("title") or ""), str(p.get("start_iso") or ""), str(p.get("end_iso") or ""))
        if act == "calendar_cancel":
            return self.calendar_cancel(str(p.get("id") or ""))
        if act == "gmail_list":
            return self.gmail_list(str(p.get("query") or "is:unread"), int(p.get("page_size") or 10))
        if act == "gmail_read":
            return self.gmail_read(str(p.get("id") or ""))
        if act == "gmail_send":
            return self.gmail_send(str(p.get("to") or ""), str(p.get("subject") or ""), str(p.get("text") or ""))
        if act == "gmail_trash":
            return self.gmail_trash(str(p.get("id") or ""))
        return {"ok": False, "error": f"Unsupported Google action: {act}"}
