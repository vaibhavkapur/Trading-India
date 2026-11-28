"""Document parsers for HTML and plain-text filings.

Each parser reduces a document to headings, paragraphs and tables, then renders one deterministic
*canonical text*. Every citation is a character span of that text, so a quote can be re-derived
from the hash-pinned source bytes at any time. PDF and other formats are reported as unsupported
rather than guessed at.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any, Optional

PARSER_VERSION = "1"
MAX_SPAN = 60
MAX_PASSAGE_CHARS = 800

_HTML_TYPES = {"text/html", "application/xhtml+xml"}
_TEXT_TYPES = {"text/plain", "text/markdown"}
_SEPARATOR_CELL = re.compile(r":?-{3,}:?")


class ParseFailure(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class TableRow:
    index: int
    cells: tuple[str, ...]
    start: int
    end: int


@dataclass(frozen=True)
class Table:
    index: int
    caption: str
    context: tuple[str, ...]  # nearest preceding paragraph or heading, then the nearest heading
    columns: tuple[str, ...]  # one combined header label per column
    rows: tuple[TableRow, ...]


@dataclass(frozen=True)
class Block:
    kind: str  # "heading" | "paragraph" | "table_row"
    start: int
    end: int
    context: str = ""  # extra searchable text that is not part of the citable span


@dataclass
class ParsedDocument:
    canonical_text: str
    blocks: list[Block] = field(default_factory=list)
    tables: list[Table] = field(default_factory=list)


def _clean(text: str) -> str:
    return " ".join(text.replace("\u00a0", " ").split())


def _cell_text(text: str) -> str:
    return _clean(text).replace("|", "/")


def _span(value: Optional[str]) -> int:
    try:
        return max(1, min(MAX_SPAN, int(value or "1")))
    except ValueError:
        return 1


# --- HTML -----------------------------------------------------------------------------------


class _HtmlExtractor(HTMLParser):
    _SKIP = frozenset({"script", "style", "head", "template", "noscript"})
    _HEADINGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
    _BLOCKS = frozenset(
        "p div section article li ul ol body html header footer main blockquote pre dl dt dd hr form".split()
    )

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.elements: list[tuple[Any, ...]] = []
        self._skip = 0
        self._text: list[str] = []
        self._heading: Optional[list[str]] = None
        self._table: Optional[dict[str, Any]] = None
        self._nested = 0
        self._in_thead = False
        self._caption: Optional[list[str]] = None
        self._row: Optional[list[dict[str, Any]]] = None
        self._cell: Optional[dict[str, Any]] = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        if tag in self._SKIP:
            self._skip += 1
            return
        if self._skip:
            return
        if self._table is not None:
            self._table_start(tag, dict(attrs))
        elif tag == "table":
            self._flush()
            self._table = {"caption": "", "rows": []}
        elif tag in self._HEADINGS:
            self._flush()
            self._heading = []
        elif tag in self._BLOCKS:
            self._flush()
        elif tag == "br":
            (self._heading if self._heading is not None else self._text).append(" ")

    def _table_start(self, tag: str, attrs: dict[str, Optional[str]]) -> None:
        if tag == "table":
            self._nested += 1
        elif self._nested:
            if self._cell is not None:
                self._cell["text"].append(" ")
        elif tag == "thead":
            self._in_thead = True
        elif tag == "caption":
            self._caption = []
        elif tag == "tr":
            self._close_row()
            self._row = []
        elif tag in ("td", "th"):
            self._close_cell()
            if self._row is None:
                self._row = []
            self._cell = {
                "text": [],
                "colspan": _span(attrs.get("colspan")),
                "rowspan": _span(attrs.get("rowspan")),
                "header": tag == "th" or self._in_thead,
            }
        elif self._cell is not None:
            self._cell["text"].append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._SKIP:
            self._skip = max(0, self._skip - 1)
            return
        if self._skip:
            return
        if self._table is not None:
            if tag == "table":
                if self._nested:
                    self._nested -= 1
                else:
                    self._finish_table()
            elif self._nested:
                return
            elif tag == "thead":
                self._in_thead = False
            elif tag == "caption" and self._caption is not None:
                self._table["caption"] = _clean("".join(self._caption))
                self._caption = None
            elif tag in ("td", "th"):
                self._close_cell()
            elif tag == "tr":
                self._close_row()
        elif tag in self._HEADINGS and self._heading is not None:
            text = _clean("".join(self._heading))
            self._heading = None
            if text:
                self.elements.append(("heading", text))
        elif tag in self._BLOCKS:
            self._flush()

    def handle_data(self, data: str) -> None:
        if self._skip:
            return
        if self._table is not None:
            if self._cell is not None:
                self._cell["text"].append(data)
            elif self._caption is not None:
                self._caption.append(data)
        elif self._heading is not None:
            self._heading.append(data)
        else:
            self._text.append(data)

    def _flush(self) -> None:
        text = _clean("".join(self._text))
        self._text = []
        if text:
            self.elements.append(("paragraph", text))

    def _close_cell(self) -> None:
        if self._cell is not None and self._row is not None:
            self._cell["text"] = _cell_text("".join(self._cell["text"]))
            self._row.append(self._cell)
        self._cell = None

    def _close_row(self) -> None:
        self._close_cell()
        if self._row and self._table is not None:
            self._table["rows"].append(self._row)
        self._row = None

    def _finish_table(self) -> None:
        self._close_row()
        table, self._table = self._table, None
        self._nested, self._in_thead, self._caption = 0, False, None
        if table and table["rows"]:
            self.elements.append(("table", table["caption"], _expand(table["rows"])))

    def finish(self) -> list[tuple[Any, ...]]:
        self.close()
        if self._table is not None:
            self._finish_table()
        if self._heading is not None:
            text = _clean("".join(self._heading))
            if text:
                self.elements.append(("heading", text))
        self._flush()
        return self.elements


def _expand(rows: list[list[dict[str, Any]]]) -> list[tuple[list[str], bool]]:
    """Resolve colspan/rowspan into a rectangular grid; a row is a header when every cell is one."""
    grid: list[tuple[list[str], bool]] = []
    pending: dict[int, list[Any]] = {}  # column -> [rows remaining, text, is_header]

    def carry(col: int, out: list[str], headers: list[bool]) -> None:
        remaining, text, header = pending[col]
        out.append(text)
        headers.append(header)
        if remaining <= 1:
            del pending[col]
        else:
            pending[col][0] = remaining - 1

    for row in rows:
        out: list[str] = []
        headers: list[bool] = []
        col = 0
        for cell in row:
            while col in pending:
                carry(col, out, headers)
                col += 1
            for _ in range(cell["colspan"]):
                out.append(cell["text"])
                headers.append(cell["header"])
                if cell["rowspan"] > 1:
                    pending[col] = [cell["rowspan"] - 1, cell["text"], cell["header"]]
                col += 1
        while col in pending:
            carry(col, out, headers)
            col += 1
        grid.append((out, bool(headers) and all(headers)))
    return grid


# --- Plain text -----------------------------------------------------------------------------


def _parse_text(text: str) -> list[tuple[Any, ...]]:
    """Headings start with ``#``; pipe-delimited lines form a table; blank lines split paragraphs."""
    elements: list[tuple[Any, ...]] = []
    paragraph: list[str] = []
    lines = text.splitlines()

    def flush() -> None:
        joined = _clean(" ".join(paragraph))
        paragraph.clear()
        if joined:
            elements.append(("paragraph", joined))

    i = 0
    while i < len(lines):
        line = lines[i].strip()
        if not line:
            flush()
        elif line.startswith("|"):
            flush()
            rows: list[list[str]] = []
            header_rows = 0
            while i < len(lines) and lines[i].strip().startswith("|"):
                cells = [_cell_text(c) for c in lines[i].strip().strip("|").split("|")]
                if cells and all(_SEPARATOR_CELL.fullmatch(c) for c in cells):
                    header_rows = header_rows or len(rows)
                else:
                    rows.append(cells)
                i += 1
            if rows:
                header_rows = header_rows or 1
                elements.append(("table", "", [(cells, n < header_rows) for n, cells in enumerate(rows)]))
            continue
        elif line.startswith("#"):
            flush()
            heading = _clean(line.lstrip("#"))
            if heading:
                elements.append(("heading", heading))
        else:
            paragraph.append(line)
        i += 1
    flush()
    return elements


