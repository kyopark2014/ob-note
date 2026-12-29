"""Session auth — Google / Cognito sign-in + agent_user_id cookie.

Also accepts AgentCore ``Authorization: VaultAgent …`` credentials signed with
``vault-agent-token`` (runtime is denied session-signing-key).
"""

from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.parse
import urllib.request
from urllib.parse import urlparse

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

from application import (
    cognito_federation,
    mcp_service_auth,
    session_cookie,
    utils,
    vault_agent_auth,
)

from application import allow_list  # noqa: E402

logger = logging.getLogger("routes_auth")

router = APIRouter(prefix="/api", tags=["session"])

TOKENINFO_URL = "https://oauth2.googleapis.com/tokeninfo"


class SessionRequest(BaseModel):
    credential: str | None = Field(
        default=None,
        description="Google ID token (GIS credential)",
    )
    access_token: str | None = Field(
        default=None,
        description="Google OAuth access token",
    )
    user_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=128,
        description="Local-only user id when auth bypass is enabled",
    )


class SessionResponse(BaseModel):
    user_id: str
    sharing_url: str
    authenticated: bool = True


class PublicConfigResponse(BaseModel):
    google_client_id: str
    local_auth_bypass: bool
    sharing_url: str
    project_name: str = "ob-note"
    cognito_login: bool = False


def _google_client_id() -> str:
    cfg = utils.load_config()
    client_id = (cfg.get("google_client_id") or "").strip()
    if not client_id:
        raise HTTPException(status_code=500, detail="google_client_id is not configured")
    return client_id


