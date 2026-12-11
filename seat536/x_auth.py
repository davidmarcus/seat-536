"""Get an X account's OAuth 1.0a access token for seat536/social.py (run once per account).

    X_API_KEY=... X_API_SECRET=... python -m seat536.x_auth

Open the printed link while signed in to the persona's X account (e.g. @pragmatist536),
approve the app, type the PIN here, and store the two printed values as GitHub secrets
X_<PERSONA>_ACCESS_TOKEN and X_<PERSONA>_ACCESS_SECRET in the `x-api` environment.
The tokens don't expire; revoke them under the account's Connected apps settings.
"""
from __future__ import annotations

import os
import urllib.parse
import urllib.request

from .social import oauth_header

BASE = "https://api.x.com/oauth"


def _call(url: str, consumer, token=None, extra=None) -> dict:
    req = urllib.request.Request(url, data=b"", method="POST",
                                 headers={"Authorization": oauth_header("POST", url, consumer, token, extra)})
    with urllib.request.urlopen(req, timeout=30) as r:
        return dict(urllib.parse.parse_qsl(r.read().decode()))


def main() -> None:
    consumer = (os.environ["X_API_KEY"], os.environ["X_API_SECRET"])
    req = _call(f"{BASE}/request_token", consumer, extra={"oauth_callback": "oob"})
    print("Open this link while signed in to the persona's X account and approve:")
    print(f"  {BASE}/authorize?oauth_token={req['oauth_token']}")
    pin = input("PIN: ").strip()
    acc = _call(f"{BASE}/access_token", consumer, (req["oauth_token"], req["oauth_token_secret"]),
                extra={"oauth_verifier": pin})
    print(f"Account: @{acc.get('screen_name')}")
    print(f"ACCESS_TOKEN  = {acc['oauth_token']}")
    print(f"ACCESS_SECRET = {acc['oauth_token_secret']}")


if __name__ == "__main__":
    main()
