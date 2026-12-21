"""Load and enforce the Google-login allowlist.

When DynamoDB notes mode is on, the ``ob-note`` table is the source of truth
(``pk=APP#allowlist``, ``sk=META#ids``). ``allowlist.json`` is only a seed for
the first start, matching how shares and UI prefs moved off files. Local runs
without DynamoDB still read the JSON file and fail closed if it is missing.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from typing import Optional

from fastapi import HTTPException

logger = logging.getLogger("allow_list")

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_CACHE_TTL_SECONDS = 15.0

_cache_ids: Optional[frozenset[str]] = None
_cache_at = 0.0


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
    """First existing allowlist.json, or None."""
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


def _parse_ids(data: object) -> list[str]:
    raw_ids: list[str] = []
    if isinstance(data, list):
        raw_ids = [str(x) for x in data]
    elif isinstance(data, dict):
        for key in ("ids", "allowed_ids", "emails", "users"):
            val = data.get(key)
            if isinstance(val, list):
                raw_ids = [str(x) for x in val]
                break
    return [normalize_email(x) for x in raw_ids if str(x).strip()]


def _load_seed_ids() -> list[str]:
    path = resolve_allowlist_path()
    if not path:
        return []
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        logger.error("Failed to load allowlist seed from %s: %s", path, e)
        return []
    ids = _parse_ids(data)
    logger.info("Loaded allowlist seed (%d ids) from %s", len(ids), path)
    return ids


def _ddb_enabled() -> bool:
    try:
        from application import note_store

        return note_store.enabled()
    except Exception:
        return False


def _cache_clear() -> None:
    global _cache_ids, _cache_at
    _cache_ids = None
    _cache_at = 0.0


def _remember(ids: frozenset[str]) -> frozenset[str]:
    global _cache_ids, _cache_at
    _cache_ids = ids
    _cache_at = time.monotonic()
    return ids


def _load_from_dynamodb() -> frozenset[str]:
    from botocore.exceptions import ClientError

    from application import note_store

    stored = note_store.get_allowlist_ids()
    if stored is not None:
        allowed = frozenset(normalize_email(x) for x in stored if str(x).strip())
        logger.info(
            "Loaded allowlist (%d ids) from DynamoDB %s",
            len(allowed),
            note_store.table_name(),
        )
        return allowed

    seed = _load_seed_ids()
    if not seed:
        logger.error("allowlist missing in DynamoDB and allowlist.json; denying all Google logins")
        return frozenset()
    try:
        note_store.put_allowlist_ids(seed, create_only=True)
        logger.info("Seeded allowlist (%d ids) into DynamoDB", len(seed))
        return frozenset(seed)
    except ClientError as exc:
        code = (exc.response.get("Error") or {}).get("Code", "")
        if code != "ConditionalCheckFailedException":
            raise
        stored = note_store.get_allowlist_ids() or []
        return frozenset(normalize_email(x) for x in stored if str(x).strip())


def load_allowed_ids() -> frozenset[str]:
    """Return normalized (lowercase) allowed user ids."""
    now = time.monotonic()
    if _cache_ids is not None and (now - _cache_at) < _CACHE_TTL_SECONDS:
        return _cache_ids

    try:
        if _ddb_enabled():
            return _remember(_load_from_dynamodb())
        path = resolve_allowlist_path()
        if not path:
            logger.error("allowlist.json not found; denying all Google logins")
            return _remember(frozenset())
        return _remember(frozenset(_load_seed_ids()))
    except Exception:
        logger.exception("Failed to load allowlist; denying all Google logins")
        return _remember(frozenset())


load_allowed_ids.cache_clear = _cache_clear  # type: ignore[attr-defined]


def list_allowed_ids() -> list[str]:
    return sorted(load_allowed_ids())


def _write_allowed_ids(ids: set[str]) -> list[str]:
    ordered = sorted(normalize_email(x) for x in ids if x)
    if _ddb_enabled():
        from application import note_store

        ordered = note_store.put_allowlist_ids(ordered)
        logger.info("Updated allowlist (%d ids) in DynamoDB", len(ordered))
    else:
        path = resolve_allowlist_path() or os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "allowlist.json",
        )
        parent = os.path.dirname(path) or "."
        os.makedirs(parent, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"ids": ordered}, f, ensure_ascii=False, indent=2)
            f.write("\n")
        logger.info("Updated allowlist (%d ids) at %s", len(ordered), path)
    _cache_clear()
    return ordered


def add_allowed_id(email: str) -> list[str]:
    email = validate_email(email)
    current = set(load_allowed_ids())
    if email in current:
        raise HTTPException(status_code=409, detail="이미 등록된 계정입니다.")
    current.add(email)
    return _write_allowed_ids(current)


def remove_allowed_id(email: str, *, actor: str | None = None) -> list[str]:
    email = validate_email(email)
    current = set(load_allowed_ids())
    if email not in current:
        raise HTTPException(status_code=404, detail="등록되지 않은 계정입니다.")
    if actor and normalize_email(actor) == email:
        raise HTTPException(
            status_code=400,
            detail="현재 로그인한 계정은 삭제할 수 없습니다.",
        )
    if len(current) <= 1:
        raise HTTPException(
            status_code=400,
            detail="마지막 등록 계정은 삭제할 수 없습니다.",
        )
    current.remove(email)
    return _write_allowed_ids(current)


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
