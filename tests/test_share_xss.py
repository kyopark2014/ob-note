"""Public share HTML is sanitized and SVG is not served as an inline document."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from application import vault_backend, vault_share, viewer_html
from application.api import routes_share

TOKEN = "a" * 22
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 16
SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'


def test_markdown_strips_script_and_event_handlers():
    html = viewer_html.markdown_to_safe_html(
        "<script>alert(1)</script>\n\n<img src=x onerror=alert(2)>\n\n[x](javascript:alert(3))"
    )
    low = html.lower()
    assert "<script" not in low
    assert "onerror" not in low
    assert "javascript:" not in low


def test_markdown_keeps_safe_formatting_and_images():
    html = viewer_html.markdown_to_safe_html("# Title\n\n![pic](pic.png)\n\n**bold**")
    assert "<h1" in html and "Title" in html
    assert 'src="pic.png"' in html
    assert "<strong>bold</strong>" in html


def test_markdown_nests_gfm_lists_and_keeps_mermaid_source():
    html = viewer_html.markdown_to_safe_html(
        "- parent\n"
        "  - child\n"
        "    - grandchild\n\n"
        "1. ordered\n"
        "   - nested\n\n"
        "```mermaid\n"
        "flowchart LR\n"
        "  A --> B\n"
        "```\n"
    )
    compact = html.replace(" ", "").replace("\n", "")
    assert "<li>parent<ul>" in compact
    assert "<li>child<ul>" in compact and "grandchild" in compact
    assert "<ol>" in html and "<ul>" in html
    assert 'class="language-mermaid"' in html
    assert "flowchart LR" in html
    assert "<br" not in html


def test_markdown_matches_preview_line_breaks_and_strike():
    html = viewer_html.markdown_to_safe_html("first line\nsecond line\n\n~~gone~~ and 6F~12F")
    assert "<br" not in html
    assert "<del>gone</del>" in html
    assert "6F~12F" in html


@pytest.fixture
def vault(tmp_path, monkeypatch):
    root = tmp_path / "vault"
    (root / "Shared").mkdir(parents=True)
    (root / "Shared" / "note.md").write_text(
        "# shared\n\n<script>alert(1)</script>\n\n![x](pic.png)\n"
    )
    (root / "Shared" / "pic.png").write_bytes(PNG)
    (root / "Shared" / "icon.svg").write_bytes(SVG)

    resolved = root.resolve()
    monkeypatch.setattr(vault_backend, "vault_root", lambda: resolved)
    monkeypatch.setattr(vault_backend, "resolve_vault_path", _resolver(resolved))
    monkeypatch.setattr(vault_backend, "find_vault_file", lambda rel: None)

    @contextmanager
    def scope(_user):
        yield

    monkeypatch.setattr(vault_backend, "user_scope", scope)
    monkeypatch.setattr(
        vault_share,
        "get_share",
        lambda token, refresh=True: {
            "token": token,
            "user_id": "owner@x.com",
            "path": "Shared/note.md",
            "type": "note",
        },
    )
    monkeypatch.setattr(vault_share, "read_vault_bytes", lambda rel: None)
    monkeypatch.setattr(
        vault_share,
        "read_vault_text",
        lambda rel: (resolved / rel).read_text() if (resolved / rel).is_file() else None,
    )
    monkeypatch.setattr(
        vault_share,
        "note_share_allowed_paths",
        lambda p, t: {"Shared/note.md", "Shared/pic.png", "Shared/icon.svg"},
    )
    monkeypatch.setattr(
        vault_share,
        "prepare_note_share_markdown",
        lambda text, token, **kw: text,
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


def test_share_page_sanitizes_html_and_sets_csp(vault):
    r = vault.get(f"/s/{TOKEN}")
    assert r.status_code == 200
    low = r.text.lower()
    assert "<script>alert" not in low
    assert 'src="/share-viewer.js' in r.text
    assert low.count("<script") == 1
    csp = r.headers["content-security-policy"]
    assert "content-security-policy" in {k.lower() for k in r.headers}
    assert "script-src 'self'" in csp
    assert "unsafe-inline" not in csp.split("script-src", 1)[1].split(";", 1)[0]
    assert "default-src 'none'" in csp


def test_share_png_stays_inline(vault):
    r = vault.get(f"/s/{TOKEN}/raw", params={"path": "pic.png"})
    assert r.status_code == 200
    assert r.content == PNG
    assert "attachment" not in (r.headers.get("content-disposition") or "").lower()
    assert r.headers["content-security-policy"] == viewer_html.RAW_MEDIA_CSP


def test_share_svg_is_attachment_not_inline_document(vault):
    r = vault.get(f"/s/{TOKEN}/raw", params={"path": "icon.svg"})
    assert r.status_code == 200
    assert r.content == SVG
    assert "attachment" in (r.headers.get("content-disposition") or "").lower()
    assert r.headers["content-security-policy"] == viewer_html.RAW_MEDIA_CSP


def test_authenticated_raw_and_view_do_not_serve_svg_inline(tmp_path, monkeypatch):
    from application.api import routes_files

    (tmp_path / "icon.svg").write_bytes(SVG)
    (tmp_path / "pic.png").write_bytes(PNG)
    (tmp_path / "note.md").write_text("# hi\n\n<script>alert(1)</script>\n")
    monkeypatch.setattr(routes_files, "require_user_id", lambda request: "u")
    monkeypatch.setattr(routes_files, "_require_local_file", lambda path: tmp_path / path)
    app = FastAPI()
    app.include_router(routes_files.router)
    client = TestClient(app)

    raw_svg = client.get("/api/files/raw", params={"path": "icon.svg"})
    assert raw_svg.status_code == 200
    assert "attachment" in (raw_svg.headers.get("content-disposition") or "").lower()
    assert raw_svg.headers["content-security-policy"] == viewer_html.RAW_MEDIA_CSP

    raw_png = client.get("/api/files/raw", params={"path": "pic.png"})
    assert raw_png.status_code == 200
    assert "attachment" not in (raw_png.headers.get("content-disposition") or "").lower()

    view_svg = client.get("/api/files/view", params={"path": "icon.svg"})
    assert view_svg.status_code == 200
    assert "attachment" in (view_svg.headers.get("content-disposition") or "").lower()

    view_md = client.get("/api/files/view", params={"path": "note.md"})
    assert view_md.status_code == 200
    assert "<script>alert" not in view_md.text.lower()
    assert 'src="/share-viewer.js' in view_md.text
    assert view_md.headers["content-security-policy"] == viewer_html.VIEWER_CSP
