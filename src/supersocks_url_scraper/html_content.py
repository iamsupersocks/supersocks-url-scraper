"""Keep tables and dates of HTML pages, and tell when a read is incomplete.

Article extractors drop ``<table>`` and often ``<time>``. ``prepare_markup`` keeps the
dates and swaps each data table for a marker paragraph; ``merge_tables`` puts the
tables back as Markdown. The text read without markers is the reference: placing a
table never costs a sentence. Pages without tables or dates are untouched.

The completeness checks only use the standard library, so they also work in the
dependency-free install.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from html import unescape
from html.parser import HTMLParser
from typing import Any
from urllib.parse import parse_qsl, urljoin, urlsplit

JS_REASON = "page content is built by JavaScript"

_NEEDS_PREPARE = re.compile(r"<(?:table|time)\b", re.I)
_MARKER = "zqkepttable{:06d}zq"
_MARKER_RE = re.compile(r"[ \t]*zqkepttable(\d{6})zq[ \t]*")
_BLOCKS = {
    "address", "article", "blockquote", "br", "caption", "dd", "div", "dl", "dt", "figcaption", "figure", "h1", "h2",
    "h3", "h4", "h5", "h6", "hr", "li", "ol", "p", "pre", "section", "table", "tbody", "td", "tfoot", "th", "thead",
    "tr", "ul",
}
_SKIPPED_IN_CELLS = {"script", "style", "noscript", "template", "button", "select", "textarea", "svg"}
_CHROME_TAGS = {"nav", "header", "footer"}
_NOISE_CLASS = re.compile(r"(?:^|[\s_-])(?:navbox|navigation|calendar|datepicker|breadcrumbs?)(?:$|[\s_-])", re.I)
_CONSENT_NAME = re.compile(r"cookie|consent|gdpr|rgpd|onetrust|didomi|tarteaucitron", re.I)
_MAX_SPAN = 200
_MAX_REPEATS = 100_000
_LAYOUT_CELL_CHARS = 1500


@dataclass(slots=True)
class PreparedMarkup:
    markup: str
    marked: str = ""
    tables: list[str] = field(default_factory=list)
    tables_read: bool = True


# --- tables and dates -------------------------------------------------------


def prepare_markup(markup: str) -> PreparedMarkup:
    """Return markup whose dates survive extraction and whose data tables are set aside."""
    if not _NEEDS_PREPARE.search(markup):
        return PreparedMarkup(markup)
    try:
        from lxml import html as lxml_html
    except ImportError:
        return PreparedMarkup(markup, tables_read=False)
    try:
        root = lxml_html.document_fromstring(re.sub(r"^\s*<\?xml[^>]*\?>", "", markup))
        for node in list(root.iter("time")):
            if not "".join(node.itertext()).strip() and node.get("datetime"):
                node.text = node.get("datetime")
            node.tag = "span"
        dated = lxml_html.tostring(root, encoding="unicode") if "<time" in markup.lower() else markup
        tables: list[str] = []
        for table in list(root.iter("table")):
            if any(parent.tag == "table" and not _is_layout(parent) for parent in table.iterancestors()):
                continue  # its text belongs to a cell of the outer data table
            if _is_noise(table) or _is_layout(table):
                continue
            rendered = _render_table(table)
            if not rendered:
                continue
            marker = lxml_html.Element("p")
            marker.text = _MARKER.format(len(tables))
            marker.tail, table.tail = table.tail, None
            table.getparent().replace(table, marker)
            tables.append(rendered)
        marked = lxml_html.tostring(root, encoding="unicode") if tables else ""
        return PreparedMarkup(dated, marked, tables)
    except Exception:
        return PreparedMarkup(markup, tables_read=False)


def merge_tables(reference: str, marked: str, tables: list[str]) -> str:
    """Return the reference text plus every table, in place when that loses no text."""
    placed: set[int] = set()

    def put(match: re.Match[str]) -> str:
        index = int(match.group(1))
        if index >= len(tables) or index in placed:
            return ""
        placed.add(index)
        return f"\n{tables[index]}\n"

    text = _MARKER_RE.sub(put, marked)
    left = [table for index, table in enumerate(tables) if index not in placed]
    merged = _join_blocks([text, *left])
    expected = _words(reference)
    if sum((expected - _words(merged)).values()) <= max(3, sum(expected.values()) // 500):
        return merged
    known = _flat(reference)
    return _join_blocks([reference, *(table for table in tables if not _holds_table(known, table))])


def _join_blocks(blocks: list[str]) -> str:
    return re.sub(r"\n{3,}", "\n\n", "\n\n".join(block.strip("\n") for block in blocks if block.strip())).strip()


def _words(text: str) -> Counter[str]:
    return Counter(re.findall(r"\w+", text))


def _flat(text: str) -> str:
    return re.sub(r"\W+", "", text)


def _holds_table(known: str, table: str) -> bool:
    return all(_flat(cell) in known for line in table.splitlines() for cell in re.split(r"(?<!\\)\|", line))


def without_table_rows(text: str) -> str:
    return "\n".join(line for line in text.splitlines() if not line.startswith("|")).strip()


def text_for_summary(text: str) -> str:
    """Summaries are made from sentences; use table rows only when there is little else."""
    prose = without_table_rows(text)
    if len(prose) >= 200 or prose == text.strip():
        return prose
    rows = (line.strip("| ") for line in text.splitlines() if not re.fullmatch(r"[|\s-]+", line))
    return "\n".join(row for row in rows if row)


def _own_rows(table: Any) -> list[Any]:
    return [row for row in table.iter("tr") if next(row.iterancestors("table"), None) is table]


def _cells(row: Any) -> list[Any]:
    return [cell for cell in row if cell.tag in {"td", "th"}]


def _is_noise(table: Any) -> bool:
    for node in (table, *table.iterancestors()):
        if node.tag in {"html", "body"}:
            break
        if _CONSENT_NAME.search(f"{node.get('class') or ''} {node.get('id') or ''}"):
            return True
        if node.tag in _CHROME_TAGS or node.get("role") == "navigation":
            # A <header> inside the article may hold a fact sheet; the site banner may not.
            if node.tag == "header" and any(parent.tag in {"article", "main"} for parent in node.iterancestors()):
                continue
            return True
    if _NOISE_CLASS.search(f"{table.get('class') or ''} {table.get('id') or ''}"):
        return True
    total = len("".join(table.itertext()).split())
    linked = sum(len("".join(link.itertext()).split()) for link in table.iter("a"))
    return total > 0 and linked == total and not any(True for _ in table.iter("th"))


def _is_layout(table: Any) -> bool:
    """A table that arranges the page rather than data; the extractor handles it as before."""
    cells = [cell for row in _own_rows(table) for cell in _cells(row)]
    if any(len(" ".join("".join(cell.itertext()).split())) > _LAYOUT_CELL_CHARS for cell in cells):
        return True
    has_header = any(cell.tag == "th" for cell in cells) or table.find("caption") is not None
    return not has_header and next(table.iterdescendants("table"), None) is not None


def _cell_text(cell: Any) -> str:
    parts: list[str] = []

    def walk(node: Any) -> None:
        tag = node.tag if isinstance(node.tag, str) else ""
        if tag and tag not in _SKIPPED_IN_CELLS and not _is_hidden(node.attrib):
            if tag == "li" and node.getprevious() is not None:
                parts.append("; ")
            elif tag in _BLOCKS:
                parts.append(" ")
            parts.append(node.text or "")
            for child in node:
                walk(child)
                parts.append(child.tail or "")
            if tag in _BLOCKS:
                parts.append(" ")

    walk(cell)
    return re.sub(r"\s+([;,.])", r"\1", " ".join("".join(parts).split())).replace("|", "\\|")


def _span(cell: Any, name: str) -> int:
    try:
        return max(1, min(int(cell.get(name) or 1), _MAX_SPAN))
    except ValueError:
        return 1


def _render_table(table: Any) -> str:
    """Render a data table as Markdown. Merged cells are repeated so each row stands alone."""
    header: list[list[str]] = []
    body: list[list[str]] = []
    pending: dict[int, tuple[int, str]] = {}
    repeats = 0
    for row in _own_rows(table):
        cells = _cells(row)
        if not cells:
            continue
        is_header = not body and (row.getparent().tag == "thead" or all(cell.tag == "th" for cell in cells))
        full_width = len(cells) == 1 and not pending
        if full_width and row.getparent().tag != "thead":
            is_header = False  # a title across the table, not column names
        line: list[str] = []

        def fill_pending() -> None:
            while len(line) in pending:
                left, value = pending.pop(len(line))
                if left > 1:
                    pending[len(line)] = (left - 1, value)
                line.append(value)

        for cell in cells:
            fill_pending()
            value = _cell_text(cell)
            rowspan = _span(cell, "rowspan")
            for offset in range(1 if full_width else _span(cell, "colspan")):
                repeats += rowspan - 1
                if rowspan > 1 and repeats <= _MAX_REPEATS:
                    pending[len(line)] = (rowspan - 1, value if len(value) <= 300 else "")
                line.append(value if is_header or offset == 0 else "")
        fill_pending()
        if any(line):
            (header if is_header else body).append(line)
    if not header and not body:
        return ""
    if not body:
        header, body = [], header
    width = max(len(line) for line in (*header, *body))
    names = [
        " - ".join(dict.fromkeys(line[index] for line in header if index < len(line) and line[index]))
        for index in range(width)
    ]
    while width > 1 and not names[width - 1] and all(len(line) < width or not line[width - 1] for line in body):
        width -= 1
    if width == 1:  # a framed text or a plain list, not a grid
        return "\n".join(line[0] for line in (names, *body) if line[0])
    lines = [names, ["---"] * width, *body]
    rendered = "\n".join("| " + " | ".join((line + [""] * width)[:width]) + " |" for line in lines)
    caption = table.find("caption")
    title = _cell_text(caption) if caption is not None else ""
    return f"{title}\n{rendered}" if title else rendered


# --- completeness -----------------------------------------------------------

_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
_NOT_CONTENT = {"head", "nav", "header", "footer", "aside", "script", "style", "noscript", "template", "form", "a", "svg"}
_NOT_CONTENT_NAME = re.compile(
    r"cookie|consent|gdpr|rgpd|modal|dialog|popup|comment|repl(?:y|ies)|related|sidebar|menu|breadcrumb|banner|disclaimer",
    re.I,
)
_APP_ROOT = {"root", "app", "__next", "__nuxt", "___gatsby", "app-root", "react-root", "main-app", "q-app"}
_NEEDS_JS = re.compile(
    r"(?:enable|activate|requires?|without|need)\b[^.]{0,40}\bjavascript|javascript\b[^.]{0,40}\b(?:enabled|required|disabled)"
    r"|(?:activer|activez|nécessite|sans)\b[^.]{0,40}\bjavascript|javascript\b[^.]{0,40}\b(?:activé|désactivé|requis)",
    re.I,
)
_WRITES_HTML = re.compile(
    r"(?:document\.write(?:ln)?\s*\(|innerHTML\s*\+?=|insertAdjacentHTML\s*\(|\.(?:append|html)\s*\()"
    r"[^;<]{0,200}[\"'`]\s*<(?!/?script|/?iframe|/?img|/?link|/?style)[a-z]",
    re.I,
)
_JS_STRING = re.compile(r'"((?:[^"\\\n]|\\.){30,})"|\'((?:[^\'\\\n]|\\.){30,})\'')


def _is_hidden(attrs: Any) -> bool:
    style = (attrs.get("style") or "").replace(" ", "").lower()
    return "hidden" in attrs or (attrs.get("aria-hidden") or "").lower() == "true" or "display:none" in style


class _PageScan(HTMLParser):
    """One pass over the page: how much text a reader would see, and how it is produced."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.visible = 0
        self.sentences = 0
        self.tables = 0
        self.noscript = ""
        self.inline_scripts: list[str] = []
        self.external_scripts = 0
        self.empty_app_root = False
        self._stack: list[tuple[str, bool, int | None]] = []
        self._open: Counter[str] = Counter()
        self._seen = 0
        self._json_script = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {key: value or "" for key, value in attrs}
        if tag == "script":
            self._json_script = "json" in values.get("type", "")
            self.external_scripts += bool(values.get("src"))
        if tag in {"td", "th"} and not self._skipping():
            self.tables += 1
        if tag in _VOID:
            return
        name = f"{values.get('class', '')} {values.get('id', '')}"
        skipped = self._skipping() or tag in _NOT_CONTENT or _is_hidden(values)
        if tag not in {"html", "body", "main", "article"}:
            skipped = skipped or bool(_NOT_CONTENT_NAME.search(name))
        is_root = values.get("id", "").lower() in _APP_ROOT or tag == "app-root"
        self._stack.append((tag, skipped, self._seen if is_root else None))
        self._open[tag] += 1

    def handle_endtag(self, tag: str) -> None:
        if not self._open[tag]:
            return
        while self._stack:
            name, _, root_start = self._stack.pop()
            self._open[name] -= 1
            if root_start == self._seen:
                self.empty_app_root = True
            if name == tag:
                return

    def handle_data(self, data: str) -> None:
        if self._open["script"]:
            if not self._json_script:
                self.inline_scripts.append(data)
            return
        if self._open["style"] or self._open["head"]:
            return
        text = " ".join(data.split())
        if self._open["noscript"]:
            self.noscript += f" {text}"
            return
        self._seen += len(text)
        if not self._skipping():
            self.visible += len(text)
            self.sentences += len(text) >= 40

    def _skipping(self) -> bool:
        return bool(self._stack) and self._stack[-1][1]


