"""Run only after approval, to authorize the user's own Google OAuth desktop app.

Writes credentials to a gitignored local file. Never paste credentials into chat.
"""
import argparse
import base64
import hashlib
import http.server
import json
import secrets
import urllib.parse
import urllib.request
from .run import save_private

SCOPES = "https://www.googleapis.com/auth/drive.readonly https://www.googleapis.com/auth/drive.appdata"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--client", required=True, help="Private desktop OAuth client JSON downloaded from Google")
    parser.add_argument("--output", default=".private/google-oauth.json")
    args = parser.parse_args()
    with open(args.client, encoding="utf-8") as stream:
        client = json.load(stream)["installed"]
    nonce, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    result = {}

    class Callback(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args): pass
        def do_GET(self):
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            if not secrets.compare_digest(query.get("state", [""])[0], nonce) or "code" not in query:
                self.send_response(400)
                self.end_headers()
                self.wfile.write(b"Authorization rejected.")
                return
            result["code"] = query["code"][0]
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"Authorization received. You can close this tab.")

    server = http.server.HTTPServer(("127.0.0.1", 0), Callback)
    redirect = f"http://127.0.0.1:{server.server_port}"
    auth = {"client_id": client["client_id"], "redirect_uri": redirect, "response_type": "code", "scope": SCOPES,
            "access_type": "offline", "prompt": "consent", "state": nonce, "code_challenge": challenge, "code_challenge_method": "S256"}
    print("Open this Google authorization URL in your browser:")
    print("https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode(auth))
    server.timeout = 300
    try:
        server.handle_request()
    finally:
        server.server_close()
    if "code" not in result:
        raise SystemExit("Authorization timed out or was rejected; no credentials saved.")
    payload = urllib.parse.urlencode({"client_id": client["client_id"], "client_secret": client["client_secret"], "code": result["code"],
                                      "code_verifier": verifier, "redirect_uri": redirect, "grant_type": "authorization_code"}).encode()
    try:
        with urllib.request.urlopen("https://oauth2.googleapis.com/token", data=payload, timeout=30) as response:
            tokens = json.load(response)
        if "refresh_token" not in tokens:
            raise ValueError()
        save_private(args.output, {"client_id": client["client_id"], "client_secret": client["client_secret"], "refresh_token": tokens["refresh_token"]})
    except Exception:
        raise SystemExit("Token exchange failed; sensitive details suppressed.") from None
    print("Credentials saved privately. Add the file contents to the GOOGLE_OAUTH_JSON GitHub secret; do not commit or share them.")


if __name__ == "__main__": main()
