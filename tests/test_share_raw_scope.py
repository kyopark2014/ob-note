"""Public /s/{token}/raw must serve share-scoped media only (no moto needed)."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from application import vault_backend, vault_share
from application.api import routes_share

TOKEN = "a" * 22
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 16


@pytest.fixture
def vault(tmp_path, monkeypatch):
    root = tmp_path / "vault"
    (root / "Shared").mkdir(parents=True)
    (root / "Private").mkdir()
    (root / "Shared" / "note.md").write_text("# shared\n![x](pic.png)\n")
    (root / "Shared" / "pic.png").write_bytes(PNG)
    (root / "Shared" / "config.json").write_text('{"k":"v"}')
    (root / "Private" / "secret.md").write_text("# secret")
    (root / "Private" / "photo.png").write_bytes(b"PRIVATE-PNG")

    resolved = root.resolve()
    monkeypatch.setattr(vault_backend, "vault_root", lambda: resolved)
    monkeypatch.setattr(vault_backend, "resolve_vault_path", _resolver(resolved))
    monkeypatch.setattr(
        vault_backend,
        "find_vault_file",
        lambda rel: next(iter(resolved.rglob(Path(rel).name)), None),
    )

    @contextmanager
    def scope(_user):
        yield

    monkeypatch.setattr(vault_backend, "user_scope", scope)
    monkeypatch.setattr(
        vault_share,
        "get_share",
        lambda token, refresh=True: {
            "token": token, "user_id": "owner@x.com", "path": "Shared/note.md",
            "type": "note",
        },
    )
    monkeypatch.setattr(vault_share, "read_vault_bytes", lambda rel: None)
    monkeypatch.setattr(
        vault_share, "read_vault_text", lambda rel: "# shared\n![x](pic.png)\n"
    )
    monkeypatch.setattr(
        vault_share, "note_share_allowed_paths", lambda p, t: {"Shared/note.md"}
    )
    app = FastAPI()
    app.include_router(routes_share.public_router)
    return TestClient(app)


def _resolver(root: Path):
    def resolve(rel: str) -> Path:
        if ".." in rel.split("/"):
            raise ValueError("Path traversal is not allowed")
        target = (root / rel).resolve()
        if root != target and root not in target.parents:
            raise ValueError("Path escapes vault root")
        return target

    return resolve


def test_shared_note_image_is_served(vault):
    r = vault.get(f"/s/{TOKEN}/raw", params={"path": "pic.png"})
    assert r.status_code == 200
    assert r.content == PNG
    assert r.headers["x-content-type-options"] == "nosniff"


@pytest.mark.parametrize("name", ["config.json", "note.md", "secret.md"])
def test_non_media_is_refused_even_inside_the_shared_folder(vault, name):
    assert vault.get(f"/s/{TOKEN}/raw", params={"path": name}).status_code == 404


def test_same_name_file_in_another_folder_is_not_found(vault):
    """photo.png exists only in Private/; the basename fallback must not reach it."""
    r = vault.get(f"/s/{TOKEN}/raw", params={"path": "photo.png"})
    assert r.status_code == 404
    assert b"PRIVATE-PNG" not in r.content


@pytest.mark.parametrize("path", ["../Private/photo.png", "/etc/passwd.png"])
def test_traversal_is_refused(vault, path):
    assert vault.get(f"/s/{TOKEN}/raw", params={"path": path}).status_code in (400, 404)


def test_helper_fallback_switch(vault):
    with pytest.raises(HTTPException):
        routes_share._require_share_media("Private/secret.md")
    assert routes_share._share_asset_rel(
        "Shared/note.md", "photo.png", allow_basename_fallback=False
    ) == "Shared/photo.png"
    assert routes_share._share_asset_rel(
        "Shared/note.md", "photo.png", allow_basename_fallback=True
    ) == "Private/photo.png"
