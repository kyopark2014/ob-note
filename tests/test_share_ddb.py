"""Share registry + public index live in DynamoDB (in-memory fake table)."""

from __future__ import annotations

import pytest

from application import note_store, vault_backend, vault_share


class FakeTable:
    def __init__(self):
        self.items: dict[tuple[str, str], dict] = {}

    def get_item(self, Key, **_):
        item = self.items.get((Key["pk"], Key["sk"]))
        return {"Item": item} if item else {}

    def put_item(self, Item, **_):
        self.items[(Item["pk"], Item["sk"])] = Item

    def delete_item(self, Key, **_):
        self.items.pop((Key["pk"], Key["sk"]), None)


@pytest.fixture
def ddb(monkeypatch, tmp_path):
    table = FakeTable()
    monkeypatch.setattr(note_store, "_table", lambda: table)
    monkeypatch.setattr(note_store, "enabled", lambda: True)
    monkeypatch.setattr(vault_backend, "settings_dir", lambda: tmp_path / ".vault")
    monkeypatch.setattr(vault_backend, "public_dir", lambda: tmp_path / "_public")
    user = {"id": "alice@x.com"}
    monkeypatch.setattr(vault_backend, "current_user_id", lambda: user["id"])
    monkeypatch.setattr(vault_backend, "user_segment", lambda uid=None: uid or user["id"])
    monkeypatch.setattr(vault_share, "vault_object_exists", lambda p: True)
    monkeypatch.setattr(vault_share, "vault_folder_exists", lambda p: True)
    monkeypatch.setattr(vault_share, "publish_vault_file_to_s3", lambda p: None)
    monkeypatch.setattr(
        vault_backend, "resolve_vault_path",
        lambda rel: type("P", (), {"is_file": lambda self: True, "stem": "n"})(),
    )
    return table, user


def test_create_stores_in_ddb_and_never_writes_files(ddb, tmp_path):
    table, _ = ddb
    out = vault_share.create_or_get_share("Notes/a.md")
    token = out["token"]
    assert ("USER#alice@x.com", "META#shares") in table.items
    assert (f"SHARE#{token}", "META#share") in table.items
    assert not (tmp_path / ".vault").exists()
    assert not (tmp_path / "_public").exists()


def test_public_lookup_is_one_token_and_owner_is_the_publisher(ddb):
    table, _ = ddb
    token = vault_share.create_or_get_share("Notes/a.md")["token"]
    got = vault_share.get_share(token)
    assert got["user_id"] == "alice@x.com" and got["path"] == "Notes/a.md"
    assert vault_share.get_share("Z" * 22) is None


def test_other_user_cannot_unpublish_or_see_registry(ddb):
    table, user = ddb
    token = vault_share.create_or_get_share("Notes/a.md")["token"]
    user["id"] = "bob@x.com"
    vault_share.delete_share(token)  # not in bob's registry
    assert (f"SHARE#{token}", "META#share") in table.items
    assert vault_share.list_shares() == []


def test_forged_registry_owner_is_ignored(ddb):
    table, user = ddb
    user["id"] = "mallory@x.com"
    note_store.put_shares_registry({"shares": {"F" * 22: {
        "user_id": "victim@x.com", "path": "Private/d.md", "type": "note"}}})
    assert vault_share.get_share("F" * 22)["user_id"] == "mallory@x.com"


def test_rename_updates_public_index(ddb):
    table, _ = ddb
    token = vault_share.create_or_get_share("Notes/a.md")["token"]
    vault_share.rewrite_share_paths("Notes/a.md", "Notes/b.md")
    assert vault_share.get_share(token)["path"] == "Notes/b.md"


def test_delete_removes_index_entry(ddb):
    table, _ = ddb
    token = vault_share.create_or_get_share("Notes/a.md")["token"]
    assert vault_share.delete_share(token) is True
    assert vault_share.get_share(token) is None


def test_floats_are_stored_as_decimal(ddb):
    table, _ = ddb
    token = vault_share.create_or_get_share("Notes/a.md")["token"]
    from decimal import Decimal
    entry = table.items[(f"SHARE#{token}", "META#share")]["entry"]
    assert isinstance(entry["created_at"], Decimal)
