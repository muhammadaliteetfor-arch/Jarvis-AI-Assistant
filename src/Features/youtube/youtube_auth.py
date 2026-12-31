"""Secure OAuth 2.0 authentication handler for the YouTube Data & Analytics APIs.

Credentials (`client_secrets.json` and `token.json`) are loaded from disk only,
never hardcoded, never logged, and excluded from version control via `.gitignore`.
Google API libraries are imported lazily so JARVIS and offline CI tests keep
working even when optional YouTube dependencies are not installed.
"""
from __future__ import annotations

import json
import logging
import os
import stat
import threading
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

try:
    from core.privacy import redact_secrets
except Exception:  # pragma: no cover - fallback when imported standalone
    def redact_secrets(text: str) -> str:
        return str(text)

logger = logging.getLogger(__name__)

# Minimal scopes required for uploading, analytics, and comment moderation.
DEFAULT_SCOPES: Tuple[str, ...] = (
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.force-ssl",
    "https://www.googleapis.com/auth/yt-analytics.readonly",
)

DEFAULT_CLIENT_SECRETS_PATH = os.path.join("credentials", "client_secrets.json")
DEFAULT_TOKEN_PATH = os.path.join("credentials", "token.json")


class YouTubeAuthError(RuntimeError):
    """Raised when YouTube OAuth credentials or client initialization fail."""


def _restrict_file_permissions(path: str) -> None:
    """Best-effort owner-only permissions for credential/token files."""
    try:
        if os.name == "posix" and os.path.exists(path):
            os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        pass


def _safe_error_message(exc: Exception) -> str:
    return redact_secrets(f"{type(exc).__name__}: {exc}")


