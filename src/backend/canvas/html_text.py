"""Canvas pages and the syllabus body are HTML; ingestion reads Markdown.

A small stdlib converter that keeps what retrieval and the syllabus
readers use (headings, paragraphs, list items, table rows as one line
each) and drops what they cannot (scripts, styles, embedded media).
"""

from __future__ import annotations

import re
from html.parser import HTMLParser

_BLOCK = frozenset(
    {
        "p", "div", "section", "article", "header", "footer", "blockquote",
        "pre", "ul", "ol", "table", "thead", "tbody", "tfoot", "hr", "dl",
    }
)  # fmt: skip
_SKIP = frozenset({"script", "style", "noscript", "iframe", "object", "svg"})
_HEADINGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
_SPACES = re.compile(r"[ \t ]+")
_BLANK_RUNS = re.compile(r"\n{3,}")


class MarkdownParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self._skip = 0
        self._row: list[str] | None = None
        self._cell: list[str] | None = None

    def _text(self, text: str) -> None:
        if self._cell is not None:
            self._cell.append(text)
        else:
            self.out.append(text)

    def _break(self, count: int = 1) -> None:
        if self._cell is None:
            self.out.append("\n" * count)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _SKIP:
            self._skip += 1
        elif self._skip:
            return
        elif tag in _HEADINGS:
            self._break(2)
            self.out.append("#" * int(tag[1]) + " ")
        elif tag == "li":
            self._break()
            self.out.append("- ")
        elif tag == "br":
            self._text(" " if self._cell is not None else "\n")
        elif tag == "tr":
            self._row = []
        elif tag in ("td", "th"):
            self._cell = []
        elif tag == "img":
            alt = dict(attrs).get("alt")
            if alt:
                self._text(f" {alt} ")
        elif tag in _BLOCK:
            self._break(2)

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIP:
            self._skip = max(0, self._skip - 1)
        elif self._skip:
            return
        elif tag in ("td", "th") and self._cell is not None:
            cell = _SPACES.sub(" ", "".join(self._cell)).strip()
            if self._row is not None:
                self._row.append(cell)
            self._cell = None
        elif tag == "tr" and self._row is not None:
            cells = [cell for cell in self._row if cell]
            if cells:
                self.out.append("\n" + " | ".join(cells))
            self._row = None
        elif tag in _HEADINGS or tag in _BLOCK:
            self._break(2)

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self._text(data)

    def markdown(self) -> str:
        lines = [
            _SPACES.sub(" ", line).strip() for line in "".join(self.out).split("\n")
        ]
        return _BLANK_RUNS.sub("\n\n", "\n".join(lines)).strip()


def to_markdown(html: str, *, title: str | None = None) -> str:
    """The readable text of an HTML fragment as Markdown, with an optional
    title heading. Empty when the page has no text."""
    parser = MarkdownParser()
    parser.feed(html or "")
    parser.close()
    body = parser.markdown()
    if not body:
        return ""
    return f"# {title.strip()}\n\n{body}\n" if title and title.strip() else f"{body}\n"
