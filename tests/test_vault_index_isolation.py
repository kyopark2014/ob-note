"""The note index is per user: one tenant must never see or alter another's notes."""

from __future__ import annotations

import pytest

from application import vault_backend, vault_index


@pytest.fixture
def two_users(monkeypatch):
    cur = {"u": "alice@x.com"}
    monkeypatch.setattr(vault_backend, "current_user_id", lambda: cur["u"])
    monkeypatch.setattr(vault_backend, "user_segment", lambda uid=None: uid or cur["u"])
    monkeypatch.setattr(vault_index, "_states", {})
    # Never rebuild from disk/DynamoDB in these unit tests.
    monkeypatch.setattr(vault_index, "ensure_index", lambda: None)
    return cur


def _put(rel, text):
    vault_index._index[rel] = vault_index._parse_text(rel, text, 0.0)
    vault_index._texts[rel] = text
    vault_index._register_names(vault_index._index[rel])


def test_search_and_listing_never_cross_users(two_users):
    _put("secret.md", "# Alice plan\nacquisition codename FALCON [[other]]")
    assert [m.path for m in vault_index.list_metas()] == ["secret.md"]
    assert vault_index.search("FALCON")

    two_users["u"] = "bob@x.com"
    assert vault_index.list_metas() == []
    assert vault_index.search("FALCON") == []
    assert vault_index.get_meta("secret.md") is None
    assert vault_index.get_graph().get("nodes") in ([], None) or not any(
        "secret.md" in str(n) for n in vault_index.get_graph().get("nodes", [])
    )


def test_one_user_deleting_or_clearing_does_not_touch_the_other(two_users):
    _put("a.md", "# A")
    two_users["u"] = "bob@x.com"
    _put("b.md", "# B")
    vault_index.remove_note("b.md")
    vault_index._name_map.clear()
    two_users["u"] = "alice@x.com"
    assert [m.path for m in vault_index.list_metas()] == ["a.md"]
    assert vault_index.resolve_link("a") == "a.md"


def test_same_path_in_two_accounts_stays_separate(two_users):
    _put("Notes/todo.md", "# Alice todo")
    two_users["u"] = "bob@x.com"
    _put("Notes/todo.md", "# Bob todo")
    assert vault_index.get_meta("Notes/todo.md").title == "Bob todo"
    two_users["u"] = "alice@x.com"
    assert vault_index.get_meta("Notes/todo.md").title == "Alice todo"


def test_no_signed_in_user_gets_an_empty_unshared_index(monkeypatch):
    monkeypatch.setattr(vault_backend, "current_user_id", lambda: None)
    monkeypatch.setattr(vault_index, "_states", {})
    monkeypatch.setattr(vault_index, "ensure_index", lambda: None)
    vault_index._index["leak.md"] = vault_index._parse_text("leak.md", "# x", 0.0)
    assert vault_index.list_metas() == []
    assert vault_index._states == {}


def test_notes_graph_job_state_is_per_user(monkeypatch):
    from application import notes_graph

    cur = {"u": "alice@x.com"}
    monkeypatch.setattr(vault_backend, "current_user_id", lambda: cur["u"])
    monkeypatch.setattr(vault_backend, "user_segment", lambda uid=None: uid or cur["u"])
    monkeypatch.setattr(notes_graph, "_states", {})
    monkeypatch.setattr(notes_graph, "_loaded_users", {"alice@x.com", "bob@x.com"})
    monkeypatch.setattr(notes_graph, "_persist_state", lambda: None)

    notes_graph._state["status"] = "running"
    notes_graph._state["message"] = "indexing /Private/diary.md"
    assert notes_graph.get_job_status()["status"] == "running"

    cur["u"] = "bob@x.com"
    assert notes_graph.get_job_status()["status"] == "idle"
    assert "diary" not in str(notes_graph.get_job_status())
    notes_graph._state["status"] = "error"
    cur["u"] = "alice@x.com"
    assert notes_graph.get_job_status()["status"] == "running"