def scan_page(markup: str) -> _PageScan:
    scan = _PageScan()
    try:
        scan.feed(markup)
        scan.close()
    except Exception:
        pass  # a broken page must not break the read; keep what was seen
    return scan


def _size(text: str) -> int:
    return len(" ".join(text.split()))


def needs_javascript(markup: str, text: str) -> bool:
    """True when almost nothing was read and the page shows that scripts write its content."""
    size = _size(text)
    if size >= 200 or "<script" not in markup.lower():
        return False
    scan = scan_page(markup)
    if scan.empty_app_root and (scan.external_scripts or scan.inline_scripts):
        return True
    if scan.sentences:
        return False
    if _NEEDS_JS.search(scan.noscript) and "comment" not in scan.noscript.lower():
        return True
    if not any(_WRITES_HTML.search(script) for script in scan.inline_scripts):
        return False
    held = sum(
        len(value)
        for script in scan.inline_scripts
        for pair in _JS_STRING.findall(script)
        for value in pair
        if value.count(" ") >= 4 and "<" not in value
    )
    return held > max(200, 2 * size)


def missing_content(markup: str, text: str, *, tables_read: bool) -> list[str]:
    """Describe what the page shows but the extracted text does not hold."""
    missing: list[str] = []
    size = _size(text)
    if not size:
        return ["no readable text found in the page"]
    has_tables = not tables_read and re.search(r"<t[dh]\b", markup, re.I)
    if size >= 3000 and not has_tables:
        return missing
    scan = scan_page(markup)
    if has_tables and scan.tables >= 4:
        missing.append("tables of the page were not extracted (install the 'article' extra)")
    if scan.visible >= 1500 and size < scan.visible * 0.2:
        missing.append(f"only a small part of the visible text was extracted (~{size} of {scan.visible} characters)")
    return missing