# --- Canonical rendering ----------------------------------------------------------------------


def _passages(text: str, offset: int) -> list[tuple[int, int]]:
    """Split a long paragraph at sentence ends so each passage stays quotable."""
    spans: list[tuple[int, int]] = []
    start = 0
    while len(text) - start > MAX_PASSAGE_CHARS:
        cut = text.rfind(". ", start, start + MAX_PASSAGE_CHARS)
        cut = cut + 1 if cut > start else text.rfind(" ", start, start + MAX_PASSAGE_CHARS)
        if cut <= start:
            cut = start + MAX_PASSAGE_CHARS
        spans.append((offset + start, offset + cut))
        start = cut
        while start < len(text) and text[start] == " ":
            start += 1
    if start < len(text):
        spans.append((offset + start, offset + len(text)))
    return spans


def _render(elements: list[tuple[Any, ...]]) -> ParsedDocument:
    parts: list[str] = []
    position = 0
    document = ParsedDocument(canonical_text="")
    preceding: Optional[str] = None
    last_heading: Optional[str] = None

    def emit(text: str) -> tuple[int, int]:
        nonlocal position
        start = position
        parts.append(text)
        position += len(text)
        return start, position

    for element in elements:
        if element[0] in ("heading", "paragraph"):
            text = element[1]
            start, end = emit(text)
            emit("\n\n")
            if element[0] == "heading":
                document.blocks.append(Block("heading", start, end))
                last_heading = text
            else:
                document.blocks.extend(Block("paragraph", s, e) for s, e in _passages(text, start))
            preceding = text
            continue
        _, caption, grid = element
        index = len(document.tables) + 1
        emit(f"Table {index}: {caption}" if caption else f"Table {index}")
        emit("\n")
        width = max(len(cells) for cells, _ in grid)
        padded = [(list(cells) + [""] * (width - len(cells)), header) for cells, header in grid]
        header_count = 0
        while header_count < len(padded) and padded[header_count][1]:
            header_count += 1
        if header_count == 0 and padded:
            header_count = 1  # no <th> cells: treat the first row as the header
        columns = []
        for col in range(width):
            labels: list[str] = []
            for cells, _ in padded[:header_count]:
                if cells[col] and (not labels or labels[-1] != cells[col]):
                    labels.append(cells[col])
            columns.append(" ".join(labels))
        context = tuple(t for t in dict.fromkeys([preceding, last_heading]) if t)
        searchable = _clean(" ".join([caption, *context]))
        rows: list[TableRow] = []
        for number, (cells, _) in enumerate(padded):
            start, end = emit("| " + " | ".join(cells) + " |")
            emit("\n")
            if number >= header_count:
                rows.append(TableRow(len(rows), tuple(cells), start, end))
                document.blocks.append(Block("table_row", start, end, searchable))
        emit("\n")
        document.tables.append(Table(index, caption, context, tuple(columns), tuple(rows)))
        preceding = None
    document.canonical_text = "".join(parts)
    return document


def parse_document(media_type: str, raw: bytes) -> ParsedDocument:
    """Parse source bytes, or raise :class:`ParseFailure` with a stable diagnostic code."""
    kind = media_type.split(";")[0].strip().lower()
    if kind not in _HTML_TYPES and kind not in _TEXT_TYPES:
        raise ParseFailure(
            "unsupported_media_type", f"no parser is implemented for {kind or 'this media type'}"
        )
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ParseFailure("undecodable_content", "content is not valid UTF-8") from exc
    if "\x00" in text:
        raise ParseFailure("undecodable_content", "content contains NUL characters")
    if kind in _HTML_TYPES:
        extractor = _HtmlExtractor()
        extractor.feed(text)
        elements = extractor.finish()
    else:
        elements = _parse_text(text)
    document = _render(elements)
    if not document.canonical_text.strip():
        raise ParseFailure("empty_document", "no text could be extracted")
    return document
