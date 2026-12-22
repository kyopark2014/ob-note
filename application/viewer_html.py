"""HTML helpers for public markdown share pages.

Note markdown is sanitized before it reaches the page. The only script is the
first-party ``/share-viewer.js`` bundle, which draws ``mermaid`` fences the same
way the note Preview does.
"""

from __future__ import annotations

import html
import mimetypes
import re
import unicodedata
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, unquote, urlsplit


def slugify_heading(text: str) -> str:
    """Match web ``slugifyHeading`` (Unicode letters/numbers/marks + hyphen)."""
    s = unicodedata.normalize("NFC", (text or "").strip()).lower()
    s = re.sub(r"\s+", "-", s)
    out: list[str] = []
    for ch in s:
        if ch == "-":
            out.append(ch)
            continue
        cat = unicodedata.category(ch)
        if cat.startswith("L") or cat.startswith("N") or cat in {"Mn", "Mc", "Me"}:
            out.append(ch)
    return "".join(out) or "section"


def _unique_slugger() -> Callable[[str], str]:
    counts: dict[str, int] = {}

    def slug(text: str) -> str:
        base = slugify_heading(text) or "section"
        n = counts.get(base, 0)
        counts[base] = n + 1
        return base if n == 0 else f"{base}-{n}"

    return slug


def _strip_md_inline(text: str) -> str:
    t = text or ""
    t = re.sub(r"\*\*(.+?)\*\*", r"\1", t)
    t = re.sub(r"`([^`]+)`", r"\1", t)
    t = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", t)
    return t.strip()


_TOC_TITLE_RE = re.compile(
    r"^(목차|contents|table of contents|toc)$",
    re.IGNORECASE,
)


def linkify_toc_in_markdown(text: str) -> str:
    """Turn plain TOC list items into ``[Heading](#slug)`` when they match a heading."""
    lines = (text or "").splitlines()
    headings: list[str] = []
    for line in lines:
        m = re.match(r"^(#{1,6})\s+(.+)$", line.strip())
        if m:
            headings.append(_strip_md_inline(m.group(2)))

    heading_by_key: dict[str, str] = {}
    for h in headings:
        key = unicodedata.normalize("NFC", h.strip().lower())
        heading_by_key.setdefault(key, h)

    out: list[str] = []
    in_toc = False
    toc_level = 0
    for line in lines:
        stripped = line.strip()
        hm = re.match(r"^(#{1,6})\s+(.+)$", stripped)
        if hm:
            level = len(hm.group(1))
            title = _strip_md_inline(hm.group(2))
            if _TOC_TITLE_RE.match(title):
                in_toc = True
                toc_level = level
            elif in_toc and level <= toc_level:
                in_toc = False
            out.append(line)
            continue

        if in_toc:
            lm = re.match(r"^([ \t]*(?:[-*+]|\d+\.))(\s+)(.*)$", line)
            if lm:
                bullet, sp, item = lm.group(1), lm.group(2), lm.group(3).strip()
                # Obsidian same-doc heading: [[#Heading]] or [[#Heading|alias]]
                wiki_heading = re.match(
                    r"^\[\[#([^\]|]+)(?:\|([^\]]+))?\]\]$", item
                )
                if wiki_heading:
                    heading_text = wiki_heading.group(1).strip()
                    alias = (wiki_heading.group(2) or heading_text).strip()
                    key = unicodedata.normalize(
                        "NFC", _strip_md_inline(heading_text).lower()
                    )
                    title = heading_by_key.get(key, heading_text)
                    slug = slugify_heading(title)
                    out.append(f"{bullet}{sp}[{alias}](#{slug})")
                    continue
                if (
                    re.match(r"^\[.+\]\([^)]+\)$", item)
                    or item.startswith("[[")
                    or item.startswith("http://")
                    or item.startswith("https://")
                ):
                    out.append(line)
                    continue
                key = unicodedata.normalize("NFC", _strip_md_inline(item).lower())
                if key in heading_by_key:
                    slug = slugify_heading(heading_by_key[key])
                    out.append(f"{bullet}{sp}[{item}](#{slug})")
                    continue
        out.append(line)
    return "\n".join(out)


