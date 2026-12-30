"""One-time Google Drive OAuth2 setup helper (uses your Web application OAuth Client).

Usage:
  1. In Google Cloud Console -> APIs & Services:
     - Enable "Google Drive API"
     - Publish your OAuth Consent Screen ("In production") so the refresh token never expires every 7 days
     - Create ONE OAuth Client ID -> Application type: "Web application"
       Authorized redirect URIs:
         - https://inventory-manager-ebon-pi.vercel.app/api/auth/google/callback
         - http://127.0.0.1:8000/api/auth/google/callback
  2. Run:
     .venv\\Scripts\\python.exe scripts\\setup_gdrive_oauth.py
  3. Paste Client ID & Client Secret, approve in your browser, and copy the printed env vars
     into `.env` and Vercel Environment Variables.
"""
from __future__ import annotations

import http.server
import secrets
import urllib.parse
import webbrowser
from typing import Any

import requests

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
DRIVE_FILES_URL = "https://www.googleapis.com/drive/v3/files"
SCOPE = "https://www.googleapis.com/auth/drive.file"


def _capture_auth_code(port: int, expected_state: str) -> str:
    captured: dict[str, str] = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path != "/api/auth/google/callback":
                self.send_response(404)
                self.end_headers()
                return
            qs = urllib.parse.parse_qs(parsed.query)
            if qs.get("state", [""])[0] != expected_state:
                self.send_response(400)
                self.end_headers()
                self.wfile.write(b"Invalid state parameter.")
                return
            if "error" in qs:
                captured["error"] = qs["error"][0]
                self.send_response(400)
                self.end_headers()
                self.wfile.write(f"OAuth error: {captured['error']}".encode())
                return
            captured["code"] = qs.get("code", [""])[0]
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<h2>Google Drive connected! You can close this tab and return to the terminal.</h2>")

        def log_message(self, _fmt: str, *_args: Any) -> None:
            return

    server = http.server.HTTPServer(("127.0.0.1", port), Handler)
    while "code" not in captured and "error" not in captured:
        server.handle_request()
    server.server_close()
    if "error" in captured:
        raise RuntimeError(f"OAuth failed: {captured['error']}")
    if not captured.get("code"):
        raise RuntimeError("No authorization code received.")
    return captured["code"]


def main() -> None:
    print("=== Inventory Manager — Google Drive OAuth Setup (drive.file scope) ===")
    client_id = input("Google OAuth Client ID: ").strip()
    client_secret = input("Google OAuth Client Secret: ").strip()
    folder_name = input("Root Drive folder name [inventory-manager]: ").strip() or "inventory-manager"
    if not client_id or not client_secret:
        raise SystemExit("Client ID and Client Secret are required.")

    port = 8000
    redirect_uri = f"http://127.0.0.1:{port}/api/auth/google/callback"
    state = secrets.token_urlsafe(16)
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": SCOPE,
        "access_type": "offline",
        "prompt": "consent",
        "state": state,
    }
    url = f"{AUTH_URL}?{urllib.parse.urlencode(params)}"
    print(f"\nOpening browser for authorization...\nIf it does not open, visit:\n{url}\n")
    webbrowser.open(url)
    code = _capture_auth_code(port, state)

    tok_resp = requests.post(
        TOKEN_URL,
        data={
            "client_id": client_id,
            "client_secret": client_secret,
            "code": code,
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        },
        timeout=20,
    )
    tok_resp.raise_for_status()
    tok_data = tok_resp.json()
    refresh_token = tok_data.get("refresh_token", "")
    access_token = tok_data.get("access_token", "")
    if not refresh_token:
        raise SystemExit("Did not receive refresh_token. Try revoking app access in your Google account and re-running.")

    # Ensure root folder exists inside Drive (offer to trash & recreate if found)
    headers = {"Authorization": f"Bearer {access_token}"}
    escaped_name = folder_name.replace("\\", "\\\\").replace("'", "\\'")
    q = f"name = '{escaped_name}' and mimeType = 'application/vnd.google-apps.folder' and trashed = false"
    found = requests.get(DRIVE_FILES_URL, params={"q": q, "fields": "files(id,name)"}, headers=headers, timeout=20).json().get("files", [])
    recreate = True
    if found:
        ans = input(
            f"\nFound {len(found)} existing folder(s) named '{folder_name}' in Drive.\n"
            "Move old folder(s) to Drive Trash and create a fresh one? [y/N]: "
        ).strip().lower()
        if ans in ("y", "yes"):
            for old in found:
                tr = requests.patch(
                    f"{DRIVE_FILES_URL}/{old['id']}",
                    headers={**headers, "Content-Type": "application/json"},
                    json={"trashed": True},
                    timeout=20,
                )
                tr.raise_for_status()
            print("Old folder(s) moved to Drive Trash.")
        else:
            folder_id = found[0]["id"]
            recreate = False
    if recreate:
        created = requests.post(
            DRIVE_FILES_URL,
            params={"fields": "id"},
            headers={**headers, "Content-Type": "application/json"},
            json={"name": folder_name, "mimeType": "application/vnd.google-apps.folder"},
            timeout=20,
        )
        created.raise_for_status()
        folder_id = created.json()["id"]

    print("\nSUCCESS! Copy these lines into your .env and Vercel Environment Variables:\n")
    print("STORAGE_MODE=gdrive")
    print(f"GDRIVE_CLIENT_ID={client_id}")
    print(f"GDRIVE_CLIENT_SECRET={client_secret}")
    print(f"GDRIVE_WEB_CLIENT_ID={client_id}")
    print(f"GDRIVE_WEB_CLIENT_SECRET={client_secret}")
    print(f"GDRIVE_REFRESH_TOKEN={refresh_token}")
    print(f"GDRIVE_ROOT_FOLDER_ID={folder_id}")
    print(f"GDRIVE_ROOT_FOLDER_NAME={folder_name}")
    print("\nReminder: Publish your OAuth Consent Screen to 'In production' so this token never expires every 7 days.")


if __name__ == "__main__":
    main()
