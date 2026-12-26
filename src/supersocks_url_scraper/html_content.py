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
from typing import Any, Iterable
from urllib.parse import parse_qsl, urljoin, urlsplit

_NEEDS_PREPARE = re.compile(r"<(?:table|time|dl)\b", re.I)
_MARKER = "zqkepttable{:06d}zq"
_MARKER_RE = re.compile(r"zqkepttable(\d{6})zq")
_BLOCKS = {
    "address", "article", "blockquote", "br", "caption", "dd", "div", "dl", "dt", "figcaption", "figure", "h1", "h2",
    "h3", "h4", "h5", "h6", "hr", "li", "ol", "p", "pre", "section", "table", "tbody", "td", "tfoot", "th", "thead",
    "tr", "ul",
}
_SKIPPED_IN_CELLS = {"script", "style", "noscript", "template", "button", "select", "textarea", "svg"}
_NOISE_CLASS = re.compile(r"(?:^|[\s_-])(?:nav|navbox|navigation|calendar|datepicker|breadcrumbs?)(?:$|[\s_-])", re.I)
# For the count of visible text: missing some of it is safer than blaming a read for a long banner.
_CONSENT_NAME = re.compile(r"cookie|consent|gdpr|rgpd|onetrust|didomi|tarteaucitron", re.I)
# For tables, whole names of consent banners only. "tag-rgpd", "cookie-policy" or "cookies-not-set" say nothing of the kind,
# and "cookie-notice" is also the name of a policy page: it is a banner only when it stands outside <main>.
_BANNER_NAME = re.compile(
    r"(?:^|\s)(?:"
    r"(?:cookies?|consent|gdpr|rgpd)[_-]?(?:(?:cookies?|consent|notice|law|settings)[_-]?)?(?:banner|bar|popup|popin|modal|overlay|dialog)"
    r"|(?:bandeau|banner|bar|popup|popin|modal)[_-]?(?:cookies?|consent|gdpr|rgpd)"
    r"|onetrust-(?:consent|banner|pc)-sdk|didomi-(?:host|popup|notice)|tarteaucitron(?:root|alertbig|services)?|cybotcookiebotdialog"
    r")(?=$|\s)",
    re.I,
)
_NOTICE_NAME = re.compile(r"(?:^|\s)(?:cookies?|gdpr|rgpd)[_-]?(?:consent|notice|law|info|message|settings)(?=$|\s)", re.I)
_MAX_SPAN = 200
_MAX_HEADER_ROWS = 5
_MAX_NESTING = 5
_REPEAT_BUDGET = 1_000_000  # characters added to one page for merged cells
_LAYOUT_CELL_CHARS = 1500
_PROSE_CELL_CHARS = 300
_MAX_LINK_BAR_ROWS = 3  # "previous / next" bars are often tables


@dataclass(slots=True)
class PreparedMarkup:
    markup: str
    marked: str = ""
    tables: list[str] = field(default_factory=list)
    tables_read: bool = True
    left_out: list[str] = field(default_factory=list)  # text of visible tables that were not rendered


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
        return PreparedMarkup(dated, marked, tables, left_out=page.left_out)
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


def mostly_missing(text: str, pieces: Iterable[str]) -> int:
    """Count the pieces whose neighbouring words are mostly absent from the text."""
    known = _word_pairs(text)
    count = 0
    for piece in pieces:
        pairs = _word_pairs(piece)
        count += bool(pairs) and 2 * len(pairs - known) > len(pairs)
    return count


def _word_pairs(text: str) -> set[tuple[str, str]]:
    words = re.findall(r"\w+", text)
    return set(zip(words, words[1:]))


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
        self._around_main: set[Any] = set()
        for node in root.iter("main"):
            while node is not None and node not in self._around_main:
                self._around_main.add(node)
                node = node.getparent()
        self._layout: dict[Any, bool] = {}
        self._budget = _REPEAT_BUDGET
        self.left_out: list[str] = []

    def render(self) -> list[tuple[Any, str]]:
        found = []
        for table in self.tables:
            if self._inside_data_table(table) or self._is_noise(table):
                continue
            if self._is_layout(table):
                self.left_out.append(_own_text(table, links=False))
                continue
            if self._is_link_list(table):
                if len(_own_rows(table)) > _MAX_LINK_BAR_ROWS:
                    self.left_out.append(_own_text(table, links=True))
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
            rows = [_cells(row) for row in _own_rows(table)]
            has_header = (
                any(cell.tag == "th" for row in rows for cell in row)
                or table.find("caption") is not None
                or table.find("thead") is not None
            )
            nested = table in self._holds_table
            if has_header and not nested and sum(len(row) > 1 for row in rows) > 2:
                layout = False  # a real grid, however long its cells
            else:
                layout = (nested and not has_header) or any(
                    _longer_than(cell, _LAYOUT_CELL_CHARS) for row in rows for cell in row
                )
            self._layout[table] = layout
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

    def _is_chrome(self, node: Any) -> bool:
        if node.tag in {"nav", "template", "noscript"} or node.get("role") == "navigation":
            return True
        if node.tag in {"header", "footer"}:  # those of the article may hold data; those of the site may not
            return next(node.iterancestors("article", "main"), None) is None
        if "hidden" in node.attrib or "display:none" in (node.get("style") or "").replace(" ", "").lower():
            return True
        name = f"{node.get('class') or ''} {node.get('id') or ''}"
        if _BANNER_NAME.search(name):
            return True
        apart = self._around_main and node not in self._around_main and next(node.iterancestors("main"), None) is None
        return bool(apart and _NOTICE_NAME.search(name))

    def _is_noise(self, table: Any) -> bool:
        return self._in_noise(table) or bool(_NOISE_CLASS.search(f"{table.get('class') or ''} {table.get('id') or ''}"))

    @staticmethod
    def _is_link_list(table: Any) -> bool:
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
    rows: list[tuple[str, list[str]]] = []
    items = [child for node in sheet for child in (node if node.tag == "div" else [node])]
    for item in items:
        if item.tag == "dt":
            rows.append((_cell_text(item), []))
        elif item.tag == "dd" and rows:
            rows[-1][1].append(_cell_text(item))
    grid = [[name, "; ".join(value for value in values if value)] for name, values in rows]
    return _markdown_grid("", [], grid, 2) if any(value for _, value in grid) else ""