def add_heading_ids(html_body: str) -> str:
    """Add unique ``id`` attributes to ``h1``–``h6`` (skip if already present)."""
    slugger = _unique_slugger()

    def repl(match: re.Match[str]) -> str:
        level = match.group(1)
        attrs = match.group(2) or ""
        inner = match.group(3)
        if re.search(r"\bid\s*=", attrs, flags=re.I):
            return match.group(0)
        plain = re.sub(r"<[^>]+>", "", inner)
        plain = html.unescape(plain).strip()
        sid = html.escape(slugger(plain), quote=True)
        return f"<h{level} id=\"{sid}\"{attrs}>{inner}</h{level}>"

    return re.sub(
        r"<h([1-6])(\s[^>]*)?>(.*?)</h\1>",
        repl,
        html_body or "",
        flags=re.IGNORECASE | re.DOTALL,
    )


def _simple_markdown_to_html(text: str) -> str:
    escaped = html.escape(text or "")
    lines = escaped.splitlines()
    out: list[str] = []
    in_code = False
    in_ul = False
    slugger = _unique_slugger()

    def inline_format(line: str) -> str:
        rendered = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", line)
        rendered = re.sub(r"`([^`]+)`", r"<code>\1</code>", rendered)
        rendered = re.sub(
            r"!\[([^\]]*)\]\(([^)\n]+)\)",
            r'<img src="\2" alt="\1" />',
            rendered,
        )
        rendered = re.sub(
            r"\[([^\]]+)\]\(([^)\n]+)\)",
            r'<a href="\2">\1</a>',
            rendered,
        )
        return rendered

    for line in lines:
        if line.strip().startswith("```"):
            if in_code:
                out.append("</code></pre>")
                in_code = False
            else:
                if in_ul:
                    out.append("</ul>")
                    in_ul = False
                out.append("<pre><code>")
                in_code = True
            continue
        if in_code:
            out.append(line + "\n")
            continue
        heading = re.match(r"^(#{1,4})\s+(.*)$", line)
        if heading:
            if in_ul:
                out.append("</ul>")
                in_ul = False
            level = len(heading.group(1))
            inner = inline_format(heading.group(2))
            plain = html.unescape(re.sub(r"<[^>]+>", "", inner)).strip()
            sid = html.escape(slugger(plain), quote=True)
            out.append(f'<h{level} id="{sid}">{inner}</h{level}>')
            continue
        if re.match(r"^[-*]\s+", line):
            if not in_ul:
                out.append("<ul>")
                in_ul = True
            out.append(f"<li>{inline_format(re.sub(r'^[-*]\s+', '', line))}</li>")
            continue
        if in_ul:
            out.append("</ul>")
            in_ul = False
        if not line.strip():
            out.append("")
            continue
        out.append(f"<p>{inline_format(line)}</p>")
    if in_code:
        out.append("</code></pre>")
    if in_ul:
        out.append("</ul>")
    return "\n".join(out)


_VIDEO_SUFFIXES = {".mp4", ".m4v", ".webm"}
_VIDEO_MEDIA = {".mp4": "video/mp4", ".m4v": "video/mp4", ".webm": "video/webm"}
_WIKI_EMBED_RE = re.compile(r"!\[\[([^\]|#]+?)(?:#[^\]|]+)?(?:\|([^\]]+))?\]\]")
_HTML_VIDEO_RE = re.compile(
    r"<video\b([^>]*)>(.*?)</video>|<video\b([^>]*)/?>",
    re.IGNORECASE | re.DOTALL,
)
_HTML_ATTR_RE_TMPL = r"""\b{name}\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>]+))"""


def media_type_for_name(name: str) -> str:
    """MIME type for vault binaries. mp4 is video/mp4 so browsers can play it."""
    ext = Path(name).suffix.lower()
    if ext in _VIDEO_MEDIA:
        return _VIDEO_MEDIA[ext]
    media, _ = mimetypes.guess_type(name)
    return media or "application/octet-stream"


def _html_attr(tag: str, name: str) -> str | None:
    match = re.search(_HTML_ATTR_RE_TMPL.format(name=re.escape(name)), tag, re.IGNORECASE)
    if not match:
        return None
    for group in match.groups():
        if group is not None:
            return html.unescape(group)
    return None


def _video_suffix(ref: str) -> str:
    raw = (ref or "").strip()
    if raw.startswith("<") and raw.endswith(">"):
        raw = raw[1:-1].strip()
    try:
        raw = unquote(raw)
    except Exception:
        pass
    low = raw.lower()
    if low.startswith(("javascript:", "data:", "vbscript:")):
        return ""
    path = raw
    if "://" in raw or raw.startswith("/"):
        split = urlsplit(raw)
        queried = parse_qs(split.query).get("path")
        path = queried[0] if queried else split.path
    path = path.split("?", 1)[0].split("#", 1)[0]
    return Path(path).suffix.lower()


