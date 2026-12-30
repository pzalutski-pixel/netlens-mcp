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

Markup is read the way HTML defines it, end tags that may be omitted included, so
an element ends where it does in a browser.
"""

import re
from collections import defaultdict
from html import unescape
from html.parser import HTMLParser
from urllib.parse import urljoin

# Void elements never get an end tag.
_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
         "param", "source", "track", "wbr"}

# Elements that never render readable text. Safe to drop: this is about what a
# browser paints, not a guess about what the content "is".
_NON_RENDERING = {"script", "style", "noscript", "head", "title", "svg", "template", "canvas"}

# Block-level tags that are plausible containers for an article body.
_CANDIDATES = {"div", "section", "article", "main", "td", "blockquote", "body", "form"}

# Tags whose text is structural chrome rather than prose, for scoring purposes.
_CHROME_TAGS = {"nav", "footer", "header", "aside"}

_BLOCK_BREAK = {
    "p", "div", "section", "article", "main", "h1", "h2", "h3", "h4", "h5", "h6",
    "ul", "ol", "li", "table", "tr", "td", "th", "blockquote", "pre",
    "header", "footer", "nav", "aside",
}


class _Node:
    """An element or, when `tag` is None, a piece of text.

    `parent` is the enclosing open element, and `level` how many of those there are.
    `sink` is where this element's content goes: normally itself, None when the
    element is dropped, and an ancestor when it sits too deep to get a place of its
    own. `depth` is its distance from the root in the finished tree.
    """

    __slots__ = ("tag", "attrs", "children", "parent", "level", "sink", "depth", "text", "_stats")

    def __init__(self, tag, attrs=None, parent=None, text=None):
        self.tag = tag              # None for text nodes
        self.attrs = attrs or {}
        self.children = []
        self.parent = parent
        self.level = parent.level + 1 if parent else 0
        self.sink = self
        self.depth = 0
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


def _style_decls(style: str) -> dict:
    """Parse an inline style attribute into a {property: value} map, spaces removed."""
    out = {}
    for decl in style.split(";"):
        prop, sep, value = decl.partition(":")
        if sep:
            out[prop.strip().lower()] = value.replace(" ", "").strip().lower()
    return out


def _px(value: str | None) -> float | None:
    """Numeric length in px, or None if it isn't a plain length."""
    if not value:
        return None
    m = re.fullmatch(r"(-?(?:\d+(?:\.\d+)?|\.\d+))(px|pt|em|rem|%|vh|vw)?", value)
    return float(m.group(1)) if m else None


# clip/clip-path values used by the standard screen-reader-only idiom. Matched as
# geometry, not by class name: a rule named "sr-only" is a naming convention, but
# clipping an element to nothing is an observable fact about it.
_CLIP_HIDDEN = {"rect(0,0,0,0)", "rect(0px,0px,0px,0px)", "rect(1px,1px,1px,1px)", "inset(50%)", "inset(100%)"}


def _is_hidden(attrs: dict) -> bool:
    """Explicitly invisible in a browser, judged from this element's own attributes.

    Deliberately narrow: ARIA/HTML flags and inline style declarations only, never
    class or id names. Stylesheet-driven hiding needs a cascade and is out of scope
    here — a page that hides content via an external stylesheet will still leak it.
    """
    if attrs.get("aria-hidden") == "true":
        return True
    if "hidden" in attrs:
        # hidden="until-found" marks content the browser can reveal on find-in-page;
        # it is real content, so keep it.
        return (attrs.get("hidden") or "").strip().lower() != "until-found"

    style = attrs.get("style")
    if not style:
        return False
    d = _style_decls(style)

    if d.get("display") == "none":
        return True
    if d.get("visibility") in ("hidden", "collapse"):
        return True
    if d.get("content-visibility") == "hidden":
        return True

    opacity = _px(d.get("opacity"))
    if opacity is not None and opacity == 0:
        return True

    if _px(d.get("font-size")) == 0:
        return True

    if d.get("clip") in _CLIP_HIDDEN or d.get("clip-path") in _CLIP_HIDDEN:
        return True

    # Collapsed to nothing with the overflow clipped away.
    if d.get("overflow") == "hidden":
        w, h = _px(d.get("width")), _px(d.get("height"))
        if (w is not None and w <= 1) or (h is not None and h <= 1):
            return True

    # Parked far off-screen (the pre-clip-path screen-reader idiom).
    if d.get("position") in ("absolute", "fixed"):
        for prop in ("left", "top", "right", "bottom"):
            v = _px(d.get(prop))
            if v is not None and v <= -9999:
                return True
    if (_px(d.get("text-indent")) or 0) <= -9999:
        return True

    return False


