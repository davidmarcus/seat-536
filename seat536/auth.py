"""Create the Claude API client without any stored secret.

In GitHub Actions, the client uses Workload Identity Federation: it asks GitHub for a
short-lived OIDC token that says "this is the Analyze job of davidmarcus/seat-536 on
main", and Anthropic swaps it for an access token only if it matches the federation
rule set up in the Claude Console. A fresh GitHub token is fetched on every exchange,
so long runs keep working after GitHub's ~5-minute token expiry.

Locally, the client uses `ant auth login` (or ANTHROPIC_API_KEY if you set one).
"""
from __future__ import annotations

import base64
import json
import os
import sys
import time
import urllib.error
import urllib.request

import anthropic
from anthropic.lib.credentials import WorkloadIdentityCredentials

AUDIENCE = "https://api.anthropic.com"
FEDERATION_VARS = ("ANTHROPIC_FEDERATION_RULE_ID", "ANTHROPIC_ORGANIZATION_ID")
# Identity claims that are safe to print, to debug a rule that doesn't match.
LOGGED_CLAIMS = ("sub", "aud", "ref", "event_name", "environment", "job_workflow_ref",
                 "repository", "repository_owner", "repository_owner_id")
_logged = False


def token_claims(jwt: str) -> dict:
    """Decode the JWT payload without verifying it (for logging only)."""
    payload = jwt.split(".")[1]
    payload += "=" * (-len(payload) % 4)
    return json.loads(base64.urlsafe_b64decode(payload))


def log_claims_once(jwt: str) -> None:
    global _logged
    if _logged:
        return
    _logged = True
    claims = token_claims(jwt)
    shown = {k: claims.get(k) for k in LOGGED_CLAIMS}
    print("GitHub OIDC claims presented to Anthropic:", json.dumps(shown), file=sys.stderr)


def github_oidc_token() -> str:
    """Fetch a fresh GitHub Actions OIDC token for the Anthropic audience."""
    url = os.environ["ACTIONS_ID_TOKEN_REQUEST_URL"] + "&audience=" + AUDIENCE
    req = urllib.request.Request(
        url, headers={"Authorization": "Bearer " + os.environ["ACTIONS_ID_TOKEN_REQUEST_TOKEN"]}
    )
    # GitHub's token endpoint sometimes answers 503 for a moment; a long run refreshes the
    # token many times, so one blip must not end it.
    for attempt in range(6):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                jwt = json.load(r)["value"]
            break
        except (urllib.error.URLError, TimeoutError):
            if attempt == 5:
                raise
            time.sleep(5 * 2 ** attempt)
    try:
        log_claims_once(jwt)
    except Exception:  # never let logging break auth
        pass
    return jwt


def in_github_actions_with_federation() -> bool:
    return bool(os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL")) and all(
        os.environ.get(v) for v in FEDERATION_VARS
    )


def make_client() -> anthropic.Anthropic:
    if in_github_actions_with_federation():
        if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
            raise SystemExit("Refusing to run: a static API key is set alongside federation. Remove it.")
        creds = WorkloadIdentityCredentials(
            identity_token_provider=github_oidc_token,
            federation_rule_id=os.environ["ANTHROPIC_FEDERATION_RULE_ID"],
            organization_id=os.environ["ANTHROPIC_ORGANIZATION_ID"],
            service_account_id=os.environ.get("ANTHROPIC_SERVICE_ACCOUNT_ID") or None,
            workspace_id=os.environ.get("ANTHROPIC_WORKSPACE_ID") or None,
        )
        return anthropic.Anthropic(credentials=creds)
    if os.environ.get("GITHUB_ACTIONS"):
        raise SystemExit(
            "Federation is not configured for this job. Set the ANTHROPIC_FEDERATION_RULE_ID and "
            "ANTHROPIC_ORGANIZATION_ID variables on the claude-api environment, and give the job "
            "id-token: write. See README, 'Setup on GitHub'."
        )
    return anthropic.Anthropic()