_FENCE_OPEN_RE = re.compile(r"^([ \t]*)(`{3,}|~{3,})")
_LIST_MARKER_RE = re.compile(r"^([ \t]*)([-*+]|\d{1,9}[.)])([ \t]+)")
_TASK_MARKER_RE = re.compile(r"^([ \t]*[-*+][ \t]+)\[([ xX])\]([ \t]+)")
_STRIKE_RE = re.compile(r"~~(?=\S)(.+?)(?<=\S)~~")


def _outside_fenced_code(text: str, line_fn: Callable[[str], str]) -> str:
    """Apply ``line_fn`` to lines outside fenced code blocks."""
    lines = (text or "").splitlines(keepends=True)
    out: list[str] = []
    fence = ""
    for line in lines:
        raw = line.rstrip("\r\n")
        ending = line[len(raw) :]
        opened = _FENCE_OPEN_RE.match(raw)
        if opened:
            marker = opened.group(2)
            if not fence:
                fence = marker
                out.append(line)
                continue
            if marker[0] == fence[0] and len(marker) >= len(fence):
                fence = ""
                out.append(line)
                continue
        if fence:
            out.append(line)
            continue
        out.append(line_fn(raw) + ending)
    return "".join(out)


def normalize_gfm_list_indent(text: str) -> str:
    """Rewrite 2- and 3-space nested lists so the HTML viewer nests them.

    GFM nests by relative indent. A third level can land on a 4-space column,
    which Python-Markdown treats as the same level as a 2-space child.
    """

    # (original indent, rewritten indent) for each open list level
    stack: list[tuple[int, int]] = []

    def rewrite(raw: str) -> str:
        if not raw.strip():
            return raw
        expanded = raw.replace("\t", "    ")
        lead = len(expanded) - len(expanded.lstrip(" "))
        marker = _LIST_MARKER_RE.match(expanded)
        if marker:
            while stack and lead < stack[-1][0]:
                stack.pop()
            if stack and lead == stack[-1][0]:
                rewritten = stack[-1][1]
            else:
                rewritten = 0 if not stack else stack[-1][1] + 4
                stack.append((lead, rewritten))
            return (" " * rewritten) + expanded.lstrip(" ")
        if stack and lead > 0:
            origin, rewritten = stack[0]
            for item_origin, item_rewritten in stack:
                if lead >= item_origin:
                    origin, rewritten = item_origin, item_rewritten
                else:
                    break
            return (" " * (rewritten + (lead - origin))) + expanded.lstrip(" ")
        stack.clear()
        return raw

    return _outside_fenced_code(text, rewrite)


def apply_gfm_share_markup(text: str) -> str:
    """Match note Preview for strikethrough and task-list markers."""

    def rewrite(raw: str) -> str:
        task = _TASK_MARKER_RE.match(raw)
        if task:
            mark = "☑" if task.group(2).lower() == "x" else "☐"
            raw = f"{task.group(1)}{mark}{task.group(3)}{raw[task.end():]}"
        parts = raw.split("`")
        rendered: list[str] = []
        for index, part in enumerate(parts):
            if index % 2 == 1:
                rendered.append(part)
            else:
                rendered.append(_STRIKE_RE.sub(r"<del>\1</del>", part))
        return "`".join(rendered)

    return _outside_fenced_code(text, rewrite)


def _map_outside_code(text: str, fn: Callable[[str], str]) -> str:
    pieces = (text or "").split("```")
    out: list[str] = []
    for index, piece in enumerate(pieces):
        if index % 2 == 1:
            out.append(piece)
            continue
        bits = piece.split("`")
        mapped = [fn(bit) if bit_index % 2 == 0 else bit for bit_index, bit in enumerate(bits)]
        out.append("`".join(mapped))
    return "```".join(out)


