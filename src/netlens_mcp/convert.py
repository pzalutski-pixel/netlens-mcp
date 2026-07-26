"""Local HTML -> Markdown conversion (stdlib html.parser only).

Content extraction works by *selecting* the best content subtree, never by
deleting elements that match a name pattern. Candidate nodes are scored on how
much prose they hold versus how much of that text is link anchors (nav, menus and
related-link rails are almost all links; article bodies are not). The highest
scoring node wins and only that subtree is converted.

Selection is what makes this safe: there is always a best node, so extraction
cannot silently return nothing. Matching a keyword list against class and id names
offers no such guarantee — CSS names are styling hooks whose vocabulary overlaps
ordinary English, so a wrapper class like "sidebar-collapsed" (layout state, not a
sidebar) would discard an entire article, silently. Nothing here inspects class or
id names to decide what is content.

Only non-rendering elements (script/style/head/svg/...) and explicitly hidden
elements are dropped outright; those cannot contain readable text by definition.
"""

import re
from html import unescape
from html.parser import HTMLParser

# Void elements never get an end tag.
_VOID = {"br", "img", "hr", "input", "meta", "link", "col", "wbr", "source", "area"}

# Elements that never render readable text. Safe to drop: this is about what a
# browser paints, not a guess about what the content "is".
_NON_RENDERING = {"script", "style", "noscript", "head", "svg", "template", "canvas"}

# Block-level tags that are plausible containers for an article body.
_CANDIDATES = {"div", "section", "article", "main", "td", "blockquote", "body", "form"}

# Tags whose text is structural chrome rather than prose, for scoring purposes.
_CHROME_TAGS = {"nav", "footer", "header", "aside"}

_BLOCK_BREAK = {
    "p", "div", "section", "article", "main", "h1", "h2", "h3", "h4", "h5", "h6",
    "ul", "ol", "li", "table", "tr", "blockquote", "pre", "header", "footer", "nav", "aside",
}


class _Node:
    __slots__ = ("tag", "attrs", "children", "parent", "text", "_stats")

    def __init__(self, tag, attrs=None, parent=None, text=None):
        self.tag = tag              # None for text nodes
        self.attrs = attrs or {}
        self.children = []
        self.parent = parent
        self.text = text
        self._stats = None


# Third-party ad-network identifiers. These are vendor and product names, not
# English words, so they cannot collide with real content the way a word list
# does — "sidebar", "menu" and "share" all appear in legitimate content wrappers,
# "adsbygoogle" does not. Anything ambiguous belongs in the scorer, not here.
_AD_MARKERS = (
    "adsbygoogle", "googlesyndication", "doubleclick", "amazon-adsystem",
    "taboola", "outbrain", "adnxs", "criteo", "gpt-ad", "sharethrough",
)
_AD_ATTRS = ("data-ad-client", "data-ad-slot", "data-ad-format")


def _is_hidden(attrs: dict) -> bool:
    """Explicitly invisible in a browser. Deliberately narrow: inline styles and
    ARIA/HTML hidden flags only — never class or id names."""
    if attrs.get("aria-hidden") == "true" or "hidden" in attrs:
        return True
    style = (attrs.get("style") or "").replace(" ", "").lower()
    return "display:none" in style or "visibility:hidden" in style


def _is_ad(attrs: dict) -> bool:
    if any(k in attrs for k in _AD_ATTRS):
        return True
    ident = ((attrs.get("class") or "") + " " + (attrs.get("id") or "")).lower()
    return any(m in ident for m in _AD_MARKERS) if ident.strip() else False


