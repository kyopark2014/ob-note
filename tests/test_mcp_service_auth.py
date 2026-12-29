"""Scoped service auth used by the IAM ob-note MCP runtime."""

import base64
import time
from types import SimpleNamespace

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from application import cognito_federation, mcp_service_auth, utils
from application.api import routes_auth

OWNER = "owner@example.com"
KEY = ec.generate_private_key(ec.SECP256R1())


def _token(key=KEY, **overrides):
    now = int(time.time())
    claims = {"iss": "ob-note-iam-mcp", "aud": "ob-note", "sub": OWNER, "iat": now, "exp": now + 300}
    claims.update(overrides)
    return jwt.encode(claims, key, algorithm="ES256")


def _req(token, method="GET", path="/api/files/tree"):
    return SimpleNamespace(
        headers={"authorization": f"VaultService {token}"},
        cookies={},
        method=method,
        url=SimpleNamespace(path=path),
    )


@pytest.fixture(autouse=True)
def configured(monkeypatch):
    der = KEY.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    cfg = {"mcp_service_auth": {"user_id": OWNER, "public_key": base64.b64encode(der).decode()}}
    monkeypatch.setattr(utils, "load_config", lambda: cfg)
    monkeypatch.setattr(cognito_federation, "is_configured", lambda: True)
    return cfg


def test_accepts_bound_user_on_vault_route():
    assert routes_auth._resolve_user_id(_req(_token())) == OWNER
    assert routes_auth._resolve_user_id(_req(_token(), "PUT", "/api/files/write")) == OWNER


@pytest.mark.parametrize(
    "method,path",
    [
        ("GET", "/api/session"),
        ("POST", "/api/files/share"),
        ("POST", "/api/files/clearing/delete"),
        ("GET", "/api/allowlist"),
        ("GET", "/api/files/write"),
    ],
)
def test_rejects_routes_outside_scope(method, path):
    assert routes_auth._resolve_user_id(_req(_token(), method, path)) is None


@pytest.mark.parametrize(
    "overrides",
    [
        {"sub": "victim@example.com"},
        {"aud": "other"},
        {"iss": "other"},
        {"iat": int(time.time()) - 900, "exp": int(time.time()) - 600},
        {"exp": int(time.time()) + 86400},
    ],
)
def test_rejects_bad_claims(overrides):
    assert routes_auth._resolve_user_id(_req(_token(**overrides))) is None


def test_rejects_foreign_key_and_garbage():
    other = ec.generate_private_key(ec.SECP256R1())
    assert routes_auth._resolve_user_id(_req(_token(key=other))) is None
    assert routes_auth._resolve_user_id(_req("garbage")) is None


def test_disabled_without_config(configured):
    configured.clear()
    assert mcp_service_auth.verify_request(_req("x"), f"VaultService {_token()}") is None