def _is_ad(attrs: dict) -> bool:
    if any(k in attrs for k in _AD_ATTRS):
        return True
    ident = ((attrs.get("class") or "") + " " + (attrs.get("id") or "")).lower()
    return any(m in ident for m in _AD_MARKERS) if ident.strip() else False


# Elements nested deeper than this add no level of their own: their content joins
# the last level that fits. Browsers do the same at 512. Everything below walks the
# tree recursively, so this also keeps any page within Python's recursion limit.
_MAX_DEPTH = 256

# HTML lets many end tags be left out, and says what implies them. Without these
# rules every unclosed <p> or <li> would hold the rest of the page inside it.
_TABLE_PARTS = {"table", "caption", "colgroup", "thead", "tbody", "tfoot", "tr", "td", "th"}
_SECTIONS = {"thead", "tbody", "tfoot"}

# An end tag, or an implied one, never reaches out of these.
_SCOPE = {"table", "caption", "td", "th", "object", "template"}

# Starting one of these ends an open <p>.
_ENDS_P = {
    "address", "article", "aside", "blockquote", "center", "dd", "details", "dialog", "dir",
    "div", "dl", "dt", "fieldset", "figcaption", "figure", "footer", "form", "h1", "h2", "h3",
    "h4", "h5", "h6", "header", "hgroup", "hr", "li", "main", "menu", "nav", "ol", "p", "pre",
    "search", "section", "summary", "table", "ul",
}

# Start tag -> (open elements it ends, elements that stop the search for one).
_IMPLIED_END = {
    "li": ({"li"}, _SCOPE | {"ul", "ol", "menu"}),
    "dt": ({"dt", "dd"}, _SCOPE | {"dl"}),
    "dd": ({"dt", "dd"}, _SCOPE | {"dl"}),
    "option": ({"option"}, _SCOPE | {"select", "datalist"}),
    "optgroup": ({"option", "optgroup"}, _SCOPE | {"select"}),
}

# Start tag -> the open elements it can sit in directly. Whatever is open inside
# the nearest one ends.
_BELONGS_IN = {
    "td": {"tr"}, "th": {"tr"},
    "tr": _SECTIONS | {"table"},
    "thead": {"table"}, "tbody": {"table"}, "tfoot": {"table"},
    "caption": {"table"}, "colgroup": {"table"},
}

# What may appear in <head>. Anything else means the page left out </head>.
_HEAD_CONTENT = {"base", "link", "meta", "noscript", "script", "style", "template", "title"}

# A longer <base href> is ignored. It is written out in front of every relative link,
# so a page could otherwise turn a little markup into an unbounded amount of text.
_MAX_BASE_HREF = 2000