def expand_video_markdown(text: str) -> str:
    """Turn ``![[clip.mp4]]`` and ``<video src>`` into markdown images.

    Later HTML rendering promotes those images to ``<video controls>``.
    Non-video wiki embeds are left unchanged.
    """

    def convert(chunk: str) -> str:
        def wiki_repl(match: re.Match[str]) -> str:
            target = (match.group(1) or "").strip()
            if _video_suffix(target) not in _VIDEO_SUFFIXES:
                return match.group(0)
            alias = (match.group(2) or Path(target).name).strip()
            alias = alias.replace("[", "").replace("]", "")
            dest = f"<{target}>" if re.search(r"[\s()]", target) else target
            return f"![{alias}]({dest})"

        def video_repl(match: re.Match[str]) -> str:
            attrs = match.group(1) if match.group(1) is not None else (match.group(3) or "")
            inner = match.group(2) or ""
            src = _html_attr(attrs, "src")
            if not src:
                source = re.search(r"<source\b([^>]*)/?>", inner, re.IGNORECASE)
                if source:
                    src = _html_attr(source.group(1), "src")
            if not src or _video_suffix(src) not in _VIDEO_SUFFIXES:
                return match.group(0)
            src = src.strip()
            dest = f"<{src}>" if re.search(r"[\s()]", src) else src
            return f"![video]({dest})"

        converted = _WIKI_EMBED_RE.sub(wiki_repl, chunk)
        return _HTML_VIDEO_RE.sub(video_repl, converted)

    return _map_outside_code(text or "", convert)


def promote_video_embeds(html_body: str) -> str:
    """Replace ``<img>`` tags that point at mp4/webm with a native player."""

    def repl(match: re.Match[str]) -> str:
        tag = match.group(0)
        src = _html_attr(tag, "src")
        if not src or _video_suffix(src) not in _VIDEO_SUFFIXES:
            return tag
        safe = html.escape(src.strip(), quote=True)
        return (
            f'<video controls playsinline preload="metadata" src="{safe}"></video>'
        )

    return re.sub(r"<img\b[^>]*>", repl, html_body or "", flags=re.IGNORECASE)


# Note HTML stays script-free. Mermaid is drawn by the first-party share viewer.
VIEWER_CSP = (
    "default-src 'none'; script-src 'self'; "
    "style-src 'unsafe-inline' https://fonts.googleapis.com; "
    "font-src https://fonts.gstatic.com; "
    "img-src 'self' data:; media-src 'self'; "
    "base-uri 'none'; form-action 'none'; frame-ancestors 'self'"
)
VIEWER_HEADERS = {
    "Content-Security-Policy": VIEWER_CSP,
    "X-Content-Type-Options": "nosniff",
}
RAW_MEDIA_CSP = "default-src 'none'; style-src 'unsafe-inline'; sandbox"


def sanitize_html(body: str) -> str:
    """Allow-list sanitize rendered markdown. Fails closed (escapes) without nh3."""
    try:
        import nh3  # type: ignore
    except Exception:
        return html.escape(body or "")
    return nh3.clean(
        body or "",
        tags={
            "a", "blockquote", "br", "code", "del", "details", "summary", "em",
            "h1", "h2", "h3", "h4", "h5", "h6", "hr", "img", "li", "ol", "p",
            "pre", "strong", "sub", "sup", "table", "tbody", "td", "th",
            "thead", "tr", "ul",
        },
        attributes={
            "a": {"href", "title"},
            "img": {"src", "alt", "title"},
            "code": {"class"},
            "td": {"align"},
            "th": {"align"},
        },
        url_schemes={"http", "https", "mailto", "wiki"},
        link_rel="noopener noreferrer",
    )


def markdown_to_safe_html(text: str) -> str:
    prepared = linkify_toc_in_markdown(expand_video_markdown(text or ""))
    prepared = apply_gfm_share_markup(normalize_gfm_list_indent(prepared))
    try:
        import markdown as md_lib  # type: ignore

        body = md_lib.markdown(
            prepared,
            extensions=["fenced_code", "tables", "sane_lists"],
            output_format="html5",
        )
    except Exception:
        body = _simple_markdown_to_html(prepared)
    # Raw HTML in notes must never reach the app origin: sanitize first, then
    # add heading ids and promote video <img> tags to <video>.
    return promote_video_embeds(add_heading_ids(sanitize_html(body)))


_WIKI_ANY_RE = re.compile(r"(!)?\[\[([^\]|]*?)(?:\|([^\]]+))?\]\]")
_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg", ".bmp"}


