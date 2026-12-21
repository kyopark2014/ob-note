import json

import pytest
from fastapi import HTTPException

from application import allow_list, note_store


@pytest.fixture
def listed(tmp_path, monkeypatch):
    p = tmp_path / "allowlist.json"
    p.write_text(json.dumps({"ids": ["Alice@Example.com"]}))
    monkeypatch.setenv("ALLOW_LIST_PATH", str(p))
    monkeypatch.setenv("NOTES_DDB_DISABLE", "1")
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
    monkeypatch.setenv("NOTES_DDB_DISABLE", "1")
    monkeypatch.setenv("ALLOW_LIST_PATH", str(tmp_path / "nope.json"))
    monkeypatch.setattr(allow_list, "_candidate_paths", lambda: [str(tmp_path / "nope.json")])
    allow_list.load_allowed_ids.cache_clear()
    assert not allow_list.is_allowed_user("alice@example.com")


def test_dynamodb_is_source_of_truth(aws, tmp_path, monkeypatch):
    seed = tmp_path / "allowlist.json"
    seed.write_text(json.dumps({"ids": ["seed@example.com"]}))
    monkeypatch.setenv("ALLOW_LIST_PATH", str(seed))
    note_store.put_allowlist_ids(["stored@example.com"])
    allow_list.load_allowed_ids.cache_clear()

    assert allow_list.is_allowed_user("stored@example.com")
    assert not allow_list.is_allowed_user("seed@example.com")


def test_dynamodb_seeds_from_json_once(aws, tmp_path, monkeypatch):
    seed = tmp_path / "allowlist.json"
    seed.write_text(json.dumps({"ids": ["Alice@Example.com"]}))
    monkeypatch.setenv("ALLOW_LIST_PATH", str(seed))
    allow_list.load_allowed_ids.cache_clear()

    assert allow_list.require_allowed_user("alice@example.com") == "alice@example.com"
    assert note_store.get_allowlist_ids() == ["alice@example.com"]

    seed.write_text(json.dumps({"ids": ["other@example.com"]}))
    allow_list.load_allowed_ids.cache_clear()
    assert allow_list.is_allowed_user("alice@example.com")
    assert not allow_list.is_allowed_user("other@example.com")


def test_dynamodb_missing_seed_fails_closed(aws, tmp_path, monkeypatch):
    monkeypatch.setenv("ALLOW_LIST_PATH", str(tmp_path / "nope.json"))
    monkeypatch.setattr(allow_list, "_candidate_paths", lambda: [str(tmp_path / "nope.json")])
    allow_list.load_allowed_ids.cache_clear()
    assert note_store.get_allowlist_ids() is None
    assert not allow_list.is_allowed_user("alice@example.com")


def test_add_and_remove_persist_to_dynamodb(aws, tmp_path, monkeypatch):
    seed = tmp_path / "allowlist.json"
    seed.write_text(json.dumps({"ids": ["alice@example.com", "bob@example.com"]}))
    monkeypatch.setenv("ALLOW_LIST_PATH", str(seed))
    allow_list.load_allowed_ids.cache_clear()

    assert allow_list.add_allowed_id("Carol@Example.com") == [
        "alice@example.com",
        "bob@example.com",
        "carol@example.com",
    ]
    assert note_store.get_allowlist_ids() == [
        "alice@example.com",
        "bob@example.com",
        "carol@example.com",
    ]
    allow_list.remove_allowed_id("bob@example.com", actor="alice@example.com")
    assert note_store.get_allowlist_ids() == ["alice@example.com", "carol@example.com"]
