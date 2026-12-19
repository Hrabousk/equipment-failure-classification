"""Gmail delivery and one-time desktop OAuth authorization (standard library)."""
import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from email import policy
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request, urlopen

TOKEN_URL = "https://oauth2.googleapis.com/token"
STORE = Path(os.getenv("GMAIL_CONFIG_DIR", "/run/pdm-gmail"))
TOKEN = STORE / "token.json"


class GmailError(RuntimeError):
    def __init__(self, host, status, reason='unknown'):
        self.reason = reason
        super().__init__(f'Google {host}: HTTP {status} ({reason})')


def post(url, data, headers=None):
    try:
        with urlopen(Request(url, data=data, headers=headers or {}), timeout=15) as response:
            return json.load(response)
    except HTTPError as exc:
        reason = 'unknown'
        try:
            value = json.loads(exc.read()).get('error')
            if value in ('invalid_grant', 'invalid_client', 'unauthorized_client', 'access_denied', 'temporarily_unavailable'):
                reason = value
        except (ValueError, TypeError):
            pass
        raise GmailError(urlsplit(url).hostname, exc.code, reason) from None


def exchange(fields):
    return post(TOKEN_URL, urlencode(fields).encode())


def send(message):
    credentials = json.loads(TOKEN.read_text(encoding="utf-8"))
    token = exchange({**credentials, "grant_type": "refresh_token"})["access_token"]
    raw = base64.urlsafe_b64encode(message.as_bytes(policy=policy.SMTP)).decode()
    result = post("https://gmail.googleapis.com/gmail/v1/users/me/messages/send",
                  json.dumps({"raw": raw}).encode(),
                  {"Authorization": "Bearer " + token, "Content-Type": "application/json"})
    if not result.get("id"):
        raise RuntimeError("Google did not return a message ID")


def authorize():
    client = json.loads((STORE / "client.json").read_text(encoding="utf-8-sig"))["installed"]
    redirect = "http://127.0.0.1:8765/"
    state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    query = urlencode(dict(client_id=client["client_id"], redirect_uri=redirect, response_type="code",
                           scope="https://www.googleapis.com/auth/gmail.send", access_type="offline",
                           prompt="select_account consent", login_hint=os.getenv('SMTP_FROM', ''),
                           state=state, code_challenge=challenge, code_challenge_method="S256"))
    codes = []

    class Callback(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass  # Callback URLs contain short-lived authorization codes.

        def do_GET(self):
            url = urlsplit(self.path)
            params = parse_qs(url.query)
            if url.path != "/" or not hmac.compare_digest(params.get("state", [""])[0], state):
                self.send_error(400)
                return
            code = params.get("code", [""])[0]
            if not code:
                self.send_error(400, 'Google authorization was declined.')
                return
            if not codes:
                fields = {key: client[key] for key in ("client_id", "client_secret")}
                try:
                    response = exchange({**fields, "code": code, "code_verifier": verifier,
                                         "redirect_uri": redirect, "grant_type": "authorization_code"})
                    fields['refresh_token'] = response['refresh_token']
                    tmp = TOKEN.with_suffix('.tmp')
                    tmp.write_text(json.dumps(fields), encoding='utf-8')
                    tmp.replace(TOKEN)
                except (OSError, ValueError, RuntimeError, KeyError):
                    self.send_error(502, 'Could not save Gmail authorization. Please reconnect.')
                    return
                codes.append(True)
            # Return to the application only after Google accepted the code and the token is saved.
            self.send_response(303)
            self.send_header('Location', os.getenv('GMAIL_SUCCESS_URL', 'http://localhost:8000/#login'))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()

    with HTTPServer(("0.0.0.0", 8765), Callback) as server:
        server.timeout = 1
        print("Open this URL on the computer running Docker:\nhttps://accounts.google.com/o/oauth2/v2/auth?" + query, flush=True)
        deadline = time.monotonic() + 600
        while not codes and time.monotonic() < deadline:
            server.handle_request()
    if not codes or not codes[0]:
        raise SystemExit("Authorization expired or was declined.")
    print("Gmail authorization saved.")


if __name__ == "__main__":
    authorize()