def _rewrite_wiki_for_mcp_preview(text: str) -> str:
    """Turn Obsidian wiki links into markdown the public viewer pipeline understands."""

    def repl(match: re.Match[str]) -> str:
        embed = bool(match.group(1))
        raw = (match.group(2) or "").strip()
        alias = (match.group(3) or "").strip()
        if not raw:
            return match.group(0)
        if raw.startswith("#"):
            heading = raw[1:].strip()
            label = alias or heading
            slug = slugify_heading(heading)
            return f"[{label}](#{slug})"
        note = raw.split("#", 1)[0].strip()
        label = alias or note
        if embed:
            suffix = Path(note).suffix.lower()
            if suffix in _IMAGE_SUFFIXES or suffix in {".mp4", ".webm", ".m4v"}:
                dest = f"<{note}>" if re.search(r"[\s()]", note) else note
                return f"![{label}]({dest})"
            return f"*(embed: {label})*"
        # Cross-note: MCP App resolves via data-wiki after HTML render.
        return f"[{label}](wiki:{note})"

    return _WIKI_ANY_RE.sub(repl, text or "")


def _rewrite_media_src_for_mcp(html_body: str) -> str:
    """Mark relative media ``src`` so the MCP App can hydrate via vault_asset."""

    def rewrite_tag(tag: str, *, video: bool) -> str:
        src = _html_attr(tag, "src")
        if not src:
            return tag
        cleaned = src.strip()
        if (
            cleaned.startswith("http://")
            or cleaned.startswith("https://")
            or cleaned.startswith("data:")
            or cleaned.startswith("blob:")
            or cleaned.startswith("/")
            or cleaned.startswith("#")
        ):
            return tag
        # Drop src so the browser does not request a broken relative URL.
        without_src = re.sub(
            r"""\ssrc\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+)""",
            "",
            tag,
            count=1,
            flags=re.IGNORECASE,
        )
        attr = f' data-vault-src="{html.escape(cleaned, quote=True)}"'
        if video:
            if without_src.endswith("/>"):
                return without_src[:-2] + attr + " />"
            if without_src.endswith(">"):
                return without_src[:-1] + attr + ">"
            return without_src + attr
        # <img ...>
        if without_src.endswith("/>"):
            return without_src[:-2] + attr + " />"
        if without_src.endswith(">"):
            return without_src[:-1] + attr + ">"
        return without_src + attr

    out = re.sub(
        r"<img\b[^>]*>",
        lambda m: rewrite_tag(m.group(0), video=False),
        html_body or "",
        flags=re.IGNORECASE,
    )
    out = re.sub(
        r"<video\b[^>]*>",
        lambda m: rewrite_tag(m.group(0), video=True),
        out,
        flags=re.IGNORECASE,
    )
    # Convert wiki:Note hrefs to data-wiki for the MCP App click handler.
    out = re.sub(
        r'<a\b([^>]*?)href="wiki:([^"]+)"([^>]*)>',
        lambda m: (
            f'<a{m.group(1)}href="#"'
            f' data-wiki="{html.escape(unquote(m.group(2)), quote=True)}"'
            f"{m.group(3)}>"
        ),
        out,
        flags=re.IGNORECASE,
    )
    return out


def build_mcp_note_html(
    text: str,
    *,
    note_path: str = "",
    url_for_asset: "Callable[[str, str], str] | None" = None,
) -> str:
    """Same rendering pipeline as public ``/s/{token}`` share pages, for MCP Apps.

    With ``note_path`` + ``url_for_asset(doc, rel)`` relative images/videos get the same
    rewrite as a public share, but each URL comes from ``url_for_asset`` (a short-lived
    signed link) so the iframe loads them directly from ob-note. Without them, relative
    media falls back to ``data-vault-src`` (hydrated through the vault_asset tool).
    """
    from urllib.parse import unquote

    prepared = _rewrite_wiki_for_mcp_preview(text or "")
    if note_path and url_for_asset is not None:
        from application import vault_share

        sentinel = "__mcp_preview__"
        prepared = vault_share.rewrite_md_assets_for_note_share(
            prepared, sentinel, doc_path=note_path
        )
        prepared = re.sub(
            rf"/s/{sentinel}/raw\?doc=([^&\s)>\"']+)&path=([^&\s)>\"']+)",
            lambda m: url_for_asset(unquote(m.group(1)), unquote(m.group(2))),
            prepared,
        )
    body = markdown_to_safe_html(prepared)
    return _rewrite_media_src_for_mcp(body)


_VIEWER_FONT_LINKS = """
  <link rel="preconnect" href="https://fonts.googleapis.com" />
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
  <link href="https://fonts.googleapis.com/css2?family=Mona+Sans:wght@400;500;600&display=swap" rel="stylesheet" />
"""

