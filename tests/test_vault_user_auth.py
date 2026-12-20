"""ob-note: VaultUser token accepted; shared VaultAgent HMAC switchable off."""
import base64, hashlib, hmac, json, os, time

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from application import vault_agent_auth, vault_user_token
from application.api import routes_auth


def _b64(b): return base64.urlsafe_b64encode(b).decode().rstrip("=")


@pytest.fixture
def keypair(monkeypatch):
    priv = Ed25519PrivateKey.generate()
    pub = priv.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    monkeypatch.setenv("VAULT_USER_TOKEN_PUBKEY", _b64(pub))
    return priv


def _mint(priv, uid, **over):
    claims = {"uid": uid, "aud": "ob-note-vault", "exp": int(time.time()) + 600, **over}
    p = _b64(json.dumps(claims, separators=(",", ":")).encode())
    return f"v1.{p}.{_b64(priv.sign(p.encode()))}"


class _Req:
    def __init__(self, auth): self.headers = {"authorization": auth} if auth else {}; self.cookies = {}


def test_vault_user_token_resolves_user(keypair):
    t = _mint(keypair, "alice@x.com")
    assert routes_auth._resolve_user_id(_Req(f"VaultUser {t}")) == "alice@x.com"


def test_wrong_audience_and_expired_rejected(keypair):
    assert vault_user_token.verify_token(_mint(keypair, "a@x.com", aud="other")) is None
    assert vault_user_token.verify_token(_mint(keypair, "a@x.com", exp=int(time.time()) - 1)) is None


def test_other_signer_rejected(keypair):
    assert vault_user_token.verify_token(_mint(Ed25519PrivateKey.generate(), "a@x.com")) is None


def test_shared_hmac_switch(monkeypatch):
    monkeypatch.setenv("VAULT_AGENT_TOKEN", "shared-secret")
    vault_agent_auth.reset_vault_agent_token_cache()
    cred = vault_agent_auth.sign_vault_agent("victim@x.com")
    req = _Req(f"VaultAgent {cred}")
    monkeypatch.setenv("VAULT_AGENT_HMAC_USER_AUTH", "on")
    assert routes_auth._resolve_user_id(req) == "victim@x.com"
    monkeypatch.setenv("VAULT_AGENT_HMAC_USER_AUTH", "off")
    assert routes_auth._resolve_user_id(req) is None
    vault_agent_auth.reset_vault_agent_token_cache()
