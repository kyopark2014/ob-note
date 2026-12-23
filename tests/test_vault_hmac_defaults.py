"""Shared-HMAC identification is closed by default (secure-by-default)."""

from __future__ import annotations

import base64
import importlib.util
import os
import sys
import time

import pytest

from application import vault_agent_auth
from application.api import routes_auth

_MCP = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "MCP")


def _load(name, subdir):
    spec = importlib.util.spec_from_file_location(
        f"{name}_{subdir}", os.path.join(_MCP, subdir, "vault_client.py")
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _Req:
    def __init__(self, auth):
        self.headers = {"authorization": auth}
        self.cookies = {}


@pytest.fixture
def hmac_request(monkeypatch):
    monkeypatch.setenv("VAULT_AGENT_TOKEN", "shared-secret")
    vault_agent_auth.reset_vault_agent_token_cache()
    yield _Req(f"VaultAgent {vault_agent_auth.sign_vault_agent('victim@x.com')}")
    vault_agent_auth.reset_vault_agent_token_cache()


def _cognito_configured(monkeypatch, configured: bool):
    from application import cognito_federation

    monkeypatch.setattr(cognito_federation, "is_configured", lambda: configured)


def test_server_rejects_shared_hmac_once_cognito_is_configured(hmac_request, monkeypatch):
    monkeypatch.delenv("VAULT_AGENT_HMAC_USER_AUTH", raising=False)
    _cognito_configured(monkeypatch, True)
    assert routes_auth._resolve_user_id(hmac_request) is None


def test_server_keeps_legacy_hmac_only_without_cognito_or_with_explicit_on(hmac_request, monkeypatch):
    monkeypatch.delenv("VAULT_AGENT_HMAC_USER_AUTH", raising=False)
    _cognito_configured(monkeypatch, False)
    assert routes_auth._resolve_user_id(hmac_request) == "victim@x.com"  # not configured yet
    _cognito_configured(monkeypatch, True)
    monkeypatch.setenv("VAULT_AGENT_HMAC_USER_AUTH", "on")
    assert routes_auth._resolve_user_id(hmac_request) == "victim@x.com"  # explicit rollout opt-in
    monkeypatch.setenv("VAULT_AGENT_HMAC_USER_AUTH", "off")
    assert routes_auth._resolve_user_id(hmac_request) is None


@pytest.mark.parametrize("subdir", ["use-vault", "search-note"])
def test_mcp_never_signs_for_a_caller_supplied_actor_by_default(subdir, monkeypatch):
    monkeypatch.setenv("VAULT_AGENT_TOKEN", "shared-secret")
    monkeypatch.setenv("OB_DOCS_URL", "https://vault.example.com")
    monkeypatch.delenv("VAULT_LEGACY_HMAC", raising=False)
    v = _load("vc", subdir)
    v.set_caller_token_from_headers(None)
    with pytest.raises(RuntimeError):
        v._auth_headers("victim@x.com")


@pytest.mark.parametrize("subdir", ["use-vault", "search-note"])
def test_mcp_signs_only_with_explicit_opt_in(subdir, monkeypatch):
    monkeypatch.setenv("VAULT_AGENT_TOKEN", "shared-secret")
    monkeypatch.setenv("OB_DOCS_URL", "https://vault.example.com")
    monkeypatch.setenv("VAULT_LEGACY_HMAC", "on")
    v = _load("vc", subdir)
    v.set_caller_token_from_headers(None)
    assert v._auth_headers("alice@x.com")["Authorization"].startswith("VaultAgent ")


@pytest.mark.parametrize("subdir", ["use-vault", "search-note"])
def test_forwarded_cognito_token_always_wins(subdir, monkeypatch):
    monkeypatch.setenv("VAULT_LEGACY_HMAC", "on")
    monkeypatch.setenv("VAULT_AGENT_TOKEN", "shared-secret")
    v = _load("vc", subdir)
    v.set_caller_token_from_headers({"authorization": "Bearer eyJ.cognito.id"})
    assert v._auth_headers("whoever@x.com")["Authorization"] == "Bearer eyJ.cognito.id"


@pytest.mark.parametrize("subdir", ["use-vault", "search-note"])
def test_non_bearer_authorization_is_not_forwarded(subdir, monkeypatch):
    monkeypatch.delenv("VAULT_LEGACY_HMAC", raising=False)
    v = _load("vc", subdir)
    v.set_caller_token_from_headers({"authorization": "VaultUser v1.p.s"})
    with pytest.raises(RuntimeError):
        v._auth_headers("whoever@x.com")
