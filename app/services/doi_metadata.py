"""Service for fetching publication metadata from a DOI resolver.

Currently uses the Crossref REST API (https://api.crossref.org).
To switch providers, update the implementation in this module without
changing the public interface (fetch_publication_metadata).
"""

import dataclasses
import re
from html.parser import HTMLParser
from http import HTTPStatus
from itertools import starmap

import httpx

from app.errors import ApiError, ApiErrorCode
from app.logger import L

CROSSREF_API_BASE_URL = "https://api.crossref.org"

# Longest abstract, in characters, that is parsed. html.parser takes quadratic time on some
# malformed input (about 2.5 s for 20,000 characters of repeated "<a "), and the markup comes
# from the publisher. Abstracts are 1-3 thousand characters, including their markup.
MAX_ABSTRACT_LENGTH = 20_000

# Elements that start a new paragraph. Everything else (italic, links, cross-references, ...)
# is inline, so its text joins the surrounding words.
BLOCK_ELEMENTS = frozenset(
    {
        "abstract",
        "boxed-text",
        "break",
        "br",
        "caption",
        "disp-quote",
        "list",
        "list-item",
        "p",
        "sec",
        "title",
    }
)

# Inline elements kept as markers, as they carry meaning in plain text: 10^3, CO_2.
MARKER_ELEMENTS = {"sup": "^", "sub": "_"}

# Characters that, after a sup/sub, close the word it belongs to, so the whitespace before them
# is dropped: punctuation, closing brackets, % and the en and em dashes. A hyphen-minus is not
# one: "worms^1 - sea" keeps its spaces.
CLOSING_CHARACTERS = frozenset(",.;:!?)]}%\u2013\u2014")


# A formula is often given twice, as TeX (`tex-math`) and as MathML (`math`). The publisher puts
# them together in `alternatives` or directly in the formula element.
FORMULA_CONTAINERS = frozenset({"alternatives", "disp-formula", "inline-formula"})
FORMULA_START_ELEMENTS = FORMULA_CONTAINERS | {"math", "tex-math"}

# MathML elements whose text is a token of the formula.
MATH_TOKEN_ELEMENTS = frozenset({"mi", "mn", "mo", "mtext"})
# MathML elements with a base followed by scripts, and the marker of each script.
MATH_SCRIPT_MARKERS = {"msup": "^", "msub": "_", "msubsup": "_^"}
# The only MathML elements that are written. A formula with any other element (fractions, roots,
# matrices, fences, ...) is dropped: writing it as plain text would run its numbers together.
SUPPORTED_MATH_ELEMENTS = (
    MATH_TOKEN_ELEMENTS
    | MATH_SCRIPT_MARKERS.keys()
    | MARKER_ELEMENTS.keys()
    | {"math", "mrow", "mstyle", "mspace"}
)
# The start of a tag, comment or declaration, as opposed to a "<" in text such as "p < 0.05"
TAG_START = re.compile(r"<[A-Za-z/!?]")


def collapse_whitespace(text: str) -> str:
    """Replace every run of whitespace by one space, and strip the text."""
    return re.sub(r"\s+", " ", text).strip()


def format_script(marker: str, content: str) -> str:
    """Write a superscript or subscript: `^2` or `_{ij}`, with braces for several characters."""
    if not content:
        return ""
    return marker + (f"{{{content}}}" if len(content) > 1 else content)


def render_math_element(name: str, parts: list[str]) -> str:
    """Write a supported MathML element as text, from the text of its children."""
    if name == "mtext":
        # Its edge spaces separate words from the neighbouring tokens
        return re.sub(r"\s+", " ", "".join(parts))
    if name in MATH_TOKEN_ELEMENTS:
        return collapse_whitespace("".join(parts))
    if name in MARKER_ELEMENTS:
        return format_script(MARKER_ELEMENTS[name], collapse_whitespace("".join(parts)))
    if name in MATH_SCRIPT_MARKERS:
        base, *scripts = parts or [""]
        markers = MATH_SCRIPT_MARKERS[name]
        return base + "".join(starmap(format_script, zip(markers, scripts, strict=False)))
    if name == "mspace":
        return " "
    return "".join(parts)


@dataclasses.dataclass
class FormulaFrame:
    """What a formula container (`alternatives`, `inline-formula`, ...) holds so far."""

    name: str
    tex: list[str] = dataclasses.field(default_factory=list)
    math: list[str] = dataclasses.field(default_factory=list)
    other: list[str] = dataclasses.field(default_factory=list)

    def representation(self) -> str:
        """The one way of writing the formula that is kept: its TeX, else its MathML, else text.

        TeX is kept over MathML because it is the source of the formula, and can be written
        exactly. Keeping both would give the formula twice.
        """
        if self.tex:
            return collapse_whitespace(" ".join(self.tex))
        if self.math:
            return collapse_whitespace(" ".join(self.math))
        return collapse_whitespace("".join(self.other))