class _TreeBuilder(HTMLParser):
    """Builds a lightweight DOM. Drops only non-rendering and hidden elements.

    A dropped element is opened and closed like any other, so it ends exactly where
    it would in a browser; only its content goes nowhere. The page's title and
    <base href> are noted on the way.
    """

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = _Node("body")
        self.cur = self.root
        self.title = ""
        self.base_href = ""
        self._title_parts: list[str] | None = None      # collecting while a list
        self._open = defaultdict(list)                   # open elements by tag, innermost last

    def _innermost(self, tags):
        return max((self._open[t][-1] for t in tags if self._open[t]), key=lambda n: n.level, default=None)

    def _enclosing(self, tags, stop=frozenset()):
        """The nearest open element in `tags`, looking no further out than `stop`.

        Looked up by tag rather than by walking outwards, so the cost of a tag does
        not grow with how deep a page nests.
        """
        found = self._innermost(tags)
        if found is None:
            return None
        barrier = self._innermost(stop)
        return found if barrier is None or barrier.level <= found.level else None

    def _close_through(self, node):
        """Close `node` and everything open inside it."""
        while self.cur is not node:
            self._open[self.cur.tag].pop()
            self.cur = self.cur.parent
        self._open[node.tag].pop()
        self.cur = node.parent

    def _close_implied(self, tag):
        if self.cur.tag == "head" and tag not in _HEAD_CONTENT:
            self._close_through(self.cur)
        if tag in _ENDS_P:
            paragraph = self._enclosing({"p"}, _SCOPE | {"button"})
            if paragraph:
                self._close_through(paragraph)
        if tag in _IMPLIED_END:
            ends, stop = _IMPLIED_END[tag]
            while (node := self._enclosing(ends, stop)):
                self._close_through(node)
        elif tag in _BELONGS_IN:
            home = self._enclosing(_BELONGS_IN[tag], {"table"})
            while home and self.cur is not home:
                self._close_through(self.cur)

    def _add(self, node):
        """Put a node where the current element's content goes."""
        if self.cur.sink is not None:
            self.cur.sink.children.append(node)

    def handle_starttag(self, tag, attrs):
        if self._title_parts is not None:       # a title is text, whatever it looks like
            self._title_parts.append(self.get_starttag_text() or "")
            return
        a = dict(attrs)
        self._close_implied(tag)
        if tag in ("html", "body"):             # the root stands for both
            return
        if tag == "base" and not self.base_href and len(a.get("href") or "") <= _MAX_BASE_HREF:
            self.base_href = (a.get("href") or "").strip()
        if tag == "title" and not self.title and not self._open["svg"]:
            self._title_parts = []
        node = _Node(tag, a, self.cur)
        sink = self.cur.sink
        if sink is None or tag in _NON_RENDERING or _is_hidden(a) or _is_ad(a):
            node.sink = None
        elif tag in _VOID:
            self._add(node)
        elif sink.depth >= _MAX_DEPTH:
            node.sink = sink
        else:
            node.depth = sink.depth + 1
            self._add(node)
        if tag not in _VOID:
            self._open[tag].append(node)
            self.cur = node

    def handle_startendtag(self, tag, attrs):
        if tag in _VOID or self._title_parts is not None:
            self.handle_starttag(tag, attrs)
        elif tag not in _NON_RENDERING:
            self._add(_Node(tag, dict(attrs), self.cur))

    def handle_endtag(self, tag):
        if self._title_parts is not None:
            if tag not in ("title", "head"):
                self._title_parts.append(f"</{tag}>")
                return
            self.title = " ".join("".join(self._title_parts).split())
            self._title_parts = None
        # An end tag with no matching start in reach is a stray, and is ignored.
        node = self._enclosing({tag}, {"table"} if tag in _TABLE_PARTS else _SCOPE)
        if node:
            self._close_through(node)

    def handle_data(self, data):
        if self._title_parts is not None:
            self._title_parts.append(data)
            return
        if self.cur.tag == "head" and data.strip():
            self._close_through(self.cur)
        # NUL marks a finished block in the writer, and is not a character HTML allows.
        self._add(_Node(None, None, self.cur, data.replace("\0", "")))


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

# Markdown nested deeper than this is not told apart by its indentation any more, and
# the spaces would come to outweigh the text.
_MAX_INDENT = 20

# href schemes that are not places a reader can go.
_NON_NAVIGABLE_SCHEMES = {"javascript", "data", "blob", "about"}


def _rows_of(table: _Node) -> list[_Node]:
    """<tr> descendants belonging to this table, not to a table nested inside it."""
    rows: list[_Node] = []

    def walk(n: _Node):
        for c in n.children:
            if c.tag == "tr":
                rows.append(c)
            elif c.tag == "table":
                continue          # belongs to the nested table
            elif c.tag is not None:
                walk(c)

    walk(table)
    return rows


# A grid with no header cells and a large share of blank cells is a list of items
# laid out in a table, not tabular data. Measured across real pages: genuine data
# tables carried 2-7 header cells and no empty cells at all, while item lists had
# no header cells and 40-57% empty. Both signals are required, so a data table
# that happens to use <td> for its headers is not discarded for a few gaps.
_LIST_EMPTY_SHARE = 0.25


