import io
import json

import pytest

from seat536 import auth

FED_ENV = {
    "GITHUB_ACTIONS": "true",
    "ACTIONS_ID_TOKEN_REQUEST_URL": "https://example.invalid/token?x=1",
    "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "req-token",
    "ANTHROPIC_FEDERATION_RULE_ID": "fdrl_test",
    "ANTHROPIC_ORGANIZATION_ID": "00000000-0000-0000-0000-000000000000",
}


@pytest.fixture
def clean_env(monkeypatch):
    for k in list(FED_ENV) + ["ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN",
                              "ANTHROPIC_SERVICE_ACCOUNT_ID", "ANTHROPIC_WORKSPACE_ID"]:
        monkeypatch.delenv(k, raising=False)
    return monkeypatch


def test_uses_federation_in_actions(clean_env):
    for k, v in FED_ENV.items():
        clean_env.setenv(k, v)
    client = auth.make_client()
    assert client.api_key is None and client.auth_token is None


def test_refuses_static_key_next_to_federation(clean_env):
    for k, v in FED_ENV.items():
        clean_env.setenv(k, v)
    clean_env.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    with pytest.raises(SystemExit):
        auth.make_client()


def test_refuses_to_run_in_actions_without_federation(clean_env):
    clean_env.setenv("GITHUB_ACTIONS", "true")
    with pytest.raises(SystemExit):
        auth.make_client()


def test_oidc_token_requests_anthropic_audience(clean_env):
    for k, v in FED_ENV.items():
        clean_env.setenv(k, v)
    seen = {}

    def fake_urlopen(req, timeout):
        seen["url"] = req.full_url
        seen["auth"] = req.get_header("Authorization")
        return io.BytesIO(json.dumps({"value": "jwt"}).encode())

    clean_env.setattr(auth.urllib.request, "urlopen", fake_urlopen)
    assert auth.github_oidc_token() == "jwt"
    assert seen["url"].endswith("&audience=https://api.anthropic.com")
    assert seen["auth"] == "Bearer req-token"


def test_token_claims_decodes_payload():
    import base64
    body = base64.urlsafe_b64encode(json.dumps({"sub": "repo:a/b:environment:x"}).encode()).decode().rstrip("=")
    assert auth.token_claims(f"h.{body}.s")["sub"] == "repo:a/b:environment:x"