class _TreeBuilder(HTMLParser):
    """Builds a lightweight DOM. Drops only non-rendering and hidden elements."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = _Node("body")
        self.cur = self.root
        self._drop_depth = 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if self._drop_depth:
            if tag not in _VOID:
                self._drop_depth += 1
            return
        if tag in _NON_RENDERING or _is_hidden(a) or _is_ad(a):
            if tag not in _VOID:
                self._drop_depth = 1
            return
        if tag in _VOID:
            self.cur.children.append(_Node(tag, a, self.cur))
            return
        node = _Node(tag, a, self.cur)
        self.cur.children.append(node)
        self.cur = node

    def handle_startendtag(self, tag, attrs):
        if not self._drop_depth and tag not in _NON_RENDERING:
            self.cur.children.append(_Node(tag, dict(attrs), self.cur))

    def handle_endtag(self, tag):
        if self._drop_depth:
            self._drop_depth -= 1
            return
        if tag in _VOID:
            return
        # Close up to the matching open tag; tolerate unbalanced markup.
        node = self.cur
        while node is not self.root:
            if node.tag == tag:
                self.cur = node.parent or self.root
                return
            node = node.parent
        # No matching open tag: ignore stray close.

    def handle_data(self, data):
        if self._drop_depth or not data:
            return
        self.cur.children.append(_Node(None, None, self.cur, data))


# ---------------------------------------------------------------------------
# Scoring: prose volume vs link density
# ---------------------------------------------------------------------------


def _stats(node: _Node) -> tuple[int, int]:
    """(text_chars, link_chars) for a subtree, memoised."""
    if node._stats is not None:
        return node._stats
    if node.tag is None:
        n = len(re.sub(r"\s+", " ", node.text or "").strip())
        node._stats = (n, 0)
        return node._stats
    text = links = 0
    for child in node.children:
        t, ln = _stats(child)
        text += t
        links += ln
    if node.tag == "a":
        links = text          # all text under an anchor is link text
    node._stats = (text, links)
    return node._stats


def _score(node: _Node) -> float:
    """Prose characters discounted by link density, with structural signals."""
    text, links = _stats(node)
    if text < 100:
        return 0.0
    density = links / text if text else 1.0
    score = text * (1.0 - density)

    if node.tag in ("article", "main"):
        score *= 1.5
    elif (node.attrs.get("role") or "").lower() == "main":
        score *= 1.5
    elif node.tag in _CHROME_TAGS:
        score *= 0.2

    # A node that is mostly links is a menu or a link rail, not an article.
    if density > 0.5:
        score *= 0.3
    return score


def _iter_elements(root: _Node):
    stack = [root]
    while stack:
        node = stack.pop()
        for child in node.children:
            if child.tag is not None:
                stack.append(child)
                yield child


def _landmark(root: _Node) -> _Node | None:
    """The HTML5 element that *declares itself* the main content.

    <main>, role="main" and <article> have spec-defined meaning — unlike a class
    name, which is a styling hook the author picked. Trusting the standard is not
    the same kind of guess as matching "sidebar" against a class string.
    """
    best, best_text = None, 0
    for node in _iter_elements(root):
        if node.tag in ("main", "article") or (node.attrs.get("role") or "").lower() == "main":
            text = _stats(node)[0]
            if text > best_text:
                best, best_text = node, text
    return best


def _best_node(root: _Node) -> _Node:
    """Highest-scoring candidate subtree. The body itself is always a candidate,
    so this never returns nothing.

    A parent always contains its children's text, so raw score favours going up
    the tree; the semantic landmark check runs first for exactly that reason.
    """
    landmark = _landmark(root)
    if landmark is not None:
        return landmark

    best, best_score = root, _score(root)
    for node in _iter_elements(root):
        if node.tag in _CANDIDATES or node.tag in _CHROME_TAGS:
            s = _score(node)
            if s > best_score:
                best, best_score = node, s
    return best


# ---------------------------------------------------------------------------
# Markdown writer (tree walk)
# ---------------------------------------------------------------------------


# A block whose text is almost entirely anchor text, and which is substantial
# enough to matter, is a navigation rail — a Wikipedia navbox, a tag cloud, a
# "more from this site" grid. Judged by measurement (link share of its own text),
# never by what the element is called.
_RAIL_MIN_CHARS = 200
_RAIL_DENSITY = 0.8


# A rail is by definition a *minority* of the region it sits in. On an index or
# homepage the links are the content, so a block holding most of the region's text
# is never a rail no matter how link-dense it is.
_RAIL_MAX_SHARE = 0.4


def _is_link_rail(node: _Node, region_text: int = 0) -> bool:
    if node.tag in ("a", "td", "th"):
        return False
    text, links = _stats(node)
    if text < _RAIL_MIN_CHARS:
        return False
    if region_text and text / region_text > _RAIL_MAX_SHARE:
        return False
    return links / text >= _RAIL_DENSITY


class _Writer:
    def __init__(self, base_url: str = ""):
        self.base_url = base_url
        self.bufs: list[list[str]] = [[]]
        self.list_stack: list[list] = []
        self.in_pre = False
        self.root: _Node | None = None
        self.root_text = 0
        self.prune_rails = True

    def emit(self, s: str):
        self.bufs[-1].append(s)

    def _capture(self, node: _Node) -> str:
        self.bufs.append([])
        for child in node.children:
            self.walk(child)
        return "".join(self.bufs.pop())

    def _resolve(self, href: str) -> str:
        if href.startswith("//"):
            return "https:" + href
        if href.startswith("/") and self.base_url:
            return self.base_url.rstrip("/") + href
        return href

    def walk(self, node: _Node):
        if node.tag is None:
            if self.in_pre:
                self.emit(node.text or "")
            else:
                collapsed = re.sub(r"\s+", " ", node.text or "")
                if collapsed:
                    self.emit(collapsed)
            return

        tag = node.tag

        # Prune navigation rails, but never the region we were asked to render.
        if self.prune_rails and node is not self.root and _is_link_rail(node, self.root_text):
            return

        if tag == "br":
            self.emit("\n")
            return
        if tag in _VOID:
            return
        if tag == "a":
            href = (node.attrs.get("href") or "").strip()
            text = self._capture(node).strip()
            if not text:
                return
            if href and not href.startswith("#"):
                self.emit(f"[{text}]({self._resolve(href)})")
            else:
                self.emit(text)
            return
        if tag == "table":
            self.emit(_render_table(self._table_rows(node)))
            return
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self.emit("\n\n" + "#" * int(tag[1]) + " ")
            for c in node.children:
                self.walk(c)
            self.emit("\n\n")
            return
        if tag == "pre":
            self.in_pre = True
            self.emit("\n\n```\n")
            for c in node.children:
                self.walk(c)
            self.in_pre = False
            self.emit("\n```\n\n")
            return
        if tag in ("ul", "ol"):
            self.list_stack.append([tag, 0])
            for c in node.children:
                self.walk(c)
            self.list_stack.pop()
            if not self.list_stack:
                self.emit("\n")
            return
        if tag == "li":
            depth = max(0, len(self.list_stack) - 1)
            if self.list_stack and self.list_stack[-1][0] == "ol":
                self.list_stack[-1][1] += 1
                marker = f"{self.list_stack[-1][1]}. "
            else:
                marker = "- "
            self.emit("\n" + "    " * depth + marker)
            for c in node.children:
                self.walk(c)
            return

        prefix, suffix = "", ""
        if tag == "p":
            prefix = suffix = "\n\n"
        elif tag in ("b", "strong"):
            prefix = suffix = "**"
        elif tag in ("i", "em"):
            prefix = suffix = "*"
        elif tag == "code" and not self.in_pre:
            prefix = suffix = "`"
        elif tag == "blockquote":
            prefix, suffix = "\n\n> ", "\n"
        elif tag in _BLOCK_BREAK:
            prefix = suffix = "\n"

        self.emit(prefix)
        for c in node.children:
            self.walk(c)
        self.emit(suffix)

    def _table_rows(self, table: _Node) -> list[list[tuple]]:
        rows: list[list[tuple]] = []
        trs: list[_Node] = []

        def collect(n: _Node):  # document order, through tbody/thead wrappers
            for c in n.children:
                if c.tag == "tr":
                    trs.append(c)
                elif c.tag is not None:
                    collect(c)

        collect(table)
        for tr in trs:
            row = []
            for cell in tr.children:
                if cell.tag in ("td", "th"):
                    row.append((
                        self._capture(cell).strip(),
                        _int_attr(cell.attrs.get("colspan"), 1),
                        _int_attr(cell.attrs.get("rowspan"), 1),
                    ))
            if row:
                rows.append(row)
        return rows

    def result(self) -> str:
        return _tidy("".join(self.bufs[0]))


def _int_attr(value, default: int) -> int:
    try:
        return max(1, int(value))
    except (TypeError, ValueError):
        return default


def _render_table(rows: list[list[tuple]]) -> str:
    """Render rows of (text, colspan, rowspan) cells as a GFM table.

    Expands spans onto an explicit grid: a rowspan repeats its value down the
    first column; a colspan keeps the value in its first column and blanks the
    rest, so columns stay aligned.
    """
    matrix: dict[tuple[int, int], str] = {}
    occupied: set[tuple[int, int]] = set()
    nrows = len(rows)
    maxc = 0
    for r, raw in enumerate(rows):
        c = 0
        for text, colspan, rowspan in raw:
            while (r, c) in occupied:
                c += 1
            for dr in range(rowspan):
                for dc in range(colspan):
                    occupied.add((r + dr, c + dc))
                    matrix[(r + dr, c + dc)] = text if dc == 0 else ""
            c += colspan
        maxc = max(maxc, c)
    for (_r, cc) in occupied:
        maxc = max(maxc, cc + 1)
    if nrows == 0 or maxc == 0:
        return ""

    def clean(s: str) -> str:
        return re.sub(r"\s+", " ", s).replace("|", r"\|").strip()

    grid = [[clean(matrix.get((r, c), "")) for c in range(maxc)] for r in range(nrows)]
    grid = [row for row in grid if any(row)]
    if not grid:
        return ""
    header, body = grid[0], grid[1:]
    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join(["---"] * maxc) + " |",
    ]
    for row in body:
        lines.append("| " + " | ".join(row) + " |")
    return "\n\n" + "\n".join(lines) + "\n\n"


def _tidy(text: str) -> str:
    lines = [ln.rstrip() for ln in text.split("\n")]
    lines = [ln.lstrip(" ") if not ln.startswith("    ") else ln for ln in lines]
    text = "\n".join(lines)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

# If the selected region holds less than this share of the page's prose, the
# selection is treated as a miss and the whole body is returned instead. Losing
# the article is far worse than returning some surrounding chrome.
_MIN_RECALL = 0.25


def _parse(html: str) -> _Node:
    builder = _TreeBuilder()
    builder.feed(html)
    return builder.root


def _write(node: _Node, base_url: str) -> str:
    writer = _Writer(base_url)
    writer.root = node
    text, links = _stats(node)
    writer.root_text = text
    # Rail pruning separates navigation from prose. On an index or homepage the
    # links *are* the content, so when the whole region is link-dense there is
    # nothing to separate and pruning would delete the page.
    writer.prune_rails = not (text and links / text > 0.5)
    writer.walk(node)
    return writer.result()


def html_to_markdown(html: str, base_url: str = "") -> str:
    """Convert an HTML fragment or document to Markdown (no content selection)."""
    return _write(_parse(html), base_url)


def page_to_markdown(html: str, url: str = "", mode: str = "article") -> dict:
    """Convert a full HTML page to Markdown.

    mode="article" selects the highest-scoring content subtree; mode="full" keeps
    the whole body. Returns {title, url, markdown, text_chars, page_text_chars,
    selected} — the char counts let callers detect a bad extraction rather than
    trusting it blindly.
    """
    title_match = re.search(r"<title[^>]*>(.*?)</title>", html, re.I | re.S)
    title = unescape(re.sub(r"\s+", " ", title_match.group(1)).strip()) if title_match else ""

    body_match = re.search(r"<body[^>]*>(.*)</body>", html, re.I | re.S)
    body_html = body_match.group(1) if body_match else html

    base = re.match(r"(https?://[^/]+)", url)
    base_url = base.group(1) if base else ""

    root = _parse(body_html)
    page_text = _stats(root)[0]

    region, selected = root, False
    if mode == "article":
        candidate = _best_node(root)
        if candidate is not root:
            # Recall guard: never trade most of the page's prose for a tidy region.
            if page_text == 0 or _stats(candidate)[0] / page_text >= _MIN_RECALL:
                region, selected = candidate, True

    body_md = _write(region, base_url)
    header = f"# {title}\n\n" if title else ""
    if url:
        header += f"_Source: {url}_\n\n"
    return {
        "title": title,
        "url": url,
        "markdown": header + body_md,
        "text_chars": _stats(region)[0],
        "page_text_chars": page_text,
        "selected": selected,
    }
