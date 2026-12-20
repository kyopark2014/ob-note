"""A forged pending_s3_ops.json must not make the server read files outside the vault."""

from __future__ import annotations

import pytest

from application import vault_sync


class FakeS3:
    def __init__(self):
        self.uploads: list[tuple[str, str]] = []

    def upload_file(self, path, bucket, key):
        self.uploads.append((str(path), key))

    def delete_object(self, **_):
        pass


@pytest.fixture
def vault(tmp_path):
    root = tmp_path / "vault"
    root.mkdir()
    (root / "Notes").mkdir()
    (root / "Notes" / "a.md").write_text("# a")
    (tmp_path / "secret.txt").write_text("TOP-SECRET")
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "x.md").write_text("OUTSIDE")
    return root


@pytest.mark.parametrize(
    "rel",
    ["../secret.txt", "Notes/../../secret.txt", "../outside/x.md", "/etc/hosts", "a\x00b"],
)
def test_escaping_paths_are_never_uploaded(vault, rel):
    s3 = FakeS3()
    assert vault_sync._upload_file(s3, "b", "u/vault/", vault, rel, casing_map={}) is True
    assert s3.uploads == []


def test_symlink_pointing_outside_is_never_uploaded(vault, tmp_path):
    (vault / "link.md").symlink_to(tmp_path / "secret.txt")
    s3 = FakeS3()
    vault_sync._upload_file(s3, "b", "u/vault/", vault, "link.md", casing_map={})
    assert s3.uploads == []


def test_normal_note_still_uploads(vault):
    s3 = FakeS3()
    vault_sync._upload_file(s3, "b", "u/vault/", vault, "Notes/a.md", casing_map={})
    assert len(s3.uploads) == 1 and s3.uploads[0][1] == "u/vault/Notes/a.md"


def test_contained_helper(vault, tmp_path):
    assert vault_sync._contained_local_path(vault, "Notes/a.md") == (vault / "Notes" / "a.md").resolve()
    assert vault_sync._contained_local_path(vault, "../secret.txt") is None
    assert vault_sync._contained_local_path(vault, "") is None
