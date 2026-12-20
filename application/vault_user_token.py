"""Per-user vault token signed by agentic-work (Ed25519), verified here.

Replaces the shared ``vault-agent-token`` HMAC for identifying a user. The
shared HMAC let any holder mint a credential for an arbitrary ``uid``; the
multi-tenant AgentCore runtime (and tenant code in it) could read it.

Here the signer is the agentic-work ECS app, which holds the Ed25519 *private*
key (derived from its own ``session-signing-key``). ob-note only holds the
*public* key, so it can verify but never mint, and neither can the runtime or
the MCP servers that forward the token.

Token: ``v1.<payload_b64>.<sig_b64>`` with payload ``{"uid","exp","aud"}``.
The public key comes from ``VAULT_USER_TOKEN_PUBKEY`` (base64url, raw 32 bytes).
Header carrying it: ``X-Amzn-Bedrock-AgentCore-Runtime-Custom-Vault-Token``
(MCP runtime hop) or ``Authorization: VaultUser <token>`` (ob-note API).
"""

from __future__ import annotations

import base64
import json
import logging
import os
import time
from typing import Optional

logger = logging.getLogger("vault_user_token")

SCHEME = "VaultUser"
VERSION = "v1"
AUDIENCE = "ob-note-vault"
HEADER_NAME = "X-Amzn-Bedrock-AgentCore-Runtime-Custom-Vault-Token"
_ENV_PUBKEY = "VAULT_USER_TOKEN_PUBKEY"
MAX_LIFETIME_SECONDS = 12 * 60 * 60


def _b64decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _public_key():
    raw = (os.environ.get(_ENV_PUBKEY) or "").strip()
    if not raw:
        return None
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import (
            Ed25519PublicKey,
        )

        return Ed25519PublicKey.from_public_bytes(_b64decode(raw))
    except Exception as exc:
        logger.warning("%s is not a valid Ed25519 public key: %s", _ENV_PUBKEY, exc)
        return None


def verify_token(token: str) -> Optional[str]:
    """Return the user id for a valid token, else None (never raises)."""
    parts = (token or "").strip().split(".")
    if len(parts) != 3 or parts[0] != VERSION:
        return None
    key = _public_key()
    if key is None:
        return None
    _, payload_b64, sig_b64 = parts
    try:
        key.verify(_b64decode(sig_b64), payload_b64.encode("ascii"))
        claims = json.loads(_b64decode(payload_b64).decode("utf-8"))
    except Exception:
        return None
    uid = str(claims.get("uid") or "").strip()
    exp = claims.get("exp")
    if not uid or not isinstance(exp, int) or claims.get("aud") != AUDIENCE:
        return None
    now = int(time.time())
    if exp < now or exp > now + MAX_LIFETIME_SECONDS:
        return None
    return uid


def verify_authorization(authorization: str | None) -> Optional[str]:
    """Return uid for ``Authorization: VaultUser <token>``, else None."""
    parts = (authorization or "").strip().split(None, 1)
    if len(parts) != 2 or parts[0].lower() != SCHEME.lower():
        return None
    return verify_token(parts[1])