def _own_text(table: Any, *, links: bool) -> str:
    """Text of a table without its nested tables, so that nesting is never read twice."""
    skipped = _SKIPPED_IN_CELLS | {"table"} | (set() if links else {"a"})
    parts: list[str] = []
    todo: list[Any] = [table]
    while todo:
        node = todo.pop()
        if isinstance(node, str):
            parts.append(node)
        elif node is table or (isinstance(node.tag, str) and node.tag not in skipped and not _is_hidden(node.attrib)):
            parts.append(node.text or "")
            for child in reversed(node):
                todo += [child.tail or "", child]
    return " ".join(parts)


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
        shown = tag not in _SKIPPED_IN_CELLS or (tag == "button" and cell.tag == "th")  # sortable column
        if tag and shown and not _is_hidden(node.attrib):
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
_HEAD_TAGS = {"head", "title", "meta", "link", "script", "style", "base", "noscript", "template"}
_NOT_SHOWN = {"head", "title", "style", "template", "svg", "select", "datalist"}
_NOT_CONTENT = _NOT_SHOWN | {"nav", "header", "footer", "aside", "button", "label", "a"}
_NOT_CONTENT_NAME = re.compile(
    r"modal|dialog|popup|comment|repl(?:y|ies)|related|sidebar|menu|breadcrumb|banner|disclaimer",
    re.I,
)
_OTHER_ITEM_NAME = re.compile(r"comment|repl(?:y|ies)|related|sidebar|wp-block-(?:post-template|latest-posts)|(?:^|[\s_-])(?:teaser|card)s?(?:$|[\s_-])", re.I)
_PUBLISHED_CLASS = re.compile(r"(?:^|\s)published(?:$|\s)", re.I)
_ENTRY_DATE_CLASS = re.compile(r"(?:^|\s)entry-date(?:$|\s)(?!.*\bupdated\b)", re.I)
_PUBLISHED_BEFORE = re.compile(r"(?:publiée? le|mis en ligne le|posted on|published(?: on)?)\s*:?$", re.I)
_FEW_CHARS = 80


