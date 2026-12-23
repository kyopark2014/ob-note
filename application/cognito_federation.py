"""Cognito (Google federation) for ob-note, against agentic-work's user pool.

agentic-work owns the user pool and Google IdP. ob-note needs, in config:
  cognito_user_pool_id, cognito_region, cognito_domain, cognito_client_id
  cognito_allowed_client_ids  (token audiences accepted: ob-note's own client and
                               agentic-work's client, whose users call use-vault)
(``cognito_client_id`` is ob-note's public PKCE app client, used for browser login.)

Two uses:
* Browser login: Hosted UI (Authorization Code + PKCE) -> normal session cookie.
  PKCE state is carried in a short-lived signed cookie (no server-side store).
* API / MCP: ``Authorization: Bearer <Cognito ID token>`` verified here against the
  pool's JWKS (issuer, audience, expiry, ``token_use=id``); the email is the user id.
  use-vault forwards the token it received from the agent untouched.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Optional

import jwt  # PyJWT[crypto]

from application import session_cookie, utils

logger = logging.getLogger("cognito_federation")

SCOPES = "openid email profile"
STATE_COOKIE = "ob_cognito_login"
STATE_MAX_AGE_SECONDS = 600
_jwks_clients: dict[str, jwt.PyJWKClient] = {}


def _cfg() -> dict[str, Any]:
    cfg = utils.load_config()
    allowed = [
        str(x).strip() for x in (cfg.get("cognito_allowed_client_ids") or []) if str(x).strip()
    ]
    own = (cfg.get("cognito_client_id") or "").strip()
    if own and own not in allowed:
        allowed.append(own)
    return {
        "audiences": allowed,
        "pool": (cfg.get("cognito_user_pool_id") or "").strip(),
        "region": (cfg.get("cognito_region") or cfg.get("region") or "us-west-2").strip(),
        "domain": (cfg.get("cognito_domain") or "").strip().removeprefix("https://").rstrip("/"),
        "client_id": (cfg.get("cognito_client_id") or "").strip(),
    }


def is_configured() -> bool:
    c = _cfg()
    return bool(c["pool"] and c["domain"] and c["client_id"])


def issuer() -> str:
    c = _cfg()
    return f"https://cognito-idp.{c['region']}.amazonaws.com/{c['pool']}"


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


# ---------------------------------------------------------------- ID token verify
def verify_id_token(token: str) -> dict[str, Any]:
    """Validate a Cognito ID token and return its claims. Raises ValueError."""
    c = _cfg()
    if not is_configured():
        raise ValueError("Cognito is not configured")
    iss = issuer()
    client = _jwks_clients.get(iss)
    if client is None:
        client = jwt.PyJWKClient(f"{iss}/.well-known/jwks.json")
        _jwks_clients[iss] = client
    try:
        key = client.get_signing_key_from_jwt(token).key
        claims = jwt.decode(
            token,
            key,
            algorithms=["RS256"],
            audience=c["audiences"],
            issuer=iss,
            options={"require": ["exp", "iat", "iss", "aud", "sub"]},
        )
    except jwt.PyJWTError as e:
        raise ValueError(f"Invalid Cognito token: {e}") from e
    if claims.get("token_use") != "id":
        raise ValueError("Not an ID token")
    email = (claims.get("email") or "").strip()
    if not email:
        raise ValueError("Token does not contain email")
    if claims.get("email_verified") in ("false", False):
        raise ValueError("Email is not verified")
    return claims


def verify_authorization(authorization: Optional[str]) -> Optional[str]:
    """Return the user email for ``Authorization: Bearer <Cognito ID token>``, else None.

    Never raises. A Bearer value that is not a Cognito JWT (e.g. the legacy session
    token) simply returns None so other resolvers can run.
    """
    parts = (authorization or "").strip().split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    token = parts[1].strip()
    if token.count(".") != 2 or not token.startswith("ey") or not is_configured():
        return None
    try:
        claims = verify_id_token(token)
        email = claims["email"].strip().lower()
    except Exception as exc:
        logger.warning("Cognito bearer rejected: %s", exc)
        return None
    # Never log the token itself: user, audience (app client) and expiry only.
    logger.info(
        "Cognito bearer accepted: user=%s aud=%s exp=%s",
        email,
        claims.get("aud"),
        claims.get("exp"),
    )
    return email


# ---------------------------------------------------------------- Hosted UI login
def _sign_state(payload: dict[str, Any]) -> str:
    body = _b64url(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    sig = hmac.new(session_cookie.get_signing_key(), body.encode("ascii"), hashlib.sha256).digest()
    return f"{body}.{_b64url(sig)}"


def _verify_state(value: str) -> Optional[dict[str, Any]]:
    try:
        body, sig = (value or "").split(".", 1)
        expected = hmac.new(session_cookie.get_signing_key(), body.encode("ascii"), hashlib.sha256).digest()
        if not hmac.compare_digest(_b64decode(sig), expected):
            return None
        data = json.loads(_b64decode(body).decode("utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict) or int(data.get("exp", 0)) < time.time():
        return None
    return data


def build_login(redirect_uri: str) -> tuple[str, str]:
    """Return (hosted_ui_url, signed_state_cookie_value)."""
    c = _cfg()
    state = secrets.token_urlsafe(32)
    verifier = _b64url(secrets.token_bytes(48))
    challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
    cookie = _sign_state(
        {
            "state": state,
            "verifier": verifier,
            "redirect_uri": redirect_uri,
            "exp": int(time.time()) + STATE_MAX_AGE_SECONDS,
        }
    )
    query = urllib.parse.urlencode(
        {
            "response_type": "code",
            "client_id": c["client_id"],
            "redirect_uri": redirect_uri,
            "scope": SCOPES,
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "identity_provider": "Google",
        }
    )
    return f"https://{c['domain']}/oauth2/authorize?{query}", cookie


def build_logout_url(logout_uri: str) -> str:
    """Hosted UI /logout URL: ends the Cognito session so the next login can pick
    another Google account. ``logout_uri`` must be a registered app-client LogoutURL."""
    c = _cfg()
    query = urllib.parse.urlencode({"client_id": c["client_id"], "logout_uri": logout_uri})
    return f"https://{c['domain']}/logout?{query}"


def finish_login(state: str, code: str, state_cookie: str) -> dict[str, Any]:
    """Exchange the code (PKCE) and return verified ID-token claims."""
    pending = _verify_state(state_cookie)
    if not pending or not hmac.compare_digest(str(pending.get("state", "")), state or ""):
        raise ValueError("Unknown or expired login state")
    c = _cfg()
    req = urllib.request.Request(
        f"https://{c['domain']}/oauth2/token",
        data=urllib.parse.urlencode(
            {
                "grant_type": "authorization_code",
                "client_id": c["client_id"],
                "code": code,
                "redirect_uri": pending["redirect_uri"],
                "code_verifier": pending["verifier"],
            }
        ).encode("utf-8"),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            tokens = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise ValueError(f"Cognito token request failed ({e.code})") from e
    except Exception as e:
        raise ValueError(f"Cognito token request failed: {e}") from e
    return verify_id_token(tokens.get("id_token", ""))