_MARKDOWN_BODY_CSS = """
    .markdown-body {
      background: transparent;
      color: var(--text);
      font-family: "Mona Sans", -apple-system, BlinkMacSystemFont, "Segoe UI", "Noto Sans",
        "Apple SD Gothic Neo", Helvetica, Arial, sans-serif;
      font-size: 16px;
      line-height: 1.5;
      overflow-wrap: anywhere;
      word-break: break-word;
    }
    .markdown-body h1, .markdown-body h2, .markdown-body h3,
    .markdown-body h4, .markdown-body h5, .markdown-body h6 {
      font-weight: 600;
      line-height: 1.25;
      margin: 1.5rem 0 1rem;
      scroll-margin-top: 64px;
    }
    .markdown-body h1 {
      font-size: 2em;
      border-bottom: 1px solid var(--border);
      padding-bottom: 0.3em;
    }
    .markdown-body h2 {
      font-size: 1.5em;
      border-bottom: 1px solid var(--border);
      padding-bottom: 0.3em;
    }
    .markdown-body h3 { font-size: 1.25em; }
    .markdown-body h4, .markdown-body h5, .markdown-body h6 { font-size: 1rem; }
    .markdown-body p { margin: 1em 0; }
    .markdown-body ul, .markdown-body ol {
      margin: 1em 0;
      padding-left: 2em;
    }
    .markdown-body li + li { margin-top: 0.25em; }
    .markdown-body li > ul, .markdown-body li > ol { margin: 0.25em 0 0; }
    .markdown-body img,
    .markdown-body video {
      max-width: 100%;
      height: auto;
      border-radius: 6px;
      margin: 0.6em 0;
      display: block;
    }
    .markdown-body video {
      width: 100%;
      max-height: 70vh;
      background: #000;
    }
    .markdown-body code,
    .markdown-body pre {
      font-family: ui-monospace, SFMono-Regular, "SF Mono", Menlo, Consolas, "Liberation Mono", monospace;
    }
    .markdown-body code {
      font-size: 0.85em;
      background: var(--bg-elevated);
      padding: 0.2em 0.4em;
      border-radius: 6px;
    }
    .markdown-body pre {
      overflow: auto;
      padding: 14px 16px;
      border-radius: 6px;
      background: var(--bg-elevated);
      font-size: 13.6px;
      line-height: 1.45;
      margin: 0 0 1rem;
    }
    .markdown-body pre code {
      background: transparent;
      padding: 0;
      font-size: 100%;
    }
    .markdown-body table {
      border-collapse: collapse;
      width: 100%;
      max-width: 100%;
      table-layout: auto;
      margin: 0 0 1rem;
      font-size: 1em;
    }
    .markdown-body th, .markdown-body td {
      border: 1px solid var(--border);
      padding: 6px 13px;
      text-align: left;
      vertical-align: top;
      white-space: normal;
      overflow-wrap: anywhere;
      word-break: break-word;
    }
    .markdown-body th { font-weight: 600; text-align: center; }
    .markdown-body tbody tr:nth-child(even) td { background: var(--bg-elevated); }
    .markdown-body a {
      color: var(--link);
      text-decoration: underline;
      text-underline-offset: 0.2em;
    }
    .markdown-body blockquote {
      margin: 1em 0;
      padding: 0.2em 0 0.2em 1em;
      border-left: 3px solid var(--border);
      color: var(--text-muted);
    }
    .markdown-body hr {
      border: none;
      border-top: 1px solid var(--border);
      margin: 1.4em 0;
    }
    .markdown-body .mermaid-block {
      margin: 0.75em 0;
      padding: 0;
      max-width: 100%;
      overflow: visible;
      background: transparent;
      border: none;
      text-align: center;
    }
    .markdown-body .mermaid-block.mermaid-error,
    .markdown-body .mermaid-block.mermaid-loading {
      padding: 12px 14px;
      border-radius: 8px;
      border: 1px solid var(--border);
      background: var(--bg-elevated);
      text-align: left;
    }
    .markdown-body .mermaid-block svg {
      display: block;
      width: auto;
      max-width: 100%;
      height: auto;
      margin-left: auto;
      margin-right: auto;
      overflow: visible;
      background: transparent;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    }
    .markdown-body .mermaid-block svg rect.background { fill: transparent; }
    .markdown-body .mermaid-block svg .edgeLabel rect {
      stroke: none;
      fill: var(--bg);
    }
    .markdown-body .mermaid-loading {
      color: var(--text-muted);
      font-size: 0.9em;
    }
    .markdown-body .mermaid-error-msg {
      margin: 0 0 8px;
      color: var(--danger);
      font-size: 0.85em;
    }
"""