class PageScan(HTMLParser):
    """One pass over the page: what a reader would see, and what the page declares."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.visible = 0  # text outside links, menus, comments and other surroundings
        self.table_text: list[str] = []
        self.noscript: list[str] = []
        self.title = ""
        self.json_ld: list[str] = []
        self.has_script = False
        self.links: list[str] = []
        self.declared_date = ""
        self.published: list[str] = []
        self._stack: list[tuple[str, bool, bool, bool, bool]] = []  # tag, away, aside, other item, date block
        self._open: Counter[str] = Counter()
        self._consent: int | None = None  # depth of the block whose name evokes consent
        self._notice = False  # that block is a consent notice standing outside <main>
        self.has_main = False
        self._before = ""  # end of the text just read
        self._script_type = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {key: value or "" for key, value in attrs}
        if self._open["head"] and tag not in _HEAD_TAGS and not self._open["noscript"]:
            self.handle_endtag("head")  # </head> is optional in HTML
        _, away, aside, other, date_block = self._stack[-1] if self._stack else ("", False, False, False, False)
        if tag == "script":
            self._script_type = values.get("type", "").lower()
            self.has_script = self.has_script or "json" not in self._script_type
        elif tag == "a" or (tag == "link" and "next" in values.get("rel", "").lower().split()):
            self.links.append(values.get("href", ""))
        elif tag == "meta" and values.get("property", "").lower() == "article:published_time":
            self.declared_date = self.declared_date or values.get("content", "")
        name = f"{values.get('class', '')} {values.get('id', '')}"
        in_article = self._open["main"] or self._open["article"]
        away = (  # menus, site header and footer, banners and hidden blocks: their tables are not missed
            away
            or tag in _NOT_SHOWN | {"nav", "a"}
            or (tag in {"header", "footer"} and not in_article)
            or (tag == "dialog" and "open" not in values)
            or _is_hidden(values)
            or (tag not in {"html", "body"} and bool(_BANNER_NAME.search(name)))
        )
        if tag in {"h1", "main", "article"}:
            self._consent = None  # it wraps the article: not a banner
        elif self._consent is None and not in_article and tag not in _VOID | {"html", "body"}:
            self._consent = len(self._stack) if _CONSENT_NAME.search(name) else None
            self._notice = self.has_main and bool(_NOTICE_NAME.search(name))
        if tag == "main":  # whatever the wrapper is called
            aside = away
        elif tag not in {"html", "body", "article"}:
            aside = aside or away or tag in _NOT_CONTENT or bool(_NOT_CONTENT_NAME.search(name))
            other = other or tag in {"nav", "footer", "aside"} or bool(_OTHER_ITEM_NAME.search(name))
            date_block = date_block or "wp-block-post-date" in name
        if tag == "time" and not other:
            classes = values.get("class", "")
            if (
                date_block
                or "pubdate" in values
                or values.get("itemprop", "").lower() == "datepublished"
                or _PUBLISHED_CLASS.search(classes)
                or _ENTRY_DATE_CLASS.search(classes)
                or _PUBLISHED_BEFORE.search(self._before)
            ):
                self.published.append(values.get("datetime", ""))
        if tag in _VOID:
            return
        self._stack.append((tag, away, aside, other, date_block))
        self._open[tag] += 1

    def handle_endtag(self, tag: str) -> None:
        if not self._open[tag]:
            return
        while self._stack:
            name = self._stack.pop()[0]
            self._open[name] -= 1
            if self._consent is not None and len(self._stack) <= self._consent:
                self._consent = None
            if name == tag:
                return

    def handle_data(self, data: str) -> None:
        if self._open["script"]:
            if self._script_type.startswith("application/ld+json"):
                self.json_ld.append(data)
            return
        text = " ".join(data.split())
        if not text:
            return
        if self._open["noscript"]:
            self.noscript.append(text)
            return
        if self._open["title"] and not self._open["svg"]:
            self.title = self.title or text
        if any(self._open[tag] for tag in _NOT_SHOWN):
            return
        self._before = text[-40:]
        _, away, aside, *_ = self._stack[-1] if self._stack else ("", False, False)
        notice = self._consent is not None and self._notice
        if not away and not notice and (self._open["td"] or self._open["th"] or (self._open["dl"] and self._open["aside"])):
            self.table_text.append(text)
        if not aside and self._consent is None:
            self.visible += len(text)


def scan_page(markup: str) -> PageScan:
    scan = PageScan()
    scan.has_main = re.search(r"<main\b", markup[:_SCAN_CHARS], re.I) is not None
    try:
        scan.feed(markup[:_SCAN_CHARS])
        scan.close()
    except Exception:
        pass  # a broken page must not break the read; keep what was seen
    return scan


def text_size(page: PageScan, text: str, title: str | None = None) -> int:
    """Characters read, without the page title and the notices for browsers without scripts."""
    plain = " ".join(re.sub(r"\|[\s|-]*", " ", text).split())
    if len(plain) >= 2000:
        return len(plain)
    for notice in page.noscript[:20]:
        if len(notice) >= 20:
            plain = plain.replace(notice, " ")
    plain = " ".join(plain.split())
    names = {" ".join(name.split()).lower() for name in (page.title, title or "")} - {""}
    while True:  # the title often comes first, then again as the heading
        name = next((name for name in names if re.match(re.escape(name) + r"(?!\w)", plain, re.I)), None)
        if name is None:
            return len(plain)
        plain = plain[len(name) :].lstrip(" .:|–—-")


def almost_nothing_read(page: PageScan, size: int, *, browser: bool = False) -> str:
    """Reason why the read is unusable as a whole, or an empty string."""
    if not size:
        return "no readable text found in the page"
    if size < _FEW_CHARS and page.visible >= 1500:
        return f"almost nothing was read ({size} of {page.visible} visible characters)"
    if size < _FEW_CHARS and page.has_script:
        return f"almost nothing was read ({size} characters)" + ("" if browser else ": the page may need a browser")
    return ""


def missing_parts(page: PageScan, text: str, size: int, *, tables_read: bool, tables_left_out: int) -> list[str]:
    """Parts the page shows but the extracted text does not hold."""
    missing: list[str] = []
    if not tables_read and mostly_missing(text, [" ".join(page.table_text)]):
        missing.append("tables of the page were not extracted (the 'article' extra reads them)")
    if tables_left_out:
        missing.append(f"tables of the page were left out: {tables_left_out}")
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
