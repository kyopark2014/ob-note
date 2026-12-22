"""Note shares treat [title](Note.md) as a direct one-hop target."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from application import vault_index, vault_share
from application.api import routes_share


def _write(ns, path: str, content: str) -> None:
    ns.put_text(path, content)
    vault_index.update_note(path)


def test_extract_md_note_links_skips_images_and_external_urls():
    text = (
        "관련 노트: [Constellation](AWS Ops Agent Constellation.md)\n"
        "![pic](diagram.md)\n"
        "[docs](https://example.com/Note.md)\n"
        "[wiki](https://vault.example/?note=AI/Note.md)\n"
        "[heading](#참고-문서)\n"
        "[angle](<Other Note.md#결론>)\n"
    )
    assert vault_share.extract_md_note_link_targets(text) == [
        "AWS Ops Agent Constellation.md",
        "Other Note.md",
    ]


def test_note_share_allows_and_rewrites_markdown_note_links(aws):
    ns = aws
    _write(
        ns,
        "Project/CCRA.md",
        "# CCRA\n\n관련 노트: [AWS Ops Agent Constellation](AWS Ops Agent Constellation.md)\n",
    )
    _write(
        ns,
        "Project/AWS Ops Agent Constellation.md",
        "# Constellation\n\n기존 노트: [AWS Ops Agent 활용](AWS Ops Agent 활용.md)\n",
    )
    _write(ns, "Project/AWS Ops Agent 활용.md", "# 활용\n")
    vault_index.rebuild_index()

    root = "Project/CCRA.md"
    root_text = ns.read_text(root)
    allowed = vault_share.note_share_allowed_paths(root, root_text)
    assert "Project/AWS Ops Agent Constellation.md" in allowed
    assert "Project/AWS Ops Agent 활용.md" not in allowed

    token = "a" * 22
    rewritten = vault_share.prepare_note_share_markdown(
        root_text,
        token,
        note_path=root,
        root_path=root,
        allowed_paths=allowed,
    )
    assert (
        "/s/"
        + token
        + "/w/Project%2FAWS%20Ops%20Agent%20Constellation.md"
        in rewritten
    )
    assert "AWS Ops Agent Constellation.md)" not in rewritten

    hop = "Project/AWS Ops Agent Constellation.md"
    hop_text = ns.read_text(hop)
    hop_rewritten = vault_share.prepare_note_share_markdown(
        hop_text,
        token,
        note_path=hop,
        root_path=root,
        allowed_paths=allowed,
    )
    assert "AWS Ops Agent 활용.md" in hop_rewritten
    assert "/w/" not in hop_rewritten


def test_public_share_opens_markdown_linked_note(aws):
    ns = aws
    _write(
        ns,
        "Project/CCRA.md",
        "# CCRA\n\n관련 노트: [AWS Ops Agent Constellation](AWS Ops Agent Constellation.md)\n",
    )
    _write(ns, "Project/AWS Ops Agent Constellation.md", "# Constellation\n\nopened\n")
    _write(ns, "Project/Secret.md", "# secret\n")
    vault_index.rebuild_index()

    token = vault_share.create_or_get_share("Project/CCRA.md")["token"]
    app = FastAPI()
    app.include_router(routes_share.public_router)
    client = TestClient(app)

    page = client.get(f"/s/{token}")
    assert page.status_code == 200
    assert (
        f"/s/{token}/w/Project%2FAWS%20Ops%20Agent%20Constellation.md" in page.text
    )

    hop = client.get(
        f"/s/{token}/w/Project%2FAWS%20Ops%20Agent%20Constellation.md"
    )
    assert hop.status_code == 200
    assert "opened" in hop.text

    blocked = client.get(f"/s/{token}/w/Project%2FSecret.md")
    assert blocked.status_code == 404
    assert blocked.json()["detail"] == "Shared note not found"
