"""Render chapters as Markdown.

Escaping is deliberately minimal: the files are meant to be read as plain
text by a screen reader, so stray backslashes would be read aloud.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import replace
from typing import Callable

from .model import Break, Chapter, Em, Heading, Link, Para, Redaction, Rule, Strong, Text, norm_url

Resolver = Callable[[str], "str | None"]

_LINE_START = re.compile(r"^(\s*)([#>+\-]|\d+[.)])(\s)")


def _esc(text: str) -> str:
    text = text.replace("*", r"\*").replace("`", r"\`")
    # "<word" would be swallowed as an HTML tag by Markdown renderers.
    return re.sub(r"<(?=[A-Za-z/!?])", r"\\<", text)


def _wrap(marker: str, inner: str) -> str:
    stripped = inner.strip()
    if not stripped:
        return inner
    lead = inner[: len(inner) - len(inner.lstrip())]
    trail = inner[len(inner.rstrip()):]
    return f"{lead}{marker}{stripped}{marker}{trail}"


class Notes:
    """Footnotes holding redacted text; labels are unique within one file."""

    def __init__(self, prefix: str = ""):
        self.prefix = prefix
        self.items: list[tuple[str, str]] = []

    def add(self, text: str) -> str:
        label = f"{self.prefix}{len(self.items) + 1}"
        self.items.append((label, text))
        return label

    def render(self) -> str:
        return "\n".join(f"[^{label}]: Redacted text: {_esc(text)}" for label, text in self.items)


def _punct(c: str) -> bool:
    return unicodedata.category(c)[0] in "PS"


def _bounded(c: str | None) -> bool:
    """CommonMark lets a delimiter next to punctuation work only if its other side is this."""
    return c is None or c.isspace() or _punct(c)


def _flanks(inner: str, prev: str | None, nxt: str | None) -> bool:
    """Would `*inner*` between `prev` and `nxt` parse as emphasis?

    CommonMark's flanking rules: a "*" run touching punctuation on the inside
    must touch space or punctuation on the outside. "word—*Name*" works;
    "*older—*Name" and "*Relic-*class" stay literal asterisks.
    """
    if inner != inner.lstrip():
        prev = " "
    if inner != inner.rstrip():
        nxt = " "
    core = inner.strip()
    # Nested markers join our own into one delimiter run; look past them.
    first, last = core.lstrip("*")[:1], core.rstrip("*")[-1:]
    if not first or not last:
        return False
    return (not _punct(first) or _bounded(prev)) and (not _punct(last) or _bounded(nxt))


def _peel(nodes: list, lead: bool) -> tuple[list, str]:
    """Take punctuation and spaces off the start (or end) of `nodes`, into plain text."""
    nodes = list(nodes)
    taken = ""
    while nodes:
        i = 0 if lead else -1
        n = nodes[i]
        if isinstance(n, Text):
            t = n.text
            k = 0
            while k < len(t) and _bounded(t[k if lead else -1 - k]):
                k += 1
            got, rest = (t[:k], t[k:]) if lead else (t[len(t) - k:], t[: len(t) - k])
            rest_node = replace(n, text=rest) if rest else None
        elif isinstance(n, (Em, Strong)):
            kids, got = _peel(n.children, lead)
            rest_node = replace(n, children=kids) if kids else None
        else:
            break
        if not got:
            break
        taken = taken + got if lead else got + taken
        if rest_node is not None:
            nodes[i] = rest_node
            break
        nodes.pop(i)
    return nodes, taken


def _merge(nodes: list) -> list:
    """Join neighbouring Em/Em and Strong/Strong, which would render as a broken "**" run.

    Italic wrapping only bold becomes bold wrapping italic first, so it can
    join the bold around it: "**The** ***Ship*****’s**" -> "**The *Ship*’s**".
    """
    out: list = []
    for n in nodes:
        if isinstance(n, Em) and len(n.children) == 1 and isinstance(n.children[0], Strong):
            n = Strong([Em(n.children[0].children)])
        if isinstance(n, (Em, Strong)) and out and type(out[-1]) is type(n):
            out[-1] = replace(out[-1], children=out[-1].children + n.children)
        else:
            out.append(n)
    return out


def _unwrap(nodes: list, kind: type) -> list:
    """Drop `kind` nested inside `kind` (italic in italic): Markdown can't nest those cleanly."""
    out: list = []
    for n in nodes:
        if isinstance(n, kind):
            out.extend(_unwrap(n.children, kind))
        elif isinstance(n, (Em, Strong, Link)):
            out.append(replace(n, children=_unwrap(n.children, kind)))
        else:
            out.append(n)
    return out


