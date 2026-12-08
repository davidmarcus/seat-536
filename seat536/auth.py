"""Create the Claude API client without any stored secret.

In GitHub Actions, the client uses Workload Identity Federation: it asks GitHub for a
short-lived OIDC token that says "this is the Analyze job of davidmarcus/seat-536 on
main", and Anthropic swaps it for an access token only if it matches the federation
rule set up in the Claude Console. A fresh GitHub token is fetched on every exchange,
so long runs keep working after GitHub's ~5-minute token expiry.

Locally, the client uses `ant auth login` (or ANTHROPIC_API_KEY if you set one).
"""
from __future__ import annotations

import json
import os
import urllib.request

import anthropic
from anthropic.lib.credentials import WorkloadIdentityCredentials

AUDIENCE = "https://api.anthropic.com"
FEDERATION_VARS = ("ANTHROPIC_FEDERATION_RULE_ID", "ANTHROPIC_ORGANIZATION_ID")


def github_oidc_token() -> str:
    """Fetch a fresh GitHub Actions OIDC token for the Anthropic audience."""
    url = os.environ["ACTIONS_ID_TOKEN_REQUEST_URL"] + "&audience=" + AUDIENCE
    req = urllib.request.Request(
        url, headers={"Authorization": "Bearer " + os.environ["ACTIONS_ID_TOKEN_REQUEST_TOKEN"]}
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)["value"]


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
