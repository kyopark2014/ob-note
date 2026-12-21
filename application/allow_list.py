"""Load and enforce the Google-login allowlist."""

from __future__ import annotations

import json
import logging
import os
import re
from functools import lru_cache

from fastapi import HTTPException

logger = logging.getLogger("allow_list")

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _candidate_paths() -> list[str]:
    paths: list[str] = []
    env_path = (os.environ.get("ALLOW_LIST_PATH") or "").strip()
    if env_path:
        paths.append(env_path)
    try:
        from application import app_data_backend

        if app_data_backend.mount_available():
            paths.append(os.path.join(app_data_backend.mount_dir(), "allowlist.json"))
    except Exception:  # pragma: no cover - optional persistent mount
        pass
    app_dir = os.path.dirname(os.path.abspath(__file__))
    paths.append(os.path.join(app_dir, "allowlist.json"))
    paths.append(os.path.join(os.path.dirname(app_dir), "allowlist.json"))
    return paths


def resolve_allowlist_path() -> str | None:
    """First existing allowlist.json, or None (callers then fail closed)."""
    for path in _candidate_paths():
        if path and os.path.isfile(path):
            return path
    return None


def normalize_email(value: str) -> str:
    return (value or "").strip().lower()


def validate_email(value: str) -> str:
    email = normalize_email(value)
    if not email or not _EMAIL_RE.match(email):
        raise HTTPException(
            status_code=400,
            detail="유효한 이메일 주소를 입력하세요.",
        )
    if len(email) > 254:
        raise HTTPException(status_code=400, detail="이메일이 너무 깁니다.")
    return email


@lru_cache(maxsize=1)
def load_allowed_ids() -> frozenset[str]:
    """Return normalized (lowercase) allowed user ids from allowlist.json."""
    path = resolve_allowlist_path()
    if not path:
        logger.error("allowlist.json not found; denying all Google logins")
        return frozenset()
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        logger.error("Failed to load allowlist from %s: %s", path, e)
        return frozenset()

    raw_ids: list[str] = []
    if isinstance(data, list):
        raw_ids = [str(x) for x in data]
    elif isinstance(data, dict):
        for key in ("ids", "allowed_ids", "emails", "users"):
            val = data.get(key)
            if isinstance(val, list):
                raw_ids = [str(x) for x in val]
                break

    allowed = frozenset(normalize_email(x) for x in raw_ids if str(x).strip())
    logger.info("Loaded allowlist (%d ids) from %s", len(allowed), path)
    return allowed


def is_allowed_user(user_id: str | None) -> bool:
    if not user_id:
        return False
    return normalize_email(user_id) in load_allowed_ids()


def require_allowed_user(user_id: str) -> str:
    """Raise 403 if user_id is not on the allow list. Returns normalized id."""
    normalized = (user_id or "").strip()
    if not is_allowed_user(normalized):
        logger.warning("Allow-list rejected user: %s", normalized)
        raise HTTPException(
            status_code=403,
            detail="허용되지 않은 계정입니다. 등록된 Google 계정으로 로그인하세요.",
        )
    return normalized
