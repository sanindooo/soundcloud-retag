"""Spotify Authorization Code flow with a loopback redirect.

Client Credentials cannot read playlist tracks on apps created after Spotify's
Nov 2024 changes — it returns 403 and strips `tracks` from the playlist object.
Reading your own playlist needs a *user* token, which is what this provides.

The refresh token is cached, so the browser step happens once.
"""

import json
import secrets
import threading
import time
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import httpx

AUTHORIZE_URL = "https://accounts.spotify.com/authorize"
TOKEN_URL = "https://accounts.spotify.com/api/token"
SCOPES = (
    "playlist-read-private playlist-read-collaborative "
    "playlist-modify-private playlist-modify-public"
)

SUCCESS_PAGE = b"""<!doctype html><meta charset=utf-8>
<title>Authorised</title>
<body style="font-family:-apple-system,sans-serif;padding:3rem;text-align:center">
<h2>Authorised.</h2><p>You can close this tab and return to the terminal.</p>"""


class _CallbackHandler(BaseHTTPRequestHandler):
    received: dict[str, str] = {}

    def do_GET(self) -> None:  # noqa: N802 - required by BaseHTTPRequestHandler
        query = urllib.parse.urlparse(self.path).query
        _CallbackHandler.received = dict(urllib.parse.parse_qsl(query))
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(SUCCESS_PAGE)

    def log_message(self, *_args: object) -> None:
        """Silence the default stderr access log."""


class TokenStore:
    def __init__(self, cache_path: Path) -> None:
        self._path = cache_path
        self._data: dict = {}
        if cache_path.exists():
            try:
                self._data = json.loads(cache_path.read_text())
            except json.JSONDecodeError:
                self._data = {}

    @property
    def refresh_token(self) -> str:
        return self._data.get("refresh_token", "")

    @property
    def access_token(self) -> str:
        if time.time() < self._data.get("expires_at", 0) - 60:
            return self._data.get("access_token", "")
        return ""

    def save(self, payload: dict) -> None:
        self._data["access_token"] = payload["access_token"]
        self._data["expires_at"] = time.time() + payload.get("expires_in", 3600)
        if payload.get("refresh_token"):
            self._data["refresh_token"] = payload["refresh_token"]
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_text(json.dumps(self._data, indent=2))
        self._path.chmod(0o600)

    def invalidate_access(self) -> None:
        """Drop the access token but keep the refresh token, so we re-refresh not re-login."""
        self._data.pop("access_token", None)
        self._data["expires_at"] = 0
        if self._path.exists():
            self._path.write_text(json.dumps(self._data, indent=2))

    def clear(self) -> None:
        self._data = {}
        self._path.unlink(missing_ok=True)


def _redirect_parts(redirect_uri: str) -> tuple[str, int]:
    parsed = urllib.parse.urlparse(redirect_uri)
    return parsed.hostname or "127.0.0.1", parsed.port or 8888


def run_browser_flow(client_id: str, client_secret: str, redirect_uri: str, store: TokenStore) -> str:
    """Open the browser once, catch the callback locally, save the tokens."""
    host, port = _redirect_parts(redirect_uri)
    state = secrets.token_urlsafe(16)
    params = {
        "client_id": client_id,
        "response_type": "code",
        "redirect_uri": redirect_uri,
        "scope": SCOPES,
        "state": state,
        "show_dialog": "false",
    }
    authorize_url = f"{AUTHORIZE_URL}?{urllib.parse.urlencode(params)}"

    _CallbackHandler.received = {}
    try:
        server = HTTPServer((host, port), _CallbackHandler)
    except OSError as error:
        raise SystemExit(f"Could not listen on {host}:{port} — {error}") from error

    thread = threading.Thread(target=server.handle_request, daemon=True)
    thread.start()

    print(f"\nOpening your browser to authorise Spotify…\nIf it does not open:\n{authorize_url}\n")
    webbrowser.open(authorize_url)

    thread.join(timeout=300)
    server.server_close()
    received = _CallbackHandler.received

    if not received:
        raise SystemExit("Timed out waiting for the Spotify callback.")
    if received.get("error"):
        raise SystemExit(f"Spotify denied authorisation: {received['error']}")
    if received.get("state") != state:
        raise SystemExit("State mismatch on the callback — aborting.")

    response = httpx.post(
        TOKEN_URL,
        data={
            "grant_type": "authorization_code",
            "code": received["code"],
            "redirect_uri": redirect_uri,
        },
        auth=(client_id, client_secret),
        timeout=30.0,
    )
    if response.status_code != 200:
        raise SystemExit(f"Token exchange failed ({response.status_code}): {response.text[:300]}")
    store.save(response.json())
    return store.access_token


def refresh(client_id: str, client_secret: str, store: TokenStore) -> str:
    response = httpx.post(
        TOKEN_URL,
        data={"grant_type": "refresh_token", "refresh_token": store.refresh_token},
        auth=(client_id, client_secret),
        timeout=30.0,
    )
    if response.status_code != 200:
        store.clear()
        return ""
    store.save(response.json())
    return store.access_token


def get_user_token(
    client_id: str,
    client_secret: str,
    redirect_uri: str,
    cache_path: Path,
    force: bool = False,
    reauthenticate: bool = False,
) -> str:
    store = TokenStore(cache_path)
    if force:
        store.clear()
    elif reauthenticate:
        store.invalidate_access()
        if store.refresh_token:
            token = refresh(client_id, client_secret, store)
            if token:
                return token
    else:
        if store.access_token:
            return store.access_token
        if store.refresh_token:
            token = refresh(client_id, client_secret, store)
            if token:
                return token
    return run_browser_flow(client_id, client_secret, redirect_uri, store)
