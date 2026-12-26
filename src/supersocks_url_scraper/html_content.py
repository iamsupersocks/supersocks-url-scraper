"""Keep tables and dates of HTML pages, and tell when a read is incomplete.

Article extractors drop ``<table>`` and often ``<time>``. ``prepare_markup`` keeps the
dates and swaps each data table for a marker paragraph; ``merge_tables`` puts the
tables back as Markdown. The text read without markers is the reference: placing a
table never costs a sentence. Pages without tables or dates are untouched.

``scan_page`` reads the page once, with the standard library only, so the completeness
checks also work in the dependency-free install. Pages can be hostile: every step is
linear in the page size and the text repeated for merged cells is capped.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any
from urllib.parse import parse_qsl, urljoin, urlsplit

JS_REASON = "page content is built by JavaScript"

_NEEDS_PREPARE = re.compile(r"<(?:table|time|dl)\b", re.I)
_MARKER = "zqkepttable{:06d}zq"
_MARKER_RE = re.compile(r"zqkepttable(\d{6})zq")
_BLOCKS = {
    "address", "article", "blockquote", "br", "caption", "dd", "div", "dl", "dt", "figcaption", "figure", "h1", "h2",
    "h3", "h4", "h5", "h6", "hr", "li", "ol", "p", "pre", "section", "table", "tbody", "td", "tfoot", "th", "thead",
    "tr", "ul",
}
_SKIPPED_IN_CELLS = {"script", "style", "noscript", "template", "button", "select", "textarea", "svg"}
_NOISE_CLASS = re.compile(r"(?:^|[\s_-])(?:navbox|navigation|calendar|datepicker|breadcrumbs?)(?:$|[\s_-])", re.I)
_CONSENT_NAME = re.compile(r"cookie|consent|gdpr|rgpd|onetrust|didomi|tarteaucitron", re.I)
_MAX_SPAN = 200
_MAX_HEADER_ROWS = 5
_MAX_NESTING = 5
_REPEAT_BUDGET = 1_000_000  # characters added to one page for merged cells
_LAYOUT_CELL_CHARS = 1500
_PROSE_CELL_CHARS = 300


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
        times = list(root.iter("time"))
        for node in times:
            if not "".join(node.itertext()).strip() and node.get("datetime"):
                node.text = node.get("datetime")
            node.tag = "span"
        dated = lxml_html.tostring(root, encoding="unicode") if times else markup
        page = _PageTables(root)
        tables: list[str] = []
        for node, rendered in page.render():
            marker = lxml_html.Element("p")
            marker.text = _MARKER.format(len(tables))
            marker.tail, node.tail = node.tail, None
            node.getparent().replace(node, marker)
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
    merged = _join_blocks([text, *(table for index, table in enumerate(tables) if index not in placed)])
    expected = _words(reference)
    if sum((expected - _words(merged)).values()) <= max(3, sum(expected.values()) // 500):
        return merged
    return _join_blocks([reference, *tables])


def _join_blocks(blocks: list[str]) -> str:
    return re.sub(r"\n{3,}", "\n\n", "\n\n".join(block.strip("\n") for block in blocks if block.strip())).strip()


def _words(text: str) -> Counter[str]:
    return Counter(re.findall(r"\w+", text))


def without_table_rows(text: str) -> str:
    return "\n".join(line for line in text.splitlines() if not line.startswith("|")).strip()


def text_for_summary(text: str) -> str:
    """Summaries are made from sentences; use table rows only when there is little else."""
    prose = without_table_rows(text)
    if len(prose) >= 200 or prose == text.strip():
        return prose
    rows = (line.strip("| ") for line in text.splitlines() if not re.fullmatch(r"[|\s-]+", line))
    return "\n".join(row for row in rows if row)


class _PageTables:
    """Data tables of one parsed page. Answers about shared ancestors are remembered."""

    def __init__(self, root: Any) -> None:
        self.tables = list(root.iter("table"))
        self.sheets = [node for node in root.iter("dl") if next(node.iterancestors("aside"), None) is not None]
        self._outer = {table: next(table.iterancestors("table"), None) for table in self.tables}
        self._holds_table = {outer for outer in self._outer.values() if outer is not None}
        self._noise: dict[Any, bool] = {}
        self._layout: dict[Any, bool] = {}
        self._budget = _REPEAT_BUDGET

    def render(self) -> list[tuple[Any, str]]:
        found = []
        for table in self.tables:
            if self._inside_data_table(table) or self._is_layout(table) or self._is_noise(table):
                continue
            rendered = self._render(table)
            if rendered:
                found.append((table, rendered))
        for sheet in self.sheets:
            if next(sheet.iterancestors("table", "dl"), None) is None and not self._in_noise(sheet):
                rendered = _render_definition_list(sheet)
                if rendered:
                    found.append((sheet, rendered))
        return found

    def _inside_data_table(self, table: Any) -> bool:
        depth = 0
        outer = self._outer[table]
        while outer is not None:
            depth += 1
            if depth > _MAX_NESTING or not self._is_layout(outer):
                return True  # its text belongs to a cell of the outer table
            outer = self._outer[outer]
        return False

    def _is_layout(self, table: Any) -> bool:
        """A table that arranges the page rather than data; the extractor handles it as before."""
        if table not in self._layout:
            cells = [cell for row in _own_rows(table) for cell in _cells(row)]
            has_header = any(cell.tag == "th" for cell in cells) or table.find("caption") is not None
            self._layout[table] = (table in self._holds_table and not has_header) or any(
                _longer_than(cell, _LAYOUT_CELL_CHARS) for cell in cells
            )
        return self._layout[table]

    def _in_noise(self, node: Any) -> bool:
        """Site chrome, consent banners and content the reader cannot see."""
        path = []
        while node is not None and node.tag not in {"html", "body"} and node not in self._noise:
            path.append(node)
            node = node.getparent()
        noise = self._noise.get(node, False)
        for step in reversed(path):
            noise = noise or self._is_chrome(step)
            self._noise[step] = noise
        return noise

    @staticmethod
    def _is_chrome(node: Any) -> bool:
        if node.tag in {"nav", "footer", "template", "noscript"} or node.get("role") == "navigation":
            return True
        if node.tag == "header":  # a header inside the article may hold a fact sheet; the site banner may not
            return next(node.iterancestors("article", "main"), None) is None
        if "hidden" in node.attrib or "display:none" in (node.get("style") or "").replace(" ", "").lower():
            return True
        return bool(_CONSENT_NAME.search(f"{node.get('class') or ''} {node.get('id') or ''}"))

    def _is_noise(self, table: Any) -> bool:
        if self._in_noise(table) or _NOISE_CLASS.search(f"{table.get('class') or ''} {table.get('id') or ''}"):
            return True
        if next(table.iter("th"), None) is not None:
            return False
        total = len("".join("".join(table.itertext()).split()))
        linked = sum(len("".join("".join(link.itertext()).split())) for link in table.iter("a"))
        return 0 < total <= linked

    def _spend(self, size: int) -> bool:
        self._budget -= size + 3
        return self._budget > 0

    def _render(self, table: Any) -> str:
        """Render as Markdown. Merged cells are repeated so that each row stands alone."""
        header: list[list[str]] = []
        body: list[list[str]] = []
        pending: dict[int, tuple[int, str]] = {}
        prose = False
        for row in _own_rows(table):
            cells = _cells(row)
            if not cells:
                continue
            in_head = row.getparent().tag == "thead"
            full_width = len(cells) == 1 and not pending  # a title across the table, not a column name
            is_header = (
                not body
                and len(header) < _MAX_HEADER_ROWS
                and (in_head or (not full_width and all(cell.tag == "th" for cell in cells)))
            )
            line: list[str] = []

            def fill_pending() -> None:
                while len(line) in pending:
                    left, value = pending.pop(len(line))
                    if not self._spend(len(value)):
                        pending.clear()
                        return
                    if left > 1:
                        pending[len(line)] = (left - 1, value)
                    line.append(value)

            for cell in cells:
                fill_pending()
                value = _cell_text(cell)
                prose = prose or (cell.tag == "td" and len(value) > _PROSE_CELL_CHARS)
                rowspan = _span(cell, "rowspan")
                for offset in range(1 if full_width else _span(cell, "colspan")):
                    if offset and not self._spend(len(value) if is_header else 0):
                        break
                    if rowspan > 1:
                        pending[len(line)] = (rowspan - 1, value if len(value) <= _PROSE_CELL_CHARS else "")
                    line.append(value if is_header or offset == 0 else "")
            fill_pending()
            if any(line):
                (header if is_header else body).append(line)
        if not body:
            header, body = [], header
        caption = table.find("caption")
        title = _cell_text(caption) if caption is not None else ""
        width = max((index + 1 for line in (*header, *body) for index, value in enumerate(line) if value), default=0)
        if width <= 1 or (prose and not header):  # framed text, not a grid
            return "\n".join(value for value in (title, *(cell for line in (*header, *body) for cell in line)) if value)
        return _markdown_grid(title, header, body, width)


def _markdown_grid(title: str, header: list[list[str]], body: list[list[str]], width: int) -> str:
    names = [
        " - ".join(dict.fromkeys(line[index] for line in header if index < len(line) and line[index]))
        for index in range(width)
    ]
    # Pad short rows, unless a few very wide rows would multiply the size of the table.
    pad = width * len(body) <= 4 * sum(map(len, body)) + 1000
    rows = [(line + [""] * (width - len(line)) if pad else line)[:width] for line in body]
    lines = ["| " + " | ".join(line) + " |" for line in (names, ["---"] * width, *rows)]
    return "\n".join([title, *lines] if title else lines)


def _render_definition_list(sheet: Any) -> str:
    rows: list[list[str]] = []
    items = [child for node in sheet for child in (node if node.tag == "div" else [node])]
    for item in items:
        if item.tag == "dt":
            rows.append([_cell_text(item), ""])
        elif item.tag == "dd" and rows:
            rows[-1][1] = "; ".join(value for value in (rows[-1][1], _cell_text(item)) if value)
    return _markdown_grid("", [], rows, 2) if any(value for _, value in rows) else ""


def _own_rows(table: Any) -> list[Any]:
    return [
        row
        for child in table
        for row in ([child] if child.tag == "tr" else child if child.tag in {"thead", "tbody", "tfoot"} else [])
        if row.tag == "tr"
    ]


def _cells(row: Any) -> list[Any]:
    return [cell for cell in row if cell.tag in {"td", "th"}]


def _longer_than(node: Any, limit: int) -> bool:
    size = 0
    for text in node.itertext():
        size += len(" ".join(text.split()))
        if size > limit:
            return True
    return False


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
    return re.sub(r" ([;,.])", r"\1", " ".join("".join(parts).split())).replace("|", "\\|")


def _span(cell: Any, name: str) -> int:
    try:
        return max(1, min(int((cell.get(name) or "1")[:9]), _MAX_SPAN if name == "colspan" else 65_534))
    except ValueError:
        return 1


def _is_hidden(attrs: Any) -> bool:
    style = (attrs.get("style") or "").replace(" ", "").lower()
    return "hidden" in attrs or (attrs.get("aria-hidden") or "").lower() == "true" or "display:none" in style


# --- what the page shows ----------------------------------------------------

_SCAN_CHARS = 2_000_000
_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
_CODE = {"head", "script", "style", "noscript", "template", "svg"}
_NOT_CONTENT = _CODE | {"nav", "header", "footer", "aside", "form", "a"}
_NOT_CONTENT_NAME = re.compile(
    r"cookie|consent|gdpr|rgpd|modal|dialog|popup|comment|repl(?:y|ies)|related|sidebar|menu|breadcrumb|banner|disclaimer",
    re.I,
)
_OTHER_ITEM_NAME = re.compile(r"comment|repl(?:y|ies)|related|sidebar", re.I)
_HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
_APP_ROOT = {"root", "app", "__next", "__nuxt", "___gatsby", "app-root", "react-root", "main-app", "q-app"}
_LOADING = re.compile(r"(?:chargement|loading|please wait|veuillez patienter|patientez)(?: en cours)?[\s.…]*", re.I)
_NEEDS_JS = re.compile(
    r"(?:enable|activate|requires?|without|need)\b[^.]{0,40}\bjavascript|javascript\b[^.]{0,40}\b(?:enabled|required|disabled)"
    r"|(?:activer|activez|nécessite|sans)\b[^.]{0,40}\bjavascript|javascript\b[^.]{0,40}\b(?:activé|désactivé|requis)",
    re.I,
)
_WRITES_HTML = re.compile(
    r"(?:document\.write(?:ln)?\s?\(|innerHTML\s?\+?=|insertAdjacentHTML\s?\(|\.(?:append|html)\s?\()"
    r"[^;<]{0,200}[\"'`]\s{0,9}<(?!/?script|/?iframe|/?img|/?link|/?style)[a-z]",
    re.I,
)
# The closing quote is optional so that an unterminated string is consumed once, not retried.
_JS_STRING = re.compile(r"\"(?:[^\"\\\n]|\\.)*\"?|'(?:[^'\\\n]|\\.)*'?")


class PageScan(HTMLParser):
    """One pass over the page: what a reader would see, and how it is produced."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.visible = 0  # text outside links, menus, comments and other surroundings
        self.main = 0  # any text outside headings, site chrome and consent banners
        self.table_words: set[str] = set()
        self.noscript: list[str] = []
        self.inline_scripts: list[str] = []
        self.json_ld: list[str] = []
        self.scripts = 0
        self.empty_app_root = False
        self.links: list[str] = []
        self.declared_date = ""
        self.published: list[str] = []
        self._stack: list[tuple[str, bool, bool, bool, int | None]] = []
        self._open: Counter[str] = Counter()
        self._seen = 0
        self._script_type = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {key: value or "" for key, value in attrs}
        _, aside, chrome, other, _ = self._stack[-1] if self._stack else ("", False, False, False, None)
        if tag == "script":
            self._script_type = values.get("type", "").lower()
            self.scripts += "json" not in self._script_type
        elif tag == "a" or (tag == "link" and "next" in values.get("rel", "").lower().split()):
            self.links.append(values.get("href", ""))
        elif tag == "meta" and values.get("property", "").lower() == "article:published_time":
            self.declared_date = self.declared_date or values.get("content", "")
        name = f"{values.get('class', '')} {values.get('id', '')}"
        if tag not in {"html", "body", "main", "article"}:
            aside = aside or tag in _NOT_CONTENT or _is_hidden(values) or bool(_NOT_CONTENT_NAME.search(name))
            chrome = chrome or tag in _CODE or tag in {"nav", "header", "footer"} or bool(_CONSENT_NAME.search(name))
            other = other or tag in {"nav", "footer", "aside"} or bool(_OTHER_ITEM_NAME.search(name))
        if tag == "time" and not other:
            if "pubdate" in values or values.get("itemprop", "").lower() == "datepublished":
                self.published.append(values.get("datetime", ""))
        if tag in _VOID:
            return
        is_root = values.get("id", "").lower() in _APP_ROOT or tag == "app-root"
        self._stack.append((tag, aside, chrome, other, self._seen if is_root else None))
        self._open[tag] += 1

    def handle_endtag(self, tag: str) -> None:
        if not self._open[tag]:
            return
        while self._stack:
            name, _, _, _, root_start = self._stack.pop()
            self._open[name] -= 1
            if root_start == self._seen:
                self.empty_app_root = True
            if name == tag:
                return

    def handle_data(self, data: str) -> None:
        if self._open["script"]:
            if self._script_type == "application/ld+json":
                self.json_ld.append(data)
            elif "json" not in self._script_type:
                self.inline_scripts.append(data)
            return
        text = " ".join(data.split())
        if self._open["noscript"]:
            self.noscript.append(text)
            return
        if not text or self._open["style"] or self._open["head"] or self._open["template"] or _LOADING.fullmatch(text):
            return
        self._seen += len(text)
        _, aside, chrome, _, _ = self._stack[-1] if self._stack else ("", False, False, False, None)
        if not aside:
            self.visible += len(text)
            if self._open["td"] or self._open["th"]:
                self.table_words.update(re.findall(r"\w+", text))
        in_heading = any(self._open[tag] for tag in _HEADINGS)
        if not in_heading and (not chrome or (self._open["header"] and not self._open["a"] and len(text) >= 40)):
            self.main += len(text)

    @property
    def needs_javascript(self) -> bool:
        """The main area is empty and the page shows that scripts are meant to fill it."""
        if self.main >= 10 or not self.scripts:
            return False
        notice = " ".join(self.noscript)[:2000]
        if self.empty_app_root or (_NEEDS_JS.search(notice) and "comment" not in notice.lower()):
            return True
        if not any(_WRITES_HTML.search(script) for script in self.inline_scripts):
            return False
        strings = (value for script in self.inline_scripts for value in _JS_STRING.findall(script))
        return sum(len(value) for value in strings if len(value) > 30 and value.count(" ") >= 4 and "<" not in value) > 200


