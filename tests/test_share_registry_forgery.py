"""A user must not be able to forge share-registry ownership (no moto needed)."""

from __future__ import annotations

import json
from contextlib import contextmanager

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from application import vault_backend, vault_share
from application.api import routes_files


@pytest.fixture
def env(tmp_path, monkeypatch):
    settings = tmp_path / ".vault"
    settings.mkdir()
    monkeypatch.setattr(vault_backend, "settings_dir", lambda: settings)
    monkeypatch.setattr(vault_backend, "public_dir", lambda: tmp_path / "_public")
    (tmp_path / "_public").mkdir()
    monkeypatch.setattr(vault_backend, "current_user_id", lambda: "attacker@x.com")
    # No S3 in unit tests.
    monkeypatch.setattr(vault_share, "_s3_shares_location", lambda: None)
    monkeypatch.setattr(vault_share, "_s3_index_location", lambda: None)
    monkeypatch.setattr(routes_files, "require_user_id", lambda request: "attacker@x.com")
    app = FastAPI()
    app.include_router(routes_files.router)
    return TestClient(app), settings


def _token():
    return "T" * 24


@pytest.mark.parametrize(
    "name",
    ["shares", "shares.json", "pending_s3_ops", "sync_status", "graph", "ui-prefs"],
)
def test_server_managed_settings_are_not_writable(env, name):
    client, settings = env
    r = client.put(f"/api/files/settings/{name}", json={"shares": {_token(): {
        "user_id": "victim@x.com", "path": "Private/diary.md"}}})
    assert r.status_code == 404
    assert not list(settings.glob("*.json"))


def test_server_managed_settings_are_not_readable(env):
    client, settings = env
    (settings / "shares.json").write_text(json.dumps({"shares": {_token(): {"path": "a.md"}}}))
    assert client.get("/api/files/settings/shares").status_code == 404


@pytest.mark.parametrize("name", ["../shares", "..%2Fshares", "a/b", "shares%00"])
def test_traversal_style_names_rejected(env, name):
    client, _ = env
    assert client.put(f"/api/files/settings/{name}", json={}).status_code == 404


def test_registry_entry_cannot_name_another_owner(env):
    """Even if a forged shares.json exists, the owner is the current user."""
    _, settings = env
    (settings / "shares.json").write_text(json.dumps({"shares": {_token(): {
        "user_id": "victim@x.com", "path": "Private/diary.md", "type": "note"}}}))
    entry = vault_share.get_share(_token(), refresh=False)
    assert entry is not None
    assert entry["user_id"] == "attacker@x.com"


def test_public_index_owner_is_the_session_user(env):
    _, _ = env
    vault_share._index_upsert(_token(), {
        "user_id": "victim@x.com", "path": "Private/diary.md", "type": "note"})
    stored = vault_share._load_index()["shares"][_token()]
    assert stored["user_id"] == "attacker@x.com"