def _share_viewer_script_tag() -> str:
    dist = Path(__file__).resolve().parent.parent / "web" / "dist" / "share-viewer.js"
    version = int(dist.stat().st_mtime) if dist.is_file() else 0
    return (
        f'<script type="module" src="/share-viewer.js?v={version}"></script>'
    )


def build_markdown_viewer_page(
    file_name: str,
    text: str,
    *,
    topbar_right_html: str = "",
) -> str:
    title = html.escape(file_name)
    body_inner = markdown_to_safe_html(text)
    script = _share_viewer_script_tag()
    return f"""<!DOCTYPE html>
<html lang="ko">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{title}</title>
  {_VIEWER_FONT_LINKS}
  <style>
    :root {{
      color-scheme: light dark;
      --bg: #1e1e1e;
      --bg-elevated: #262626;
      --border: #333333;
      --text: #dadada;
      --text-muted: #999999;
      --link: #58a6ff;
      --danger: #e25555;
    }}
    body {{
      margin: 0;
      background: var(--bg);
      color: var(--text);
      font-family: "Mona Sans", -apple-system, BlinkMacSystemFont, "Segoe UI", "Noto Sans",
        "Apple SD Gothic Neo", Helvetica, Arial, sans-serif;
    }}
    .topbar {{
      position: sticky; top: 0; z-index: 2;
      display: flex; align-items: center; justify-content: space-between; gap: 12px;
      padding: 10px 20px;
      border-bottom: 1px solid var(--border);
      background: color-mix(in srgb, var(--bg) 92%, transparent);
      backdrop-filter: blur(8px);
    }}
    .topbar h1 {{
      margin: 0; font-size: 14px; font-weight: 600;
      overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
    }}
    .topbar-actions {{
      display: flex; align-items: center; gap: 14px; flex-shrink: 0;
    }}
    .topbar a.action {{
      color: var(--link); text-decoration: none; font-size: 13px; white-space: nowrap;
    }}
    .topbar a.action:hover {{ text-decoration: underline; }}
    .wrap {{
      box-sizing: border-box;
      max-width: 1012px;
      margin: 0 auto;
      padding: 28px 32px 80px;
    }}
    {_MARKDOWN_BODY_CSS}
    @media (prefers-color-scheme: light) {{
      :root {{
        --bg: #ffffff;
        --bg-elevated: #f7f7f9;
        --border: #e2e2e8;
        --text: #0d0d0d;
        --text-muted: #8a8a93;
        --link: #4493f8;
        --danger: #e03131;
      }}
    }}
  </style>
</head>
<body>
  <div class="topbar">
    <h1>{title}</h1>
    <div class="topbar-actions">{topbar_right_html}</div>
  </div>
  <div class="wrap">
    <article class="markdown-body">{body_inner}</article>
  </div>
  {script}
</body>
</html>
"""


