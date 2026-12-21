import json

import pytest
from fastapi import HTTPException

from application import allow_list


@pytest.fixture
def listed(tmp_path, monkeypatch):
    p = tmp_path / "allowlist.json"
    p.write_text(json.dumps({"ids": ["Alice@Example.com"]}))
    monkeypatch.setenv("ALLOW_LIST_PATH", str(p))
    allow_list.load_allowed_ids.cache_clear()
    yield
    allow_list.load_allowed_ids.cache_clear()


def test_listed_user_allowed_case_insensitive(listed):
    assert allow_list.require_allowed_user("alice@example.com") == "alice@example.com"


def test_outsider_rejected(listed):
    with pytest.raises(HTTPException) as e:
        allow_list.require_allowed_user("mallory@evil.com")
    assert e.value.status_code == 403


def test_missing_file_fails_closed(tmp_path, monkeypatch):
    monkeypatch.setenv("ALLOW_LIST_PATH", str(tmp_path / "nope.json"))
    monkeypatch.setattr(allow_list, "_candidate_paths", lambda: [str(tmp_path / "nope.json")])
    allow_list.load_allowed_ids.cache_clear()
    assert not allow_list.is_allowed_user("alice@example.com")
