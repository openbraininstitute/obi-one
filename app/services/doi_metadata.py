"""Service for fetching publication metadata from a DOI resolver.

Currently uses the Crossref REST API (https://api.crossref.org).
To switch providers, update the implementation in this module without
changing the public interface (fetch_publication_metadata).
"""

import re
from html.parser import HTMLParser
from http import HTTPStatus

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
        # Set while inside a sup/sub: its marker, the text so far, and its nesting depth
        self._marker: str | None = None
        self._marked: list[str] = []
        self._marked_depth = 0
        # Set right after a sup/sub, to decide on the whitespace that follows it
        self._after_marked = False
        self._pending_space = False

    @staticmethod
    def _collapse(text: str) -> str:
        return re.sub(r"\s+", " ", text).strip()

    def _start_marked(self, marker: str) -> None:
        text = "".join(self._words).rstrip()
        self._words = [text] if text else []
        self._marker = marker
        self._marked = []
        self._marked_depth = 1

    def _finish_marked(self) -> None:
        content = self._collapse("".join(self._marked))
        if content and self._marker is not None:
            self._words.append(self._marker + (f"{{{content}}}" if len(content) > 1 else content))
            self._after_marked = True
            self._pending_space = False
        self._marker = None
        self._marked = []

    def _end_paragraph(self) -> None:
        if self._marker is not None:
            self._finish_marked()
        text = self._collapse("".join(self._words))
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
        if name in MARKER_ELEMENTS:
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
        if name in MARKER_ELEMENTS and self._marker is not None:
            self._marked_depth -= 1
            if self._marked_depth == 0:
                self._finish_marked()

    def handle_data(self, data: str) -> None:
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
    that whitespace is collapsed and character references are decoded.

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
