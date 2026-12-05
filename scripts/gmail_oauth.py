"""One-time helper: get a Gmail API refresh token (scope gmail.send) for GMAIL_REFRESH_TOKEN.

Usage:  python scripts/gmail_oauth.py <client_id> <client_secret>
Opens a browser for Google sign-in, catches the redirect on 127.0.0.1, then prints the token.
"""

import base64
import hashlib
import http.server
import secrets
import sys
import urllib.parse
import webbrowser

import httpx

SCOPE = "https://www.googleapis.com/auth/gmail.send"


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    client_id, client_secret = sys.argv[1], sys.argv[2]
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(16)
    result: dict[str, str] = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            query = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(self.path).query))
            if "code" not in query and "error" not in query:
                self.send_response(404)
                self.end_headers()
                return
            result.update(query)
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"Done. You can close this tab and return to the terminal.")

        def log_message(self, *args: object) -> None:
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    redirect_uri = f"http://127.0.0.1:{server.server_port}"
    url = "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode({
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": SCOPE,
        "access_type": "offline",
        "prompt": "consent",
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    })
    print("Opening browser. If it doesn't open, visit:\n" + url)
    webbrowser.open(url)
    while not result:
        server.handle_request()

    if result.get("state") != state:
        sys.exit("State mismatch; aborting.")
    if "error" in result:
        sys.exit(f"Google returned error: {result['error']}")

    response = httpx.post("https://oauth2.googleapis.com/token", data={
        "client_id": client_id,
        "client_secret": client_secret,
        "code": result["code"],
        "code_verifier": verifier,
        "grant_type": "authorization_code",
        "redirect_uri": redirect_uri,
    })
    body = response.json()
    if "refresh_token" not in body:
        sys.exit(f"No refresh token returned: {body}")
    print("\nAdd this to .env and Render (keep it secret):\nGMAIL_REFRESH_TOKEN=" + body["refresh_token"])


if __name__ == "__main__":
    main()