def _is_layout_table(table: _Node) -> bool:
    """True when a <table> is page scaffolding rather than tabular data.

    Judged from structure, which is observable, rather than from class names.
    A table holding another table is a layout container - data tables do not nest.
    A single row or single column is a wrapper, not a grid.
    """
    def contains_table(n: _Node) -> bool:
        return any(c.tag == "table" or (c.tag is not None and contains_table(c))
                   for c in n.children)

    if contains_table(table):
        return True
    rows = _rows_of(table)
    if len(rows) < 2:
        return True

    cells = [c for r in rows for c in r.children if c.tag in ("td", "th")]
    if not cells:
        return True
    widest = max((sum(1 for c in r.children if c.tag in ("td", "th")) for r in rows), default=0)
    if widest < 2:
        return True

    has_headers = any(c.tag == "th" for c in cells)
    empty_share = sum(1 for c in cells if _stats(c)[0] == 0) / len(cells)
    return not has_headers and empty_share > _LIST_EMPTY_SHARE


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
    def __init__(self, base_url: str = "", page_url: str = "", links: str = "inline"):
        self.base_url = base_url
        self.page_url = (page_url or "").split("#")[0]
        self.links = links
        self.bufs: list[list[str]] = [[]]
        self.list_stack: list[list] = []
        self.code_blocks: list[str] = []
        self.in_cell = False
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
        """Resolve a href against the page URL per RFC 3986.

        Hand-rolling this only covers the cases you think of: "//host" and
        "/path" are easy, but a bare relative reference like "item?id=1" or
        "../x" resolves against the page's directory, and getting that wrong
        emits links the reader cannot follow.
        """
        base = self.base_url or self.page_url
        if not base:
            return "https:" + href if href.startswith("//") else href
        try:
            return urljoin(base, href)
        except ValueError:
            return href

    def _link(self, text: str, href: str) -> str:
        """Render a link. URL characters are a large share of output on link-heavy
        pages, and a link pointing back into the page being read is never useful to
        the reader, so those are always emitted as plain text."""
        if not href or href.startswith("#") or self.links == "none":
            return text
        # Schemes that name no destination: script handlers used as click targets,
        # inline payloads, browser-internal URLs. Judged by scheme, so this stays
        # correct as sites change.
        if href.split(":", 1)[0].strip().lower() in _NON_NAVIGABLE_SCHEMES:
            return text
        target = self._resolve(href)
        if self.page_url and target.split("#")[0] == self.page_url:
            return text          # self-referential anchor (table of contents, backlink)
        return f"[{text}]({target})"

    def walk(self, node: _Node):
        if node.tag is None:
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
            self.emit(self._link(text, href))
            return
        if tag == "table":
            if _is_layout_table(node):
                # Render its contents inline instead: the cells are page regions,
                # not data. Emitting them as a grid nests one table's pipes inside
                # another's cells and escapes them, which is unreadable.
                for c in node.children:
                    self.walk(c)
            else:
                self.emit(_render_table(self._table_rows(node)))
            return
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            text = " ".join(self._capture(node).split())    # a heading is one line
            if text:
                self.emit("\n\n" + "#" * int(tag[1]) + f" {text}\n\n")
            return
        if tag == "pre":
            self._code_block(_raw_text(node))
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
            depth = min(max(0, len(self.list_stack) - 1), _MAX_INDENT)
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
        elif tag == "code":
            prefix = suffix = "`"
        elif tag == "blockquote":
            prefix, suffix = "\n\n> ", "\n"
        elif tag in _BLOCK_BREAK:
            prefix = suffix = "\n"

        self.emit(prefix)
        for c in node.children:
            self.walk(c)
        self.emit(suffix)

    def _code_block(self, code: str):
        """Fence preformatted text exactly as it is.

        The block is set aside and a marker emitted in its place, so the whitespace
        clean-up that suits prose never touches it.
        """
        code = code.removeprefix("\n").rstrip("\n")    # a newline after <pre> is not content
        if not code.strip():
            return
        longest = max((len(run) for run in re.findall("`+", code)), default=0)
        if self.in_cell:                 # a table cell holds one line
            ticks = "`" * (longest + 1)
            pad = " " if longest else ""
            self.emit(f"{ticks}{pad}{' '.join(code.split())}{pad}{ticks}")
            return
        fence = "`" * max(3, longest + 1)
        self.emit(f"\n\n\0{len(self.code_blocks)}\0\n\n")
        self.code_blocks.append(f"{fence}\n{code}\n{fence}")

    def _table_rows(self, table: _Node) -> list[list[tuple]]:
        rows: list[list[tuple]] = []
        outer, self.in_cell = self.in_cell, True
        for tr in _rows_of(table):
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
        self.in_cell = outer
        return rows

    def result(self) -> str:
        text = _tidy("".join(self.bufs[0]))
        return re.sub("\0(\\d+)\0", lambda m: self.code_blocks[int(m.group(1))], text)


# Children of a <pre> that start on a new line. Cells share their row's line.
_OWN_LINE = _BLOCK_BREAK - {"td", "th"}