_LINK = re.compile(r"<(?:a|link)\b[^>]{0,2000}?\bhref\s*=\s*[\"']([^\"'<>]{1,2000})[\"']", re.I)
_PAGE_PARAM = re.compile(r"(?:^|[\[_-])(?:page|paged|pagenum|pg|p)\]?$", re.I)
_PAGE_PATH = re.compile(r"/page[/-](\d{1,5})(?=/|$)", re.I)


def _page_number(url: str) -> tuple[str, int | None]:
    """Split a list URL into what identifies the list and its page number."""
    parts = urlsplit(url)
    number: int | None = None
    match = _PAGE_PATH.search(parts.path)
    path = parts.path
    if match:
        number = int(match.group(1))
        path = path[: match.start()] + path[match.end() :]
    query = []
    for key, value in parse_qsl(parts.query):
        if number is None and _PAGE_PARAM.search(key) and "comment" not in key.lower() and re.fullmatch(r"\d{1,5}", value):
            number = int(value)
        elif key.lower() != "chash":
            query.append((key, value))
    return f"{parts.netloc}{path.rstrip('/')}?{sorted(query)}", number


def next_page_url(markup: str, url: str) -> str | None:
    """URL of the following page when the page is one numbered part of a longer list."""
    base, current = _page_number(url)
    found: dict[int, str] = {}
    for raw in _LINK.findall(markup):
        href = unescape(raw).strip()
        if "page" not in href.lower() and not re.search(r"[?&]pg?=\d", href, re.I):
            continue
        try:
            target = urljoin(url, href)
            other, number = _page_number(target)
        except ValueError:
            continue
        if other == base and number is not None:
            found.setdefault(number, target.split("#", 1)[0])
    if current is None:  # first page: some sites count from 0
        return found.get(1 if 0 in found else 2)
    return found.get(current + 1)