class YouTubeAuthManager:
    """Thread-safe OAuth 2.0 manager for YouTube Data v3 and Analytics v2 services."""

    def __init__(
        self,
        client_secrets_path: Optional[str] = None,
        token_path: Optional[str] = None,
        scopes: Optional[Sequence[str]] = None,
        base_dir: Optional[str] = None,
        service_builder: Optional[Callable[..., Any]] = None,
    ) -> None:
        root = os.path.abspath(base_dir or os.getcwd())
        self.base_dir = root
        self.client_secrets_path = self._resolve_path(
            client_secrets_path or os.getenv("YOUTUBE_CLIENT_SECRETS", DEFAULT_CLIENT_SECRETS_PATH)
        )
        self.token_path = self._resolve_path(
            token_path or os.getenv("YOUTUBE_TOKEN_PATH", DEFAULT_TOKEN_PATH)
        )
        self.scopes: Tuple[str, ...] = tuple(scopes or DEFAULT_SCOPES)
        self._service_builder = service_builder
        self._lock = threading.RLock()
        self._credentials: Any = None
        self._youtube_service: Any = None
        self._analytics_service: Any = None

    def _resolve_path(self, raw_path: str) -> str:
        expanded = os.path.expanduser(str(raw_path).strip())
        if os.path.isabs(expanded):
            return os.path.abspath(expanded)
        return os.path.abspath(os.path.join(self.base_dir, expanded))

    def status(self) -> Dict[str, Any]:
        """Return non-sensitive authentication status metadata."""
        return {
            "client_secrets_exists": os.path.isfile(self.client_secrets_path),
            "token_exists": os.path.isfile(self.token_path),
            "client_secrets_path": self.client_secrets_path,
            "token_path": self.token_path,
            "scopes": list(self.scopes),
            "authenticated": self._credentials is not None,
        }

    def validate_client_secrets(self) -> Dict[str, Any]:
        """Validate `client_secrets.json` structure without exposing secrets."""
        if not os.path.isfile(self.client_secrets_path):
            raise YouTubeAuthError(
                f"YouTube client_secrets.json not found at {self.client_secrets_path}. "
                "Download OAuth 2.0 Desktop App credentials from Google Cloud Console."
            )
        try:
            with open(self.client_secrets_path, "r", encoding="utf-8") as fh:
                payload = json.load(fh)
        except Exception as exc:
            raise YouTubeAuthError(
                f"Invalid client_secrets.json: {_safe_error_message(exc)}"
            ) from exc

        if not isinstance(payload, dict) or not any(
            isinstance(payload.get(key), dict) for key in ("installed", "web")
        ):
            raise YouTubeAuthError(
                "client_secrets.json must contain an 'installed' or 'web' OAuth client object."
            )
        return {"ok": True, "type": "installed" if "installed" in payload else "web"}

    def _load_google_modules(self) -> Tuple[Any, Any, Any, Any]:
        try:
            from google.auth.transport.requests import Request
            from google.oauth2.credentials import Credentials
            from google_auth_oauthlib.flow import InstalledAppFlow
            from googleapiclient.discovery import build
        except ImportError as exc:
            raise YouTubeAuthError(
                "Missing YouTube dependencies. Install: "
                "pip install google-api-python-client google-auth-httplib2 google-auth-oauthlib"
            ) from exc
        return Request, Credentials, InstalledAppFlow, build

    def _save_token(self, creds: Any) -> None:
        token_dir = os.path.dirname(self.token_path)
        if token_dir:
            os.makedirs(token_dir, exist_ok=True)
        tmp_path = f"{self.token_path}.tmp"
        token_json = creds.to_json()
        with open(tmp_path, "w", encoding="utf-8") as fh:
            fh.write(token_json)
        os.replace(tmp_path, self.token_path)
        _restrict_file_permissions(self.token_path)

    def authenticate(self, interactive: bool = False) -> Any:
        """Load, refresh, or (if interactive=True) obtain OAuth 2.0 credentials."""
        with self._lock:
            if self._credentials is not None and getattr(self._credentials, "valid", False):
                return self._credentials

            Request, Credentials, InstalledAppFlow, _ = self._load_google_modules()
            creds: Any = None

            if os.path.isfile(self.token_path):
                try:
                    creds = Credentials.from_authorized_user_file(
                        self.token_path, list(self.scopes)
                    )
                except Exception as exc:
                    logger.warning(
                        "Failed to load YouTube token file (%s); re-auth required.",
                        _safe_error_message(exc),
                    )
                    creds = None

            if creds is not None and getattr(creds, "valid", False):
                self._credentials = creds
                return creds

            if creds is not None and getattr(creds, "expired", False) and getattr(
                creds, "refresh_token", None
            ):
                try:
                    creds.refresh(Request())
                    self._save_token(creds)
                    self._credentials = creds
                    return creds
                except Exception as exc:
                    logger.warning(
                        "YouTube token refresh failed: %s", _safe_error_message(exc)
                    )
                    if not interactive:
                        raise YouTubeAuthError(
                            f"YouTube token expired and refresh failed: {_safe_error_message(exc)}"
                        ) from exc

            if not interactive:
                raise YouTubeAuthError(
                    "YouTube account is not authenticated yet. "
                    "Run interactive OAuth setup with client_secrets.json first."
                )

            self.validate_client_secrets()
            try:
                flow = InstalledAppFlow.from_client_secrets_file(
                    self.client_secrets_path, list(self.scopes)
                )
                creds = flow.run_local_server(port=0, open_browser=True)
                self._save_token(creds)
                self._credentials = creds
                return creds
            except Exception as exc:
                raise YouTubeAuthError(
                    f"YouTube OAuth flow failed: {_safe_error_message(exc)}"
                ) from exc

    def get_youtube_service(self, interactive: bool = False) -> Any:
        """Return an authenticated YouTube Data API v3 client."""
        with self._lock:
            if self._youtube_service is not None:
                return self._youtube_service
            if self._service_builder is not None:
                self._youtube_service = self._service_builder("youtube", "v3")
                return self._youtube_service
            creds = self.authenticate(interactive=interactive)
            _, _, _, build = self._load_google_modules()
            self._youtube_service = build(
                "youtube", "v3", credentials=creds, cache_discovery=False
            )
            return self._youtube_service

    def get_analytics_service(self, interactive: bool = False) -> Any:
        """Return an authenticated YouTube Analytics API v2 client."""
        with self._lock:
            if self._analytics_service is not None:
                return self._analytics_service
            if self._service_builder is not None:
                self._analytics_service = self._service_builder("youtubeAnalytics", "v2")
                return self._analytics_service
            creds = self.authenticate(interactive=interactive)
            _, _, _, build = self._load_google_modules()
            self._analytics_service = build(
                "youtubeAnalytics", "v2", credentials=creds, cache_discovery=False
            )
            return self._analytics_service

    def revoke_local_token(self) -> bool:
        """Remove cached local token and clear in-memory API clients."""
        with self._lock:
            self._credentials = None
            self._youtube_service = None
            self._analytics_service = None
            if os.path.isfile(self.token_path):
                try:
                    os.remove(self.token_path)
                    return True
                except OSError:
                    return False
            return False