@dataclasses.dataclass
class MathFrame:
    """A MathML element that is open, with the text of its children so far."""

    name: str
    parts: list[str] = dataclasses.field(default_factory=list)


class FormulaCollector:
    """Collects the text of a formula from the elements that make it up.

    A formula starts at a container (`inline-formula`, `alternatives`, ...), a `tex-math` or a
    `math` element, and is finished when that element ends. Only one way of writing a container's
    formula is kept (see `FormulaFrame.representation`). MathML is written with a stack of the
    open elements rather than recursively, so deep nesting is no problem. It is written only if
    all its elements are in SUPPORTED_MATH_ELEMENTS, else it is dropped. Superscripts and
    subscripts inside a formula are written with `^` and `_`, like those outside of one.
    """

    def __init__(self) -> None:
        """Start outside of any formula."""
        self._containers: list[FormulaFrame] = []
        self._math: list[MathFrame] = []
        self._tex: list[str] | None = None
        self._math_supported = True
        self._results: list[str] = []

    @property
    def active(self) -> bool:
        """Whether a formula has started and is not finished."""
        return bool(self._containers or self._math or self._tex is not None)

    def start(self, name: str) -> None:
        """Handle the start of an element, inside or at the start of a formula."""
        # TeX holds text only: an element starting means that it has ended
        self._close_tex()
        if self._math:
            self._math_supported &= name in SUPPORTED_MATH_ELEMENTS
            self._math.append(MathFrame(name))
        elif name in FORMULA_CONTAINERS:
            self._containers.append(FormulaFrame(name))
        elif name == "tex-math":
            self._tex = []
        elif name == "math" or name in MARKER_ELEMENTS:
            self._math_supported = True
            self._math.append(MathFrame(name))
        # Other elements (labels, graphics, ...) only hold text, which is kept as it comes

    def data(self, text: str) -> None:
        """Handle text inside a formula."""
        if self._tex is not None:
            self._tex.append(text)
        elif self._math:
            frame = self._math[-1]
            if frame.name in MATH_TOKEN_ELEMENTS | MARKER_ELEMENTS.keys():
                frame.parts.append(text)
        elif self._containers:
            self._containers[-1].other.append(text)

    def end(self, name: str) -> str | None:
        """Handle the end of an element. Returns the text of the formula once it is complete."""
        if name in FORMULA_CONTAINERS and any(frame.name == name for frame in self._containers):
            self._close_tex()
            self._close_math(None)
            self._close_containers(name)
        elif name == "tex-math":
            self._close_tex()
        elif self._math:
            self._close_math(name)
        return self._take_result()

    def flush(self) -> str | None:
        """Finish whatever is open, e.g. at the end of a paragraph, and return the text."""
        self._close_tex()
        self._close_math(None)
        self._close_containers(None)
        return self._take_result()

    def _take_result(self) -> str | None:
        if self.active or not self._results:
            return None
        text = " ".join(self._results)
        self._results = []
        return text

    def _deliver(self, kind: str, text: str) -> None:
        """Hand over the text of a finished part to the container it is in, or to the result."""
        if not text:
            return
        if not self._containers:
            self._results.append(text)
            return
        frame = self._containers[-1]
        if kind == "tex":
            frame.tex.append(text)
        elif kind == "math":
            frame.math.append(text)
        else:
            frame.other.append(text)

    def _close_tex(self) -> None:
        if self._tex is not None:
            text = collapse_whitespace("".join(self._tex))
            self._tex = None
            self._deliver("tex", text)

    def _close_math(self, name: str | None) -> None:
        """Close the open MathML elements, down to the innermost one called `name` (all if None)."""
        if name is not None and not any(frame.name == name for frame in self._math):
            return
        while self._math:
            frame = self._math.pop()
            text = render_math_element(frame.name, frame.parts)
            if self._math:
                self._math[-1].parts.append(text)
            elif frame.name != "math":
                self._deliver("other", collapse_whitespace(text))
            elif self._math_supported:
                self._deliver("math", collapse_whitespace(text))
            if frame.name == name:
                break

    def _close_containers(self, name: str | None) -> None:
        """Close the open containers, down to the innermost one called `name` (all if None)."""
        while self._containers:
            frame = self._containers.pop()
            self._deliver("other", frame.representation())
            if frame.name == name:
                break