def scan_page(markup: str) -> PageScan:
    scan = PageScan()
    try:
        scan.feed(markup[:_SCAN_CHARS])
        scan.close()
    except Exception:
        pass  # a broken page must not break the read; keep what was seen
    return scan


def missing_content(page: PageScan, text: str, *, tables_read: bool) -> list[str]:
    """Describe what the page shows but the extracted text does not hold."""
    size = len(" ".join(text.split()))
    if not size:
        return ["no readable text found in the page"]
    missing: list[str] = []
    if not tables_read and page.table_words - set(re.findall(r"\w+", text)):
        missing.append("tables of the page were not extracted (install the 'article' extra)")
    if page.visible >= 1500 and size < page.visible * 0.15:
        missing.append(f"only a small part of the visible text was extracted (~{size} of {page.visible} characters)")
    return missing


# --- following page ---------------------------------------------------------

_PAGE_PARAM = re.compile(r"(?:^|[\[_-])(?:page|paged|pagenum|pg)\]?$", re.I)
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


def next_page_url(links: list[str], url: str) -> str | None:
    """URL of the following page when the page is one numbered part of a longer list."""
    base, current = _page_number(url)
    found: dict[int, str] = {}
    for href in links:
        if len(href) > 2000 or not re.search(r"page|[?&]pg=", href, re.I):
            continue
        try:
            target = urljoin(url, href.strip())
            other, number = _page_number(target)
        except ValueError:
            continue
        if other == base and number is not None:
            found.setdefault(number, target.split("#", 1)[0])
    if current is None:  # first page: some sites count from 0
        return found.get(1 if 0 in found else 2)
    return found.get(current + 1)