def _env_bypass_flag() -> bool:
    return os.environ.get("ALLOW_LOCAL_AUTH_BYPASS", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def is_loopback_request(request: Request) -> bool:
    host = (request.headers.get("host") or "").split("%")[0]
    hostname = host.split(":")[0].strip().lower().strip("[]")
    return hostname in {"localhost", "127.0.0.1", "::1"}


def local_auth_bypass_enabled(request: Request) -> bool:
    """True when ALLOW_LOCAL_AUTH_BYPASS is set (local run scripts)."""
    return _env_bypass_flag() and is_loopback_request(request)


def verify_google_token(token: str, client_id: str) -> dict:
    """Verify Google ID Token via tokeninfo (no extra dependency)."""
    url = f"{TOKENINFO_URL}?id_token={token}"
    req = urllib.request.Request(url)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            idinfo = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        raise ValueError(f"Token verification failed ({e.code}): {body}") from e
    except Exception as e:
        raise ValueError(f"Token verification request failed: {e}") from e

    if idinfo.get("aud") != client_id:
        raise ValueError(f"Invalid audience: {idinfo.get('aud')}")
    if idinfo.get("iss") not in ("accounts.google.com", "https://accounts.google.com"):
        raise ValueError(f"Invalid issuer: {idinfo.get('iss')}")
    email = (idinfo.get("email") or "").strip()
    if not email:
        raise ValueError("Token does not contain email")
    if idinfo.get("email_verified") in ("false", False):
        raise ValueError("Email is not verified")
    return idinfo


def verify_google_access_token(token: str, client_id: str) -> dict:
    """Verify Google OAuth access token and load profile (email/name/picture)."""
    info_url = f"{TOKENINFO_URL}?access_token={urllib.parse.quote(token)}"
    try:
        with urllib.request.urlopen(urllib.request.Request(info_url), timeout=5) as resp:
            tokeninfo = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        raise ValueError(f"Access token verification failed ({e.code}): {body}") from e
    except Exception as e:
        raise ValueError(f"Access token verification request failed: {e}") from e

    audience = (tokeninfo.get("aud") or tokeninfo.get("azp") or "").strip()
    if audience != client_id:
        raise ValueError(f"Invalid access token audience: {audience}")

    userinfo_req = urllib.request.Request(
        "https://www.googleapis.com/oauth2/v3/userinfo",
        headers={"Authorization": f"Bearer {token}"},
    )
    try:
        with urllib.request.urlopen(userinfo_req, timeout=5) as resp:
            profile = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        raise ValueError(f"Userinfo request failed ({e.code}): {body}") from e
    except Exception as e:
        raise ValueError(f"Userinfo request failed: {e}") from e

    email = (profile.get("email") or tokeninfo.get("email") or "").strip()
    if not email:
        raise ValueError("Access token profile does not contain email")
    verified = profile.get("email_verified", tokeninfo.get("email_verified"))
    if verified in ("false", False):
        raise ValueError("Email is not verified")

    return {
        "email": email,
        "name": profile.get("name"),
        "picture": profile.get("picture"),
        "sub": profile.get("sub") or tokeninfo.get("sub"),
        "email_verified": True,
    }


def _cookie_secure(request: Request) -> bool:
    proto = (
        request.headers.get("cloudfront-forwarded-proto")
        or request.headers.get("x-forwarded-proto")
        or request.url.scheme
        or ""
    ).lower()
    if proto == "https":
        return True
    host = (request.headers.get("host") or request.url.hostname or "").split(":")[0].lower()
    if host.endswith(".cloudfront.net"):
        return True
    try:
        sharing = (utils.load_config().get("sharing_url") or "").strip()
        parsed = urlparse(sharing)
        if parsed.scheme == "https" and (parsed.hostname or "").lower() == host:
            return True
    except Exception:
        pass
    return False


def _set_user_cookie(response: Response, request: Request, user_id: str) -> None:
    token = session_cookie.sign_session(user_id)
    response.set_cookie(
        key=session_cookie.COOKIE_NAME,
        value=token,
        max_age=session_cookie.session_max_age_seconds(),
        httponly=True,
        samesite="lax",
        secure=_cookie_secure(request),
        path="/",
    )


def _token_from_request(request: Request) -> str | None:
    """Prefer cookie; also accept Bearer / X-Vault-Session for agent scripts."""
    raw = request.cookies.get(session_cookie.COOKIE_NAME)
    if raw:
        return raw
    auth = (request.headers.get("authorization") or "").strip()
    if auth.lower().startswith("bearer "):
        token = auth[7:].strip()
        if token:
            return token
    header = (request.headers.get("x-vault-session") or "").strip()
    return header or None


def _shared_hmac_user_auth_enabled() -> bool:
    """Whether the shared ``VaultAgent`` HMAC may still identify a user.

    Secure by default: as soon as per-user Cognito tokens can be verified
    (``cognito_user_pool_id`` is configured) the shared HMAC stops identifying
    users, because any holder of that secret could sign for any ``uid``.
    ``VAULT_AGENT_HMAC_USER_AUTH=on`` keeps it as an explicit, temporary
    rollout escape hatch; ``off`` closes it even without a public key.
    """
    value = (os.environ.get("VAULT_AGENT_HMAC_USER_AUTH") or "").strip().lower()
    if value in ("on", "1", "true", "yes", "enabled"):
        return True
    if value in ("off", "0", "false", "no", "disabled"):
        return False
    return not cognito_federation.is_configured()


def _resolve_user_id(request: Request) -> str | None:
    user_id = session_cookie.verify_session(_token_from_request(request))
    if user_id:
        return user_id
    authorization = request.headers.get("authorization")
    user_id = cognito_federation.verify_authorization(authorization)
    if user_id:
        return user_id
    user_id = mcp_service_auth.verify_request(request, authorization)
    if user_id:
        return user_id
    if not _shared_hmac_user_auth_enabled():
        return None
    uid = vault_agent_auth.verify_vault_agent_authorization(authorization)
    if uid:
        logger.warning(
            "shared VaultAgent HMAC accepted for %s: legacy path, set "
            "configuring Cognito to retire it", uid,
        )
    return uid


def _ensure_user_on_login(user_id: str) -> None:
    """Login path: pull notes.db from S3 Files into the working copy (toons-viewer)."""
    from application import vault_backend, vault_db_persistence

    vault_backend.set_current_user_id(user_id)
    try:
        vault_db_persistence.ensure_user_notes_db(user_id, load_from_durable=True)
    except Exception:
        logger.exception("Failed to load notes.db from S3 Files for %s", user_id)
    try:
        from application import documents_support

        documents_support.ensure_user_documents_dir(user_id)
    except Exception:
        logger.exception("Failed to ensure documents dir for %s", user_id)


def _session_user_allowed(user_id: str, request: Request) -> bool:
    """Re-check sessions against the allow-list on every request.

    The loopback dev bypass authenticates by its own means.
    """
    if local_auth_bypass_enabled(request):
        return True
    return allow_list.is_allowed_user(user_id)


def require_user_id(request: Request) -> str:
    user_id = _resolve_user_id(request)
    if user_id and not _session_user_allowed(user_id, request):
        raise HTTPException(status_code=403, detail="허용되지 않은 계정입니다.")
    if not user_id and local_auth_bypass_enabled(request):
        user_id = "local-dev"
    if not user_id:
        raise HTTPException(
            status_code=401,
            detail={
                "error": "unauthorized",
                "login_url": utils.sharing_url() or "/",
                "message": "Sign in with Google to continue",
            },
        )
    # Bind per-user vault paths for the remainder of this request.
    # Middleware also sets scope; this keeps direct/test callers correct.
    from application import vault_backend

    vault_backend.set_current_user_id(user_id)
    try:
        vault_backend.ensure_user_vault(user_id)
        from application import vault_db_persistence

        # Authenticated API: idempotent restore only (login already forced a pull).
        vault_db_persistence.ensure_restored(user_id)
    except Exception:
        logger.exception("Failed to ensure user vault for %s", user_id)
    return user_id


def bind_request_vault_user(request: Request) -> str | None:
    """Resolve session user (if any) and bind vault scope. Used by middleware."""
    user_id = _resolve_user_id(request)
    if not user_id and local_auth_bypass_enabled(request):
        user_id = "local-dev"
    if user_id:
        from application import vault_backend

        vault_backend.set_current_user_id(user_id)
    return user_id


@router.get("/config", response_model=PublicConfigResponse)
def get_public_config(request: Request) -> PublicConfigResponse:
    cfg = utils.load_config()
    raw_project = (cfg.get("projectName") or "ob-note").strip() or "ob-note"
    return PublicConfigResponse(
        google_client_id=(cfg.get("google_client_id") or "").strip(),
        local_auth_bypass=local_auth_bypass_enabled(request),
        sharing_url=utils.sharing_url(),
        project_name="OB Note" if raw_project == "ob-note" else raw_project,
        cognito_login=cognito_federation.is_configured(),
    )


@router.get("/session", response_model=SessionResponse)
def get_session(request: Request) -> SessionResponse:
    user_id = _resolve_user_id(request)
    if user_id and not _session_user_allowed(user_id, request):
        user_id = None  # removed from the allow-list: treat as signed out
    if user_id:
        return SessionResponse(
            user_id=user_id,
            sharing_url=utils.sharing_url(),
            authenticated=True,
        )
    if local_auth_bypass_enabled(request):
        return SessionResponse(
            user_id="local-dev",
            sharing_url=utils.sharing_url(),
            authenticated=True,
        )
    raise HTTPException(
        status_code=401,
        detail={
            "error": "unauthorized",
            "login_url": utils.sharing_url() or "/",
        },
    )


@router.post("/session", response_model=SessionResponse)
def set_session(
    request: Request, body: SessionRequest, response: Response
) -> SessionResponse:
    """Local bypass only; real sign-in is the Cognito Hosted UI (Google federation)."""
    credential = (body.credential or "").strip()
    access_token = (body.access_token or "").strip()
    local_user_id = (body.user_id or "").strip()

    if credential or access_token:
        raise HTTPException(
            status_code=410,
            detail="Direct Google sign-in was removed; use /api/session/cognito/login",
        )

    if not local_auth_bypass_enabled(request):
        raise HTTPException(
            status_code=403,
            detail=(
                "Sign in via /api/session/cognito/login, "
                "or enable local auth bypass"
            ),
        )
    user_id = local_user_id or "local-dev"
    _set_user_cookie(response, request, user_id)
    _ensure_user_on_login(user_id)
    return SessionResponse(
        user_id=user_id,
        sharing_url=utils.sharing_url(),
        authenticated=True,
    )


@router.delete("/session")
def clear_session(request: Request, response: Response) -> dict:
    response.delete_cookie(
        key=session_cookie.COOKIE_NAME,
        path="/",
        samesite="lax",
        secure=_cookie_secure(request),
    )
    return {"ok": True}


# ------------------------------------------------ Cognito (Google federation) login
def _cognito_redirect_uri(request: Request) -> str:
    sharing = utils.sharing_url()
    if sharing.startswith("https://") and not local_auth_bypass_enabled(request):
        return f"{sharing}/api/session/cognito/callback"
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc
    scheme = "https" if _cookie_secure(request) else "http"
    return f"{scheme}://{host}/api/session/cognito/callback"


@router.get("/session/cognito/logout")
def cognito_logout(request: Request) -> RedirectResponse:
    """End the Cognito Hosted UI session, then return to the app root."""
    home = _cognito_redirect_uri(request).rsplit("/api/", 1)[0] + "/"
    if not cognito_federation.is_configured() or local_auth_bypass_enabled(request):
        return RedirectResponse("/", status_code=302)
    return RedirectResponse(cognito_federation.build_logout_url(home), status_code=302)


@router.get("/session/cognito/login")
def cognito_login(request: Request) -> RedirectResponse:
    if not cognito_federation.is_configured():
        raise HTTPException(status_code=503, detail="Cognito is not configured")
    url, state_cookie = cognito_federation.build_login(_cognito_redirect_uri(request))
    resp = RedirectResponse(url, status_code=302)
    resp.set_cookie(
        key=cognito_federation.STATE_COOKIE,
        value=state_cookie,
        max_age=cognito_federation.STATE_MAX_AGE_SECONDS,
        httponly=True,
        samesite="lax",
        secure=_cookie_secure(request),
        path="/api/session/cognito",
    )
    return resp


@router.get("/session/cognito/callback")
def cognito_callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
) -> RedirectResponse:
    def fail(msg: str) -> RedirectResponse:
        r = RedirectResponse("/?login_error=" + urllib.parse.quote(msg), status_code=302)
        r.delete_cookie(cognito_federation.STATE_COOKIE, path="/api/session/cognito")
        return r

    if error or not code or not state:
        return fail("로그인에 실패했습니다.")
    try:
        claims = cognito_federation.finish_login(
            state, code, request.cookies.get(cognito_federation.STATE_COOKIE) or ""
        )
    except ValueError as e:
        logger.warning("Cognito login rejected: %s", e)
        return fail("로그인에 실패했습니다.")
    try:
        user_id = allow_list.require_allowed_user(claims["email"])
    except HTTPException as e:
        return fail(str(e.detail))
    redirect = RedirectResponse("/", status_code=302)
    redirect.delete_cookie(cognito_federation.STATE_COOKIE, path="/api/session/cognito")
    _set_user_cookie(redirect, request, user_id)
    _ensure_user_on_login(user_id)
    logger.info("Cognito (Google) login success: %s", user_id)
    return redirect