def _raw_text(node: _Node) -> str:
    """The text of a <pre> as displayed: characters unchanged, no Markdown added.
    A line break or a block-level child starts a new line, as it does on screen."""
    out: list[str] = []

    def new_line():
        if out and not out[-1].endswith("\n"):
            out.append("\n")

    def walk(n: _Node):
        for c in n.children:
            if c.tag is None:
                if c.text:
                    out.append(c.text)
            elif c.tag == "br":
                out.append("\n")
            elif c.tag in _OWN_LINE:
                new_line()
                walk(c)
                new_line()
            else:
                walk(c)

    walk(node)
    return "".join(out)


def _int_attr(value, default: int) -> int:
    try:
        return max(1, int(value))
    except (TypeError, ValueError):
        return default


# A table is written out as a full grid, and markup of a few bytes can ask for one of
# any size. HTML itself limits a colspan to 1000; the total covers everything else, at
# a size no page meant for reading comes near.
_MAX_COLSPAN = 1000
_MAX_GRID = 250_000


def _render_table(rows: list[list[tuple]]) -> str:
    """Render rows of (text, colspan, rowspan) cells as a GFM table.

    Expands spans onto an explicit grid: a rowspan repeats its value down the
    first column; a colspan keeps the value in its first column and blanks the
    rest, so columns stay aligned. A grid over the size limit is written as plain
    lines, one per row, which keeps the text without the padding.
    """
    def as_lines() -> str:
        return "\n\n" + "\n".join(" ".join(text for text, _, _ in row if text) for row in rows) + "\n\n"

    matrix: dict[tuple[int, int], str] = {}
    occupied: set[tuple[int, int]] = set()
    nrows = len(rows)
    maxc = 0
    for r, raw in enumerate(rows):
        c = 0
        for text, colspan, rowspan in raw:
            colspan, rowspan = min(colspan, _MAX_COLSPAN), min(rowspan, nrows - r)
            if len(occupied) + colspan * rowspan > _MAX_GRID:
                return as_lines()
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
    if nrows * maxc > _MAX_GRID:
        return as_lines()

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


def _parse(html: str) -> _TreeBuilder:
    builder = _TreeBuilder()
    builder.feed(html)
    # What the parser holds back at the end is either text, kept in case an entity
    # goes on, or a tag that never finishes, which shows nothing. Its own close()
    # would rescan the rest of the page once for every unfinished tag.
    if not builder.rawdata.startswith("<"):
        builder.handle_data(unescape(builder.rawdata))
    return builder


def _write(node: _Node, base_url: str, page_url: str = "", links: str = "inline") -> str:
    writer = _Writer(base_url, page_url, links)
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
    return _write(_parse(html).root, base_url)


_HEADING_RE = re.compile(r"^(#{1,6})[ \t]+(\S.*)$", re.M)
_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$", re.M)


def _fenced_spans(markdown: str) -> list[tuple[int, int]]:
    """(start, end) of every fenced code block. A fence closes on a line holding
    only the same character, at least as many times. One that is never closed is
    not counted, so a stray ``` cannot hide the rest of the headings."""
    spans = []
    opened = None
    for m in _FENCE_RE.finditer(markdown):
        run, rest = m.group(1), m.group(2)
        if opened is None:
            if run[0] == "~" or "`" not in rest:
                opened = m
        elif run[0] == opened.group(1)[0] and len(run) >= len(opened.group(1)) and not rest.strip():
            spans.append((opened.start(), m.end()))
            opened = None
    return spans


def split_sections(markdown: str) -> list[dict]:
    """Split Markdown into sections at heading boundaries.

    Returns [{level, title, body}] in document order. Text before the first
    heading becomes an untitled level-0 section so nothing is lost. A line that
    looks like a heading inside a code block is code.
    """
    code = _fenced_spans(markdown)
    marks, i = [], 0
    for m in _HEADING_RE.finditer(markdown):
        while i < len(code) and code[i][1] < m.start():
            i += 1
        if i == len(code) or m.start() < code[i][0]:
            marks.append(m)
    if not marks:
        return [{"level": 0, "title": "", "body": markdown}]

    sections = []
    if markdown[:marks[0].start()].strip():
        sections.append({"level": 0, "title": "", "body": markdown[:marks[0].start()].strip()})
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(markdown)
        sections.append({
            "level": len(m.group(1)),
            "title": m.group(2).strip(),
            "body": markdown[m.start():end].strip(),
        })
    return sections