def _emphasis(n, prev: str | None, nxt: str | None, resolve: Resolver, notes: Notes | None) -> str:
    """Render Em/Strong so the markers really parse as emphasis.

    When the markers would sit between punctuation and a letter, the edge
    punctuation moves outside them; if that can't fix it, the text is kept
    without emphasis rather than with stray asterisks. Emphasis on bare
    punctuation (a lone quote mark) is dropped too.
    """
    marker = "*" if isinstance(n, Em) else "**"
    kids, before, after = _unwrap(n.children, type(n)), "", ""
    probe = render_inlines(kids, resolve)
    if not any(c.isalnum() for c in probe):
        return render_inlines(kids, resolve, notes)
    if not _flanks(probe, prev, nxt):
        kids, before = _peel(kids, lead=True)
        kids, after = _peel(kids, lead=False)
        probe = render_inlines(kids, resolve)
        prev = before[-1] if before else prev
        nxt = after[0] if after else nxt
        if not _flanks(probe, prev, nxt):
            return _esc(before) + render_inlines(kids, resolve, notes) + _esc(after)
    return _esc(before) + _wrap(marker, render_inlines(kids, resolve, notes)) + _esc(after)


def _render_one(n, resolve: Resolver, notes: Notes | None) -> str:
    if isinstance(n, Text):
        return _esc(n.text)
    if isinstance(n, Break):
        return "  \n"
    if isinstance(n, Redaction):
        text = _esc(n.display())
        if n.reveal and notes is not None:
            # A space keeps "[redacted] [^1]" from parsing as a reference link.
            text += f" [^{notes.add(n.reveal)}]"
        return text
    if isinstance(n, (Em, Strong)):
        return _emphasis(n, None, None, resolve, notes)
    if isinstance(n, Link):
        inner = render_inlines(n.children, resolve, notes)
        target = resolve(n.href)
        if target is None:
            return inner
        if re.search(r"[\s()<>]", target):
            target = f"<{target}>"
        return f"[{inner.strip()}]({target})"
    return ""


def render_inlines(nodes: list, resolve: Resolver, notes: Notes | None = None) -> str:
    nodes = _merge(nodes)
    out = ""
    for i, n in enumerate(nodes):
        if isinstance(n, (Em, Strong)):
            # A neighbour's own markers join ours into one run; look past them.
            prev = out.rstrip("*")[-1:]
            nxt = _render_one(nodes[i + 1], resolve, None).lstrip("*")[:1] if i + 1 < len(nodes) else ""
            out += _emphasis(n, prev or None, nxt or None, resolve, notes)
        else:
            out += _render_one(n, resolve, notes)
    return out


def render_blocks(blocks: list, resolve: Resolver, heading_level: int = 2, notes: Notes | None = None) -> str:
    parts: list[str] = []
    for b in blocks:
        if isinstance(b, Rule):
            parts.append("***")
        elif isinstance(b, Heading):
            level = min(6, heading_level + b.level - 1)
            parts.append(f"{'#' * level} {b.text}")
        elif isinstance(b, Para):
            text = render_inlines(b.inlines, resolve, notes).strip()
            if text:
                parts.append(_LINE_START.sub(r"\1\\\2\3", text, count=1))
    return "\n\n".join(parts)


def slugify(title: str) -> str:
    """GitHub-style heading anchor."""
    s = title.strip().lower()
    s = re.sub(r"[^\w\- ]", "", s)
    return s.replace(" ", "-")


def external_only(href: str) -> str | None:
    """Default resolver: drop links to the site, keep other links."""
    return None if norm_url(href) else href


def chapter_markdown(ch: Chapter, resolve: Resolver = external_only, level: int = 1, note_prefix: str = "") -> str:
    notes = Notes(note_prefix)
    body = render_blocks(ch.blocks, resolve, heading_level=level + 1, notes=notes)
    foot = f"\n\n{notes.render()}" if notes.items else ""
    return f"{'#' * level} {ch.title}\n\n{body}{foot}\n"


def single_file(title: str, chapters: list[Chapter]) -> str:
    """One Markdown document; links between included chapters become anchors."""
    anchors: dict[str, str] = {}
    used: dict[str, int] = {}
    for ch in chapters:
        slug = slugify(ch.title) or "chapter"
        n = used.get(slug, 0)
        used[slug] = n + 1
        anchor = slug if n == 0 else f"{slug}-{n}"
        for u in ch.urls():
            anchors.setdefault(norm_url(u) or u, anchor)

    def resolve(href: str) -> str | None:
        n = norm_url(href)
        if n is None:
            return href
        a = anchors.get(n)
        return f"#{a}" if a else None

    parts = [f"# {title}\n"] + [
        chapter_markdown(ch, resolve, level=2, note_prefix=f"c{i}-") for i, ch in enumerate(chapters, 1)
    ]
    return "\n".join(parts)


def folder_resolver(files: dict[str, str]) -> Resolver:
    """Resolver for a folder of chapter files: url -> relative file name."""
    def resolve(href: str) -> str | None:
        n = norm_url(href)
        if n is None:
            return href
        return files.get(n)
    return resolve
