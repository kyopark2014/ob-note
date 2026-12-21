"""Allowlist management API (registered Google accounts) — admin only."""

from __future__ import annotations

import os

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from application.api.routes_auth import require_user_id
from application import allow_list, utils

router = APIRouter(prefix="/api/allowlist", tags=["allowlist"])


class AllowlistResponse(BaseModel):
    ids: list[str]
    admin_ids: list[str] = Field(default_factory=list)


class AllowlistAddRequest(BaseModel):
    id: str = Field(..., min_length=3, max_length=254, description="Google email")


class AllowlistDeleteRequest(BaseModel):
    id: str = Field(..., min_length=3, max_length=254)


def get_admin_emails() -> set[str]:
    cfg = utils.load_config()
    emails: list[str] = []
    raw = cfg.get("admin_emails")
    if isinstance(raw, list):
        emails.extend(str(item).strip() for item in raw if str(item).strip())
    elif isinstance(raw, str) and raw.strip():
        emails.extend(part.strip() for part in raw.split(",") if part.strip())

    env = os.environ.get("ADMIN_EMAILS", "").strip()
    if env:
        emails.extend(part.strip() for part in env.split(",") if part.strip())

    if not emails:
        emails = ["kyopark2014@gmail.com"]
    return {email.lower() for email in emails}


def is_admin_user(user_id: str) -> bool:
    return (user_id or "").strip().lower() in get_admin_emails()


def require_admin(request: Request) -> str:
    user_id = require_user_id(request)
    if is_admin_user(user_id):
        return user_id
    raise HTTPException(status_code=403, detail="Admin access required")


def _response(ids: list[str]) -> AllowlistResponse:
    return AllowlistResponse(ids=ids, admin_ids=sorted(get_admin_emails()))


@router.get("", response_model=AllowlistResponse)
def get_allowlist(request: Request) -> AllowlistResponse:
    require_admin(request)
    return _response(allow_list.list_allowed_ids())


@router.post("", response_model=AllowlistResponse)
def add_allowlist_entry(body: AllowlistAddRequest, request: Request) -> AllowlistResponse:
    require_admin(request)
    return _response(allow_list.add_allowed_id(body.id))


@router.delete("", response_model=AllowlistResponse)
def remove_allowlist_entry(
    body: AllowlistDeleteRequest, request: Request
) -> AllowlistResponse:
    actor = require_admin(request)
    target = allow_list.normalize_email(body.id)
    if is_admin_user(target):
        raise HTTPException(
            status_code=400,
            detail="마스터 계정은 등록 목록에서 삭제할 수 없습니다.",
        )
    return _response(allow_list.remove_allowed_id(body.id, actor=actor))
