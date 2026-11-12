"""Import a documentation website from its HTML pages: normalize, split into sections.

The site's own structure is the chunking: a page's <h1> is its title, and each
<section id="..."> with its <h2> heading is one section. Text is the visible text of the
section, whitespace folded; scripts, styles, navigation and headers are skipped. A page
without sections is not imported (an index or a redirect has nothing to answer from).

Pages are read from the folder the deployment serves the site from, so the agent knows
exactly the pages a visitor can open, and `path` is the URL path a visitor opens.
"""

import hashlib
import re
from html.parser import HTMLParser
from pathlib import Path
from typing import Literal

from vagent.domain.docs import DocsLibrary, DocsPage, DocsSection

_SKIP = frozenset({"script", "style", "nav", "header", "footer", "template"})


class _Page(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.lang = "en"
        self.title = ""
        self.sections: list[tuple[str, str, list[str]]] = []  # anchor, heading, text parts
        self._skip = 0
        self._in: str | None = None  # "h1", "h2" or None
        self._section: tuple[str, str, list[str]] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag == "html" and values.get("lang") in ("ar", "en"):
            self.lang = str(values["lang"])
        if tag in _SKIP:
            self._skip += 1
        elif tag == "section" and values.get("id"):
            self._section = (str(values["id"]), "", [])
            self.sections.append(self._section)
        elif tag in ("h1", "h2"):
            self._in = tag

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIP:
            self._skip = max(self._skip - 1, 0)
        elif tag == "section":
            self._section = None
        elif tag in ("h1", "h2"):
            self._in = None
        elif tag in ("p", "li", "br") and self._section:
            self._section[2].append(" ")

    def handle_data(self, data: str) -> None:
        if self._skip:
            return
        if self._in == "h1":
            self.title += data
        elif self._in == "h2" and self._section:
            anchor, heading, parts = self._section
            self._section = (anchor, heading + data, parts)
            self.sections[-1] = self._section
        elif self._section:
            self._section[2].append(data)


def _fold(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def read_page(html: str, path: str) -> DocsPage | None:
    parser = _Page()
    parser.feed(html)
    sections = tuple(
        DocsSection(anchor=anchor, heading=_fold(heading), text=_fold("".join(parts)))
        for anchor, heading, parts in parser.sections
        if _fold("".join(parts))
    )
    if not sections:
        return None
    lang: Literal["ar", "en"] = "ar" if parser.lang == "ar" else "en"
    return DocsPage(path=path, lang=lang, title=_fold(parser.title), sections=sections)


def read_docs_site(root: Path, base_path: str) -> DocsLibrary:
    """Every HTML page under `root`, as served under `base_path` (e.g. /docs)."""
    pages: list[DocsPage] = []
    digest = hashlib.sha256()
    for file in sorted(root.rglob("*.html")):
        html = file.read_text(encoding="utf-8")
        digest.update(file.relative_to(root).as_posix().encode() + b"\0" + html.encode())
        path = f"{base_path.rstrip('/')}/{file.relative_to(root).as_posix()}"
        page = read_page(html, path)
        if page is not None:
            pages.append(page)
    if not pages:
        raise ValueError(f"no documentation pages with sections under {root}")
    return DocsLibrary(
        source=f"site:{base_path}", version=digest.hexdigest()[:12], pages=tuple(pages)
    )