class JatsTextExtractor(HTMLParser):
    """Collects the text of a JATS fragment, one paragraph per block element.

    A title outside of any section is left out: it only labels the abstract ("Abstract"), and
    the publication has its own title. Section titles ("Methods") are kept. A title holds inline
    text only, so an unclosed one ends where the next block element starts, instead of
    swallowing the text after it.

    Superscripts and subscripts become `^` and `_` markers glued to the text before them, with
    braces around more than one character: `10^3`, `worms^{1-3}`, `CO_2`. The whitespace that
    publishers put around such elements for indentation is dropped, except where a space is
    needed: after one, it stays unless closing punctuation or a dash follows.

    Formulas are written by a FormulaCollector: one way of writing each, with MathML as text.

    HTMLParser rather than an XML parser: Crossref's fragments use a `jats:` prefix that is
    never declared, and may be unbalanced, which an XML parser rejects. Only JATS elements are
    known as block elements, so other HTML (lists, divs, headings) is not split into paragraphs.
    """

    def __init__(self) -> None:
        """Start with no text collected."""
        super().__init__(convert_charrefs=True)
        self.paragraphs: list[str] = []
        self._words: list[str] = []
        self._section_depth = 0
        self._skipping_title = False
        self._formula = FormulaCollector()
        # Set while inside a sup/sub: its marker, the text so far, and its nesting depth
        self._marker: str | None = None
        self._marked: list[str] = []
        self._marked_depth = 0
        # Set right after a sup/sub, to decide on the whitespace that follows it
        self._after_marked = False
        self._pending_space = False

    def _start_marked(self, marker: str) -> None:
        text = "".join(self._words).rstrip()
        self._words = [text] if text else []
        self._marker = marker
        self._marked = []
        self._marked_depth = 1

    def _finish_marked(self) -> None:
        content = collapse_whitespace("".join(self._marked))
        if content and self._marker is not None:
            self._words.append(format_script(self._marker, content))
            self._after_marked = True
            self._pending_space = False
        self._marker = None
        self._marked = []

    def _end_paragraph(self) -> None:
        if self._formula.active:
            self._add_formula(self._formula.flush())
        if self._marker is not None:
            self._finish_marked()
        text = collapse_whitespace("".join(self._words))
        if text:
            self.paragraphs.append(text)
        self._words = []
        self._after_marked = False
        self._pending_space = False

    @staticmethod
    def _local_name(tag: str) -> str:
        return tag.rsplit(":", maxsplit=1)[-1]

    def handle_starttag(self, tag: str, attrs: list) -> None:  # ruff: ignore[unused-method-argument]
        name = self._local_name(tag)
        if name in BLOCK_ELEMENTS:
            self._end_paragraph()
            self._skipping_title = name == "title" and self._section_depth == 0
        if name == "sec":
            self._section_depth += 1
        if self._formula.active or name in FORMULA_START_ELEMENTS:
            self._formula.start(name)
        elif name in MARKER_ELEMENTS:
            if self._marker is None:
                self._start_marked(MARKER_ELEMENTS[name])
            else:
                self._marked_depth += 1

    def handle_endtag(self, tag: str) -> None:
        name = self._local_name(tag)
        if name in BLOCK_ELEMENTS:
            self._end_paragraph()
            self._skipping_title = False
        if name == "sec":
            self._section_depth = max(self._section_depth - 1, 0)
        if self._formula.active:
            self._add_formula(self._formula.end(name))
        elif name in MARKER_ELEMENTS and self._marker is not None:
            self._marked_depth -= 1
            if self._marked_depth == 0:
                self._finish_marked()

    def _add_formula(self, text: str | None) -> None:
        if text:
            self._add_text(text)

    def handle_data(self, data: str) -> None:
        if self._formula.active:
            self._formula.data(data)
        else:
            self._add_text(data)

    def _add_text(self, data: str) -> None:
        if self._skipping_title:
            return
        if self._marker is not None:
            self._marked.append(data)
            return
        if self._after_marked:
            # Whitespace after a sup/sub is dropped before closing punctuation or a dash
            had_space = self._pending_space or data[0].isspace()
            data = data.lstrip()
            if not data:
                self._pending_space = had_space
                return
            self._after_marked = False
            self._pending_space = False
            if had_space and data[0] not in CLOSING_CHARACTERS:
                data = " " + data
        self._words.append(data)

    def close(self) -> None:
        super().close()
        self._end_paragraph()


