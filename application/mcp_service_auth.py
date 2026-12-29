"""Scoped service auth for the IAM-authenticated ob-note MCP runtime.

That runtime has no Cognito user token, so it signs a short-lived ES256 JWT with
a dedicated KMS key and sends ``Authorization: VaultService <jwt>``.

Configured (off when absent) in APP_CONFIG_JSON::

    "mcp_service_auth": {
        "user_id": "owner@example.com",
        "public_key": "<base64 DER SubjectPublicKeyInfo from kms:GetPublicKey>"
    }

The identity always comes from server config, so the key can act only as that
one user, and only on the routes the vault MCP tools call.
"""

from __future__ import annotations

import base64
import functools
import logging
from typing import Any, Optional

import jwt
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import load_der_public_key

from application import utils

logger = logging.getLogger("mcp_service_auth")

SCHEME = "VaultService"
ISSUER = "ob-note-iam-mcp"
AUDIENCE = "ob-note"
CONFIG_KEY = "mcp_service_auth"
MAX_LIFETIME_SECONDS = 600

ALLOWED_ROUTES = frozenset(
    {
        ("GET", "/api/files/tree"),
        ("GET", "/api/files/list"),
        ("GET", "/api/files/read"),
        ("GET", "/api/files/raw"),
        ("GET", "/api/search"),
        ("GET", "/api/graph"),
        ("GET", "/api/graph/backlinks"),
        ("PUT", "/api/files/write"),
        ("POST", "/api/files/append"),
        ("POST", "/api/files/upload"),
        ("POST", "/api/files/mkdir"),
        ("POST", "/api/files/rename"),
        ("POST", "/api/files/delete"),
        ("POST", "/api/files/render"),
        ("POST", "/api/graph/rebuild"),
    }
)


@functools.lru_cache(maxsize=4)
def _public_key(encoded: str) -> ec.EllipticCurvePublicKey:
    key = load_der_public_key(base64.b64decode(encoded, validate=True))
    if not isinstance(key, ec.EllipticCurvePublicKey) or key.curve.name != "secp256r1":
        raise ValueError("expected a P-256 public key")
    return key


def verify_request(request: Any, authorization: Optional[str]) -> Optional[str]:
    """Return the bound user id for a valid ``VaultService`` credential, else None."""
    parts = (authorization or "").strip().split(None, 1)
    if len(parts) != 2 or parts[0] != SCHEME:
        return None
    try:
        cfg = utils.load_config().get(CONFIG_KEY) or {}
        user_id = str(cfg.get("user_id") or "").strip().lower()
        encoded_key = str(cfg.get("public_key") or "").strip()
        if not user_id or not encoded_key:
            return None
        route = (request.method.upper(), request.url.path)
        if route not in ALLOWED_ROUTES:
            logger.warning("MCP service auth denied for route %s %s", *route)
            return None
        claims = jwt.decode(
            parts[1].strip(),
            _public_key(encoded_key),
            algorithms=["ES256"],
            audience=AUDIENCE,
            issuer=ISSUER,
            options={"require": ["exp", "iat", "iss", "aud", "sub"]},
        )
        if claims["exp"] - claims["iat"] > MAX_LIFETIME_SECONDS:
            raise ValueError("token lifetime too long")
        if str(claims["sub"]).strip().lower() != user_id:
            raise ValueError("subject mismatch")
    except Exception as exc:
        logger.warning("MCP service auth rejected: %s", exc)
        return None
    return user_id