def outline(markdown: str) -> str:
    """An indented table of contents with each section's size.

    Large pages cost the reader far more in headings-plus-prose than they do in
    the part actually wanted; this lets a caller see the shape of a document and
    ask for one section instead of all of it.
    """
    lines = []
    for s in split_sections(markdown):
        if not s["title"]:
            continue
        indent = "  " * max(0, s["level"] - 1)
        lines.append(f"{indent}- {s['title']}  ({len(s['body']):,} chars)")
    return "\n".join(lines)


def _plain(title: str) -> str:
    """Heading text for comparison: no link targets, markup or permalink signs."""
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", title[:1000])
    return re.sub(r"[*`]", "", text).strip(" #\u00b6").lower()


def select_section(markdown: str, wanted: str) -> str | None:
    """One section and everything nested under it, matched on heading text.

    Matching is case-insensitive. A heading that is exactly `wanted` wins; failing
    that, the first that contains it, because a caller working from an outline will
    not reproduce punctuation exactly. Between equal matches the page's own title
    comes last: everything is nested under it, so it stands for the whole page.
    """
    sections = split_sections(markdown)
    needle = _plain(wanted)
    if not needle:
        return None
    titles = [_plain(s["title"]) for s in sections]
    first = next((i for i, title in enumerate(titles) if title), 0)
    page_title = titles[first] if sections[first]["level"] == 1 else ""

    def rank(i: int) -> tuple:
        is_page_title = sections[i]["level"] == 1 and titles[i] in page_title
        return titles[i] != needle, is_page_title, i

    matches = [i for i, title in enumerate(titles) if needle in title]
    if not matches:
        return None
    found = min(matches, key=rank)
    parts = [sections[found]["body"]]
    for nxt in sections[found + 1:]:
        if nxt["level"] <= sections[found]["level"] and nxt["title"]:
            break
        parts.append(nxt["body"])           # a subsection of the match
    return "\n\n".join(p for p in parts if p)


def _link_base(url: str, base_href: str) -> str:
    """What relative links on the page resolve against: its address, unless the
    page names another with <base href>."""
    try:
        base = urljoin(url, base_href)
    except ValueError:
        return url
    return base if base.startswith(("http://", "https://")) else url


def page_to_markdown(html: str, url: str = "", mode: str = "article", links: str = "inline") -> dict:
    """Convert a full HTML page to Markdown.

    mode="article" selects the highest-scoring content subtree; mode="full" keeps
    the whole body. links="none" drops URL targets, keeping only link text.

    Returns {title, url, markdown, text_chars, page_text_chars, selected, warning}.
    `warning` is set when the page carries almost no readable text despite a large
    HTML payload — the signature of a client-rendered shell whose content is only
    assembled by JavaScript. Reporting that beats returning an empty string with a
    success status, which an agent cannot distinguish from a genuinely empty page.
    """
    page = _parse(html)
    root, title = page.root, page.title
    page_text = _stats(root)[0]

    region, selected = root, False
    if mode == "article":
        candidate = _best_node(root)
        if candidate is not root:
            # Recall guard: never trade most of the page's prose for a tidy region.
            if page_text == 0 or _stats(candidate)[0] / page_text >= _MIN_RECALL:
                region, selected = candidate, True

    body_md = _write(region, _link_base(url, page.base_href), url, links)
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
        "warning": _shell_warning(page_text, len(html)),
    }


# A page carrying real markup but almost no readable text is a client-rendered
# shell: the content is assembled by JavaScript that this reader does not execute.
# The HTML floor is deliberately low — an app shell can be a few KB (excalidraw.com
# ships 6.8KB containing ~10 characters of text) — but high enough that a genuinely
# small page like example.com, which is mostly text, is not flagged.
_SHELL_MIN_HTML = 2_000
_SHELL_MAX_TEXT = 500


def _shell_warning(page_text: int, raw_chars: int) -> str | None:
    """Report the measurement, not a diagnosis.

    A near-empty page can be a client-rendered shell, a bot-verification wall, a
    consent interstitial or a soft error page, and they are indistinguishable from
    the response alone. Naming one cause would be a guess that reads as fact, and
    guessing from page wording is exactly the kind of rule that rots. State what
    was measured and let the caller interpret it.
    """
    if page_text < _SHELL_MAX_TEXT and raw_chars > _SHELL_MIN_HTML:
        return (
            f"Only {page_text} characters of readable text were found in "
            f"{raw_chars:,} characters of HTML, so the content you asked for is "
            f"probably not in the response the server sent. Common causes are a "
            f"page assembled client-side by JavaScript (which this reader does not "
            f"execute), a bot-verification or consent interstitial, or a login wall."
        )
    return None