def strip_jats_markup(text: object) -> str | None:
    """Reduce a Crossref abstract to plain text.

    Crossref returns abstracts as JATS XML, e.g. a title and a paragraph per section, with
    nested inline markup. All tags are removed and their text is kept, so structured abstracts
    keep every section, with its title. Only a title outside of any section, which is just the
    label "Abstract", is dropped. Titles and paragraphs become separate paragraphs, separated by
    a blank line, and character references are decoded. Superscripts and subscripts are written
    with `^` and `_`, with braces around more than one character, e.g. `10^3`, `worms^{1-3}`.
    The result is plain text, not HTML: text such as `&lt;b&gt;` comes out as `<b>`, so a
    consumer that displays it as HTML has to escape it. Text without markup is kept, except
    that whitespace is collapsed (blank lines still separate paragraphs) and character
    references are decoded.

    A formula is kept once: its TeX (e.g. `$$x^2$$`) if it has any, else its MathML written as
    text, e.g. `x^2` for `msup`. Only simple MathML is written (tokens, scripts, grouping). A
    formula with fractions, roots, fences or other layouts is dropped, as plain text would run
    its numbers together. TeX inside CDATA is dropped.

    Returns None when there is no text left, when `text` is not a string, and when it is longer
    than MAX_ABSTRACT_LENGTH characters, which is not parsed.
    """
    if not isinstance(text, str):
        return None
    if len(text) > MAX_ABSTRACT_LENGTH:
        L.warning(
            "Not parsing an abstract of %d characters (limit %d)", len(text), MAX_ABSTRACT_LENGTH
        )
        return None
    if not TAG_START.search(text):
        # Plain text has no paragraph elements: its blank lines separate the paragraphs
        text = "".join(f"<p>{paragraph}</p>" for paragraph in re.split(r"\n\s*\n", text))
    extractor = JatsTextExtractor()
    extractor.feed(text)
    extractor.close()
    return "\n\n".join(extractor.paragraphs) or None


def fetch_publication_metadata(
    *,
    doi: str,
    http_client: httpx.Client,
) -> dict:
    """Fetch publication metadata from Crossref for a given DOI.

    Args:
        doi: the DOI identifier (e.g. "10.1038/nature12373").
        http_client: shared httpx client instance.

    Returns:
        A dictionary with keys: DOI, title, authors, publication_year, abstract.

    Raises:
        ApiError: if the DOI cannot be resolved or the response is invalid.
    """
    url = f"{CROSSREF_API_BASE_URL}/works/{doi}"

    try:
        response = http_client.request(
            method="GET",
            url=url,
            headers={"Accept": "application/json"},
            follow_redirects=True,
        )
    except httpx.RequestError as e:
        L.warning("Crossref API request error for DOI %s: %r", doi, e)
        raise ApiError(
            message="Failed to connect to Crossref API",
            error_code=ApiErrorCode.GENERIC_ERROR,
            http_status_code=HTTPStatus.BAD_GATEWAY,
        ) from e

    if response.status_code == HTTPStatus.NOT_FOUND:
        raise ApiError(
            message=f"DOI not found in Crossref: {doi}",
            error_code=ApiErrorCode.INVALID_REQUEST,
            http_status_code=HTTPStatus.NOT_FOUND,
        )

    if not response.is_success:
        L.warning("Crossref API error for DOI %s: status %s", doi, response.status_code)
        raise ApiError(
            message=f"Crossref API returned status {response.status_code}",
            error_code=ApiErrorCode.GENERIC_ERROR,
            http_status_code=HTTPStatus.BAD_GATEWAY,
        )

    data = response.json()
    message = data.get("message", {})

    # Extract title (Crossref returns a list of titles)
    titles = message.get("title", [])
    title = titles[0] if titles else None

    # Extract authors
    authors = _extract_authors(message.get("author", []))

    # Extract publication year
    publication_year = _extract_publication_year(message)

    # Extract abstract (Crossref returns it as JATS XML)
    abstract = strip_jats_markup(message.get("abstract"))

    return {
        "DOI": doi,
        "title": title,
        "authors": authors or None,
        "publication_year": publication_year,
        "abstract": abstract,
    }


def _extract_authors(raw_authors: list[dict]) -> list[dict]:
    """Extract author names from the Crossref response.

    Returns a list of dicts with given_name and family_name keys,
    matching the entitycore Author schema.
    """
    authors: list[dict] = []
    for author in raw_authors:
        given = author.get("given", "")
        family = author.get("family", "")
        if given or family:
            authors.append({"given_name": given, "family_name": family})
    return authors


def _extract_publication_year(message: dict) -> int | None:
    """Extract the publication year from the Crossref metadata.

    Tries published-print, then published-online, then issued.
    """
    for field in ("published-print", "published-online", "issued"):
        date_info = message.get(field, {})
        date_parts = date_info.get("date-parts", [[]])
        if date_parts and date_parts[0] and date_parts[0][0]:
            return int(date_parts[0][0])
    return None