def build_folder_share_page(
    folder_title: str,
    notes: list[dict[str, str]],
    *,
    topbar_right_html: str = "",
) -> str:
    """Public index listing direct markdown notes under a shared folder.

    ``notes`` items: ``{"name": display stem or filename, "url": "/s/.../n/..."}``.
    """
    title = html.escape(folder_title)
    if notes:
        items_html = []
        for note in notes:
            name = html.escape(note.get("name") or "")
            href = html.escape(note.get("url") or "", quote=True)
            items_html.append(
                f'<li class="share-note-item">'
                f'<a class="share-note-link" href="{href}">{name}</a>'
                f"</li>"
            )
        list_html = '<ul class="share-note-list">' + "\n".join(items_html) + "</ul>"
    else:
        list_html = (
            '<p class="share-empty">이 폴더에 공유할 마크다운 노트가 없습니다.</p>'
        )
    return f"""<!DOCTYPE html>
<html lang="ko">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{title}</title>
  <style>
    :root {{ color-scheme: light dark; }}
    body {{
      margin: 0;
      background: #0d1117;
      color: #e6edf3;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif;
    }}
    .topbar {{
      position: sticky; top: 0; z-index: 2;
      display: flex; align-items: center; justify-content: space-between; gap: 12px;
      padding: 10px 20px;
      border-bottom: 1px solid #30363d;
      background: rgba(13, 17, 23, 0.92);
      backdrop-filter: blur(8px);
    }}
    .topbar h1 {{
      margin: 0; font-size: 14px; font-weight: 600;
      overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
    }}
    .topbar-actions {{
      display: flex; align-items: center; gap: 14px; flex-shrink: 0;
    }}
    .wrap {{
      box-sizing: border-box;
      max-width: 720px;
      margin: 0 auto;
      padding: 28px 20px 64px;
    }}
    .share-intro {{
      margin: 0 0 20px;
      color: #8b949e;
      font-size: 13px;
    }}
    .share-note-list {{
      list-style: none;
      margin: 0;
      padding: 0;
      border: 1px solid #30363d;
      border-radius: 10px;
      overflow: hidden;
    }}
    .share-note-item {{
      border-bottom: 1px solid #30363d;
    }}
    .share-note-item:last-child {{ border-bottom: none; }}
    .share-note-link {{
      display: block;
      padding: 14px 16px;
      color: #58a6ff;
      text-decoration: none;
      font-size: 15px;
      font-weight: 500;
    }}
    .share-note-link:hover {{
      background: rgba(56, 139, 253, 0.08);
      text-decoration: underline;
    }}
    .share-empty {{
      margin: 0;
      padding: 24px 16px;
      color: #8b949e;
      font-size: 14px;
      text-align: center;
      border: 1px dashed #30363d;
      border-radius: 10px;
    }}
    @media (prefers-color-scheme: light) {{
      body {{ background: #ffffff; color: #1f2328; }}
      .topbar {{ background: rgba(255,255,255,0.92); border-bottom-color: #d0d7de; }}
      .share-intro {{ color: #656d76; }}
      .share-note-list {{ border-color: #d0d7de; }}
      .share-note-item {{ border-bottom-color: #d0d7de; }}
      .share-note-link:hover {{ background: rgba(9, 105, 218, 0.06); }}
      .share-empty {{ color: #656d76; border-color: #d0d7de; }}
    }}
  </style>
</head>
<body>
  <div class="topbar">
    <h1>{title}</h1>
    <div class="topbar-actions">{topbar_right_html}</div>
  </div>
  <div class="wrap">
    <p class="share-intro">Shared folder — direct notes only</p>
    {list_html}
  </div>
</body>
</html>
"""


def build_text_viewer_page(
    file_name: str,
    text: str,
    *,
    as_markdown: bool,
    download_href: str = "",
) -> str:
    """CSP-safe text/markdown viewer for Load-files ``/api/files/view``."""
    download_link = ""
    if download_href:
        download_link = (
            f'<a class="action" href="{html.escape(download_href, quote=True)}">'
            "Download</a>"
        )
    if as_markdown:
        return build_markdown_viewer_page(
            file_name, text, topbar_right_html=download_link
        )

    title = html.escape(file_name)
    body_inner = f'<pre class="code">{html.escape(text)}</pre>'
    return f"""<!DOCTYPE html>
<html lang="ko">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{title}</title>
  <style>
    :root {{ color-scheme: light dark; }}
    body {{
      margin: 0;
      background: #0d1117;
      color: #e6edf3;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif;
    }}
    .topbar {{
      position: sticky; top: 0; z-index: 2;
      display: flex; align-items: center; justify-content: space-between; gap: 12px;
      padding: 10px 20px;
      border-bottom: 1px solid #30363d;
      background: rgba(13, 17, 23, 0.92);
      backdrop-filter: blur(8px);
    }}
    .topbar h1 {{
      margin: 0; font-size: 14px; font-weight: 600;
      overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
    }}
    .topbar a.action {{
      color: #58a6ff; text-decoration: none; font-size: 13px; white-space: nowrap;
    }}
    .wrap {{
      box-sizing: border-box;
      max-width: 980px;
      margin: 0 auto;
      padding: 24px 20px 64px;
    }}
    pre.code {{
      margin: 0;
      white-space: pre-wrap;
      word-break: break-word;
      font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
      font-size: 13px;
      line-height: 1.5;
    }}
    @media (prefers-color-scheme: light) {{
      body {{ background: #ffffff; color: #1f2328; }}
      .topbar {{ background: rgba(255,255,255,0.92); border-bottom-color: #d0d7de; }}
    }}
  </style>
</head>
<body>
  <div class="topbar">
    <h1>{title}</h1>
    {download_link}
  </div>
  <div class="wrap">
    <article>{body_inner}</article>
  </div>
</body>
</html>
"""
