"""Tests for app.services.doi_metadata — DOI metadata fetching."""

import json
import sys
from http import HTTPStatus
from unittest.mock import MagicMock

import httpx
import pytest

from app.errors import ApiError, ApiErrorCode
from app.services import doi_metadata
from app.services.doi_metadata import (
    MAX_ABSTRACT_LENGTH,
    _extract_authors,
    _extract_publication_year,
    fetch_publication_metadata,
    strip_jats_markup,
)

DOI = "10.1038/nature12345"

CROSSREF_RESPONSE_JSON = {
    "status": "ok",
    "message-type": "work",
    "message": {
        "DOI": DOI,
        "title": ["Groundbreaking research"],
        "author": [
            {"given": "J.", "family": "Parker", "sequence": "first"},
            {"given": "A. C.", "family": "Smith", "sequence": "additional"},
        ],
        "published-print": {"date-parts": [[2025, 1]]},
        "published-online": {"date-parts": [[2025, 1, 7]]},
        "abstract": "<p>We describe a new groundbreaking research.</p>",
    },
}


def _make_response(status_code: int = 200, json_data: dict | None = None) -> httpx.Response:
    """Build a real httpx.Response."""
    content = json.dumps(json_data or {}).encode()
    return httpx.Response(
        status_code=status_code,
        content=content,
        headers={"content-type": "application/json"},
    )


class TestFetchPublicationMetadata:
    def test_success(self):
        """Metadata is correctly extracted from a successful Crossref response."""
        http_client = MagicMock()
        http_client.request.return_value = _make_response(200, CROSSREF_RESPONSE_JSON)

        result = fetch_publication_metadata(doi=DOI, http_client=http_client)

        assert result["DOI"] == DOI
        assert result["title"] == "Groundbreaking research"
        assert len(result["authors"]) == 2
        assert result["authors"][0] == {"given_name": "J.", "family_name": "Parker"}
        assert result["authors"][1] == {"given_name": "A. C.", "family_name": "Smith"}
        assert result["publication_year"] == 2025
        assert "groundbreaking" in result["abstract"]

    def test_doi_not_found(self):
        """A 404 from Crossref raises ApiError with NOT_FOUND status."""
        http_client = MagicMock()
        http_client.request.return_value = _make_response(404, {"message": "not found"})

        with pytest.raises(ApiError) as exc_info:
            fetch_publication_metadata(doi="10.1234/nonexistent", http_client=http_client)

        assert exc_info.value.http_status_code == HTTPStatus.NOT_FOUND
        assert exc_info.value.error_code == ApiErrorCode.INVALID_REQUEST

    def test_server_error(self):
        """A 500 from Crossref raises ApiError with BAD_GATEWAY status."""
        http_client = MagicMock()
        http_client.request.return_value = _make_response(500, {})

        with pytest.raises(ApiError) as exc_info:
            fetch_publication_metadata(doi=DOI, http_client=http_client)

        assert exc_info.value.http_status_code == HTTPStatus.BAD_GATEWAY

    def test_connection_error(self):
        """A network error raises ApiError with BAD_GATEWAY status."""
        http_client = MagicMock()
        http_client.request.side_effect = httpx.ConnectError("connection refused")

        with pytest.raises(ApiError) as exc_info:
            fetch_publication_metadata(doi=DOI, http_client=http_client)

        assert exc_info.value.http_status_code == HTTPStatus.BAD_GATEWAY

    def test_jats_markup_is_stripped_from_the_abstract(self):
        """A structured Crossref abstract keeps the text of all its sections."""
        abstract = (
            "<jats:sec><jats:title>Background</jats:title>"
            "<jats:p>Detailed <jats:italic>biophysical</jats:italic> models.</jats:p></jats:sec>"
            "<jats:sec><jats:title>Results</jats:title>"
            "<jats:p>Faster by 10<jats:sup>2</jats:sup>.</jats:p></jats:sec>"
        )
        response = {"message": {**CROSSREF_RESPONSE_JSON["message"], "abstract": abstract}}
        http_client = MagicMock()
        http_client.request.return_value = _make_response(200, response)

        result = fetch_publication_metadata(doi=DOI, http_client=http_client)

        assert result["abstract"] == (
            "Background\n\nDetailed biophysical models.\n\nResults\n\nFaster by 10^2."
        )

    def test_missing_optional_fields(self):
        """Missing title, authors, year, and abstract return None."""
        minimal_response = {
            "status": "ok",
            "message": {"DOI": DOI},
        }
        http_client = MagicMock()
        http_client.request.return_value = _make_response(200, minimal_response)

        result = fetch_publication_metadata(doi=DOI, http_client=http_client)

        assert result["DOI"] == DOI
        assert result["title"] is None
        assert result["authors"] is None
        assert result["publication_year"] is None
        assert result["abstract"] is None


class TestExtractAuthors:
    def test_standard_authors(self):
        raw = [
            {"given": "Alice", "family": "Scott"},
            {"given": "Bob", "family": "Jones"},
        ]
        result = _extract_authors(raw)
        assert result == [
            {"given_name": "Alice", "family_name": "Scott"},
            {"given_name": "Bob", "family_name": "Jones"},
        ]

    def test_missing_given_name(self):
        """Authors with only family name are still included."""
        raw = [{"family": "Consortium"}]
        result = _extract_authors(raw)
        assert result == [{"given_name": "", "family_name": "Consortium"}]

    def test_empty_list(self):
        assert _extract_authors([]) == []

    def test_entries_without_names_are_skipped(self):
        """Entries with neither given nor family are skipped."""
        raw = [{"sequence": "first", "affiliation": []}]
        result = _extract_authors(raw)
        assert result == []


class TestExtractPublicationYear:
    def test_published_print_preferred(self):
        message = {
            "published-print": {"date-parts": [[2020, 10]]},
            "published-online": {"date-parts": [[2020, 10, 22]]},
        }
        assert _extract_publication_year(message) == 2020

    def test_falls_back_to_published_online(self):
        message = {"published-online": {"date-parts": [[2023, 8, 18]]}}
        assert _extract_publication_year(message) == 2023

    def test_falls_back_to_issued(self):
        message = {"issued": {"date-parts": [[2017]]}}
        assert _extract_publication_year(message) == 2017

    def test_returns_none_when_no_dates(self):
        assert _extract_publication_year({}) is None

    def test_returns_none_for_empty_date_parts(self):
        message = {"published-print": {"date-parts": [[]]}}
        assert _extract_publication_year(message) is None


class TestStripJatsMarkup:
    def test_top_level_title_is_dropped(self):
        text = "<jats:title>Abstract</jats:title>\n<jats:p>Detailed biophysical models.</jats:p>"

        assert strip_jats_markup(text) == "Detailed biophysical models."

    def test_top_level_title_with_inline_markup_is_dropped(self):
        text = (
            "<jats:title>The <jats:italic>in vivo</jats:italic> model</jats:title>"
            "<jats:p>Text.</jats:p>"
        )

        assert strip_jats_markup(text) == "Text."

    def test_unclosed_title_does_not_swallow_the_text_after_it(self):
        assert strip_jats_markup("<jats:title>Abstract<jats:p>Text.</jats:p>") == "Text."

    def test_structured_abstract_keeps_every_section_with_its_title(self):
        text = (
            "<jats:sec><jats:title>Background</jats:title><jats:p>First.</jats:p></jats:sec>"
            "<jats:sec><jats:title>Methods</jats:title><jats:p>Second.</jats:p></jats:sec>"
        )

        assert strip_jats_markup(text) == "Background\n\nFirst.\n\nMethods\n\nSecond."

    def test_only_the_top_level_title_is_dropped_from_a_structured_abstract(self):
        text = (
            "<jats:title>Abstract</jats:title>"
            "<jats:sec><jats:title>Background</jats:title><jats:p>First.</jats:p></jats:sec>"
            "<jats:sec><jats:title>Methods</jats:title><jats:p>Second.</jats:p></jats:sec>"
        )

        assert strip_jats_markup(text) == "Background\n\nFirst.\n\nMethods\n\nSecond."

    def test_titles_of_nested_sections_are_kept(self):
        text = (
            "<jats:sec><jats:title>Methods</jats:title>"
            "<jats:sec><jats:title>Cells</jats:title><jats:p>Text.</jats:p></jats:sec>"
            "<jats:p>After.</jats:p></jats:sec>"
        )

        assert strip_jats_markup(text) == "Methods\n\nCells\n\nText.\n\nAfter."

    def test_title_after_the_sections_closed_is_top_level_again(self):
        text = (
            "<jats:sec><jats:title>Methods</jats:title><jats:p>Text.</jats:p></jats:sec>"
            "<jats:title>Note</jats:title><jats:p>End.</jats:p>"
        )

        assert strip_jats_markup(text) == "Methods\n\nText.\n\nEnd."

    def test_inline_markup_joins_the_surrounding_words(self):
        text = (
            "<jats:p>CO<jats:sub>2</jats:sub> at 10<jats:sup>-3</jats:sup> M, in "
            "<jats:italic>vivo</jats:italic>; see "
            '<jats:ext-link xlink:href="https://example.org">the site</jats:ext-link>.</jats:p>'
        )

        assert strip_jats_markup(text) == "CO_2 at 10^{-3} M, in vivo; see the site."

    def test_superscripts_and_subscripts_become_markers(self):
        text = "<jats:p>10<jats:sup>3</jats:sup> and H<jats:sub>2</jats:sub>O.</jats:p>"

        assert strip_jats_markup(text) == "10^3 and H_2O."

    def test_several_characters_in_a_marker_are_wrapped_in_braces(self):
        text = (
            "<jats:p>x<jats:sup><jats:italic>n</jats:italic>+1</jats:sup>, "
            "memory<jats:sup>6,7</jats:sup>, ref<jats:sub>1\u20133</jats:sub>.</jats:p>"
        )

        assert strip_jats_markup(text) == "x^{n+1}, memory^{6,7}, ref_{1\u20133}."

    def test_citations_are_glued_to_the_word_before_them(self):
        """Publishers indent such elements on their own lines; that is not a space."""
        text = (
            "<jats:p>are worms\n  <jats:sup>1\u20133</jats:sup>\n  , sea squirts\n"
            "  <jats:sup>4</jats:sup>\n  and comb jellies</jats:p>"
        )

        assert strip_jats_markup(text) == "are worms^{1\u20133}, sea squirts^4 and comb jellies"

    def test_whitespace_after_a_marker_is_dropped_before_a_dash(self):
        text = (
            "<jats:p>(10\n  <jats:sup>3</jats:sup>\n  \u201310\n  <jats:sup>4</jats:sup>\n"
            "  synapses)</jats:p>"
        )

        assert strip_jats_markup(text) == "(10^3\u201310^4 synapses)"

    def test_whitespace_after_a_marker_stays_before_an_opening_bracket(self):
        text = "<jats:p>comb jellies\n  <jats:sup>5</jats:sup>\n  (10 synapses)</jats:p>"

        assert strip_jats_markup(text) == "comb jellies^5 (10 synapses)"

    def test_whitespace_after_a_marker_is_kept_across_an_inline_element(self):
        text = "<jats:p>x<jats:sup>2</jats:sup> <jats:italic>and</jats:italic> y</jats:p>"

        assert strip_jats_markup(text) == "x^2 and y"

    def test_nested_markers_are_one_marker(self):
        text = "<jats:p>a<jats:sup>b<jats:sup>c</jats:sup></jats:sup> d</jats:p>"

        assert strip_jats_markup(text) == "a^{bc} d"

    def test_empty_marker_is_dropped(self):
        assert strip_jats_markup("<jats:p>a <jats:sup> </jats:sup> b</jats:p>") == "a b"

    def test_unclosed_marker_ends_with_its_paragraph(self):
        text = "<jats:p>end<jats:sup>2</jats:p><jats:p>next</jats:p>"

        assert strip_jats_markup(text) == "end^2\n\nnext"

    def test_stray_closing_marker_is_ignored(self):
        assert strip_jats_markup("<jats:p>a</jats:sup> b</jats:p>") == "a b"

    def test_nested_inline_markup(self):
        text = (
            "<jats:p>A <jats:bold><jats:italic>very</jats:italic> nested</jats:bold> case.</jats:p>"
        )

        assert strip_jats_markup(text) == "A very nested case."

    def test_character_references_are_decoded(self):
        text = "<jats:p>p &lt; 0.05 &amp; n&#160;=&#160;12 &#x3b1;-cells</jats:p>"

        assert strip_jats_markup(text) == "p < 0.05 & n = 12 \u03b1-cells"

    def test_whitespace_between_elements_is_collapsed(self):
        text = "<jats:sec>\n  <jats:p>\n    Spread   over\n    lines.\n  </jats:p>\n</jats:sec>"

        assert strip_jats_markup(text) == "Spread over lines."

    def test_line_break_starts_a_new_paragraph(self):
        assert strip_jats_markup("<jats:p>one<jats:break/>two</jats:p>") == "one\n\ntwo"

    def test_plain_text_and_elements_without_a_prefix_are_handled(self):
        assert strip_jats_markup("No markup here.") == "No markup here."
        assert strip_jats_markup("<p>One.</p><p>Two <i>and</i> three.</p>") == (
            "One.\n\nTwo and three."
        )

    def test_plain_text_keeps_its_paragraphs(self):
        assert strip_jats_markup("Line one.\n\nLine two.") == "Line one.\n\nLine two."
        assert strip_jats_markup("A.\r\n  \r\nB.\n\n\n\nC.") == "A.\n\nB.\n\nC."

    def test_plain_text_collapses_single_line_breaks_and_decodes_references(self):
        assert strip_jats_markup("One.\nTwo &amp; three.  ") == "One. Two & three."

    def test_a_spaced_hyphen_after_a_marker_keeps_its_spaces(self):
        text = "<jats:p>worms<jats:sup>1</jats:sup> - sea<jats:sup>2</jats:sup> -3 units</jats:p>"

        assert strip_jats_markup(text) == "worms^1 - sea^2 -3 units"

    def test_a_hyphen_right_after_a_marker_stays_glued_to_it(self):
        assert strip_jats_markup("<jats:p>x<jats:sup>2</jats:sup>-3</jats:p>") == "x^2-3"

    @pytest.mark.parametrize(
        "text", [123, 1.5, True, ["<jats:p>x</jats:p>"], {"a": "b"}, b"<p>x</p>"]
    )
    def test_a_value_that_is_not_a_string_returns_none(self, text):
        assert strip_jats_markup(text) is None

    def test_an_abstract_at_the_size_limit_is_parsed(self):
        text = "<jats:p>" + "a" * (MAX_ABSTRACT_LENGTH - len("<jats:p></jats:p>")) + "</jats:p>"
        assert len(text) == MAX_ABSTRACT_LENGTH

        assert strip_jats_markup(text) == "a" * (MAX_ABSTRACT_LENGTH - len("<jats:p></jats:p>"))

    def test_an_abstract_over_the_size_limit_is_not_parsed(self, monkeypatch):
        """html.parser is quadratic on some malformed input, so the length is limited first."""

        def _fail(*_args, **_kwargs):
            msg = "the parser must not run"
            raise AssertionError(msg)

        monkeypatch.setattr(doi_metadata.JatsTextExtractor, "feed", _fail)
        text = "<jats:p>" + "a" * MAX_ABSTRACT_LENGTH + "</jats:p>"

        assert strip_jats_markup(text) is None

    def test_an_abstract_over_the_size_limit_is_logged(self, caplog):
        with caplog.at_level("WARNING"):
            strip_jats_markup("a" * (MAX_ABSTRACT_LENGTH + 1))

        assert f"{MAX_ABSTRACT_LENGTH + 1} characters" in caplog.text

    def test_unbalanced_markup_keeps_the_text(self):
        assert strip_jats_markup("<jats:p>Open <jats:italic>never closed") == "Open never closed"

    @pytest.mark.parametrize(
        "text", [None, "", "   ", "<jats:p> </jats:p>", "<jats:title>Abstract</jats:title>"]
    )
    def test_no_text_returns_none(self, text):
        assert strip_jats_markup(text) is None


MML = 'xmlns:mml="http://www.w3.org/1998/Math/MathML"'

# As Springer deposits a formula: TeX first, then indented MathML (3.150 with a degree sign)
SPRINGER_FORMULA = (
    "<jats:inline-formula><jats:alternatives>"
    "<jats:tex-math>$$3.150^\\circ $$</jats:tex-math>"
    f"<mml:math {MML}>\n"
    "  <mml:mrow>\n    <mml:mn>3.150</mml:mn>\n"
    "    <mml:msup>\n      <mml:mrow/>\n      <mml:mo>\u2218</mml:mo>\n    </mml:msup>\n"
    "  </mml:mrow>\n"
    "</mml:math></jats:alternatives></jats:inline-formula>"
)


def _math(body: str) -> str:
    return f"<jats:p><mml:math {MML}>{body}</mml:math></jats:p>"


class TestStripFormulas:
    def test_a_formula_with_tex_and_mathml_is_kept_once_as_tex(self):
        text = f"<jats:p>decreased by {SPRINGER_FORMULA} versus</jats:p>"

        assert strip_jats_markup(text) == "decreased by $$3.150^\\circ $$ versus"

    def test_a_formula_without_an_alternatives_element_is_kept_once(self):
        """IOP puts tex-math and math directly into inline-formula."""
        text = (
            "<jats:p>so <jats:inline-formula><jats:tex-math>$x^2$</jats:tex-math>"
            f"<mml:math {MML}><mml:msup><mml:mi>x</mml:mi><mml:mn>2</mml:mn></mml:msup></mml:math>"
            "<jats:inline-graphic xlink:href='x.gif'/></jats:inline-formula> holds</jats:p>"
        )

        assert strip_jats_markup(text) == "so $x^2$ holds"

    def test_the_tex_is_kept_when_the_mathml_comes_first(self):
        text = (
            f"<jats:p><jats:alternatives><mml:math {MML}><mml:mi>x</mml:mi></mml:math>"
            "<jats:tex-math>$y$</jats:tex-math></jats:alternatives></jats:p>"
        )

        assert strip_jats_markup(text) == "$y$"

    def test_the_mathml_is_kept_when_there_is_no_tex(self):
        """PLOS gives a graphic and MathML."""
        text = (
            "<jats:p>of <jats:inline-formula><jats:alternatives>"
            "<jats:graphic xlink:href='a.gif'/>"
            f"<mml:math {MML}><mml:msub><mml:mi>H</mml:mi><mml:mn>2</mml:mn></mml:msub>"
            "<mml:mi>O</mml:mi></mml:math></jats:alternatives></jats:inline-formula></jats:p>"
        )

        assert strip_jats_markup(text) == "of H_2O"

    def test_tex_without_mathml_is_kept(self):
        text = (
            "<jats:p>is <jats:inline-formula><jats:tex-math>$x$</jats:tex-math>"
            "</jats:inline-formula>.</jats:p>"
        )

        assert strip_jats_markup(text) == "is $x$."

    def test_empty_tex_falls_back_to_the_mathml(self):
        text = (
            "<jats:p><jats:alternatives><jats:tex-math> </jats:tex-math>"
            f"<mml:math {MML}><mml:mi>y</mml:mi></mml:math></jats:alternatives></jats:p>"
        )

        assert strip_jats_markup(text) == "y"

    def test_a_formula_that_is_only_a_graphic_leaves_no_text(self):
        text = (
            "<jats:p>a <jats:inline-formula><jats:inline-graphic xlink:href='x'/>"
            "</jats:inline-formula> b</jats:p>"
        )

        assert strip_jats_markup(text) == "a b"

    @pytest.mark.parametrize(
        ("body", "expected"),
        [
            ("<mml:msup><mml:mi>x</mml:mi><mml:mn>2</mml:mn></mml:msup>", "x^2"),
            ("<mml:msub><mml:mi>x</mml:mi><mml:mi>i</mml:mi></mml:msub>", "x_i"),
            (
                (
                    "<mml:msup><mml:mi>x</mml:mi><mml:mrow><mml:mi>n</mml:mi><mml:mo>+</mml:mo>"
                    "<mml:mn>1</mml:mn></mml:mrow></mml:msup>"
                ),
                "x^{n+1}",
            ),
            (
                "<mml:msubsup><mml:mi>x</mml:mi><mml:mi>i</mml:mi><mml:mn>2</mml:mn></mml:msubsup>",
                "x_i^2",
            ),
            ("<mml:mi>x</mml:mi><mml:mspace/><mml:mtext>for all</mml:mtext>", "x for all"),
            ("<mml:mn>3</mml:mn><mml:mtext> cm</mml:mtext>", "3 cm"),
            (
                "<mml:mi>a</mml:mi><mml:mtext> and </mml:mtext><mml:mi>b</mml:mi>",
                "a and b",
            ),
            ("<mml:mn>3</mml:mn><mml:mo>.</mml:mo><mml:mn>150</mml:mn>", "3.150"),
            ("<mml:mstyle><mml:mi>x</mml:mi></mml:mstyle>", "x"),
            ("<mml:msup><mml:mi>x</mml:mi></mml:msup>", "x"),
            ("<mml:msup/>", ""),
        ],
        ids=[
            "superscript",
            "subscript",
            "several_characters_in_braces",
            "subsuperscript",
            "space_between_tokens",
            "mtext_keeps_its_edge_space",
            "mtext_keeps_its_spaces_between_tokens",
            "tokens_of_a_decimal_number",
            "style_is_transparent",
            "script_without_its_exponent",
            "empty_script_element",
        ],
    )
    def test_bare_mathml(self, body, expected):
        assert strip_jats_markup(_math(body)) == (expected or None)

    @pytest.mark.parametrize(
        "body",
        [
            "<mml:mfrac><mml:mn>1</mml:mn><mml:mn>2</mml:mn></mml:mfrac>",
            "<mml:mfenced><mml:mn>1</mml:mn><mml:mn>2</mml:mn></mml:mfenced>",
            "<mml:mroot><mml:mi>x</mml:mi><mml:mn>3</mml:mn></mml:mroot>",
            "<mml:mover><mml:mi>V</mml:mi><mml:mo>\u02d9</mml:mo></mml:mover>",
            "<mml:munderover><mml:mo>\u2211</mml:mo><mml:mi>i</mml:mi><mml:mi>n</mml:mi></mml:munderover>",
            "<mml:mtable><mml:mtr><mml:mtd><mml:mn>1</mml:mn></mml:mtd></mml:mtr></mml:mtable>",
            "<mml:semantics><mml:mi>x</mml:mi></mml:semantics>",
            "<mml:mi>x</mml:mi><mml:mrow><mml:mfrac><mml:mn>1</mml:mn><mml:mn>2</mml:mn></mml:mfrac></mml:mrow>",
        ],
        ids=["fraction", "fences", "root", "accent", "limits", "table", "semantics", "nested"],
    )
    def test_mathml_with_an_unsupported_element_is_dropped(self, body):
        assert strip_jats_markup(_math(body)) is None

    def test_dropped_mathml_leaves_the_text_around_it(self):
        text = (
            f"<jats:p>a <mml:math {MML}><mml:mfrac><mml:mn>1</mml:mn><mml:mn>2</mml:mn>"
            "</mml:mfrac></mml:math> b</jats:p>"
        )
        assert strip_jats_markup(text) == "a b"

    def test_a_formula_keeps_its_tex_when_its_mathml_is_dropped(self):
        text = (
            "<jats:p><jats:alternatives><jats:tex-math>$\\frac{1}{2}$</jats:tex-math>"
            f"<mml:math {MML}><mml:mfrac><mml:mn>1</mml:mn><mml:mn>2</mml:mn></mml:mfrac>"
            "</mml:math></jats:alternatives></jats:p>"
        )
        assert strip_jats_markup(text) == "$\\frac{1}{2}$"

    def test_an_unclosed_tex_ends_where_the_mathml_starts(self):
        text = (
            "<jats:p><jats:inline-formula><jats:tex-math>$x$"
            f"<mml:math {MML}><mml:mi>y</mml:mi></mml:math></jats:inline-formula></jats:p>"
        )
        assert strip_jats_markup(text) == "$x$"

    def test_less_than_sign_in_plain_text_keeps_the_paragraphs(self):
        text = "p < 0.05 in A.\n\nSecond paragraph."
        assert strip_jats_markup(text) == "p < 0.05 in A.\n\nSecond paragraph."

    def test_mathml_tokens_are_joined_without_the_indentation_between_them(self):
        body = "\n  <mml:mi>p</mml:mi>\n  <mml:mo>&lt;</mml:mo>\n  <mml:mn>0.05</mml:mn>\n"

        assert strip_jats_markup(_math(body)) == "p<0.05"

    def test_mathml_sits_in_the_text_around_it(self):
        text = (
            f"<jats:p>where <mml:math {MML}><mml:msup><mml:mi>x</mml:mi><mml:mn>2</mml:mn>"
            "</mml:msup></mml:math> is large</jats:p>"
        )

        assert strip_jats_markup(text) == "where x^2 is large"

    def test_a_superscript_in_a_formula_keeps_its_marker(self):
        text = "<jats:p><jats:inline-formula>x<jats:sup>2</jats:sup></jats:inline-formula></jats:p>"

        assert strip_jats_markup(text) == "x^2"

    def test_a_formula_inside_a_superscript_is_part_of_it(self):
        text = (
            "<jats:p>10<jats:sup><jats:inline-formula><jats:tex-math>$-3$</jats:tex-math>"
            "</jats:inline-formula></jats:sup> M</jats:p>"
        )

        assert strip_jats_markup(text) == "10^{$-3$} M"

    def test_a_formula_in_a_dropped_title_is_dropped(self):
        text = (
            "<jats:title><jats:inline-formula><jats:tex-math>$x$</jats:tex-math>"
            "</jats:inline-formula></jats:title><jats:p>Text.</jats:p>"
        )

        assert strip_jats_markup(text) == "Text."

    def test_a_formula_in_a_section_title_is_kept(self):
        text = (
            "<jats:sec><jats:title>On <jats:inline-formula><jats:tex-math>$x$</jats:tex-math>"
            "</jats:inline-formula></jats:title><jats:p>Text.</jats:p></jats:sec>"
        )

        assert strip_jats_markup(text) == "On $x$\n\nText."

    def test_an_unclosed_formula_ends_with_its_paragraph(self):
        text = "<jats:p>a <jats:inline-formula><jats:tex-math>$x$</jats:p><jats:p>next</jats:p>"

        assert strip_jats_markup(text) == "a $x$\n\nnext"

    def test_unclosed_mathml_is_written_as_far_as_it_goes(self):
        text = (
            f"<jats:p>a <jats:inline-formula><mml:math {MML}><mml:msup><mml:mi>x</mml:mi>"
            "<mml:mn>2</mml:mn></jats:p><jats:p>b</jats:p>"
        )

        assert strip_jats_markup(text) == "a x^2\n\nb"

    def test_a_closing_math_element_closes_the_elements_left_open_in_it(self):
        text = _math("<mml:mrow><mml:mi>x</mml:mi><mml:mo>+</mml:mo><mml:mn>1")

        assert strip_jats_markup(text) == "x+1"

    def test_stray_closing_elements_in_and_after_a_formula_are_ignored(self):
        text = (
            "<jats:p>a</mml:mi></jats:inline-formula> <jats:inline-formula>"
            f"<mml:math {MML}><mml:mi>x</mml:mi></mml:mn></mml:math>"
            "</jats:inline-formula> b</jats:p>"
        )

        assert strip_jats_markup(text) == "a x b"

    def test_deeply_nested_mathml_does_not_hit_the_recursion_limit(self):
        depth = 1500
        text = (
            "<jats:p><math>"
            + "<mrow>" * depth
            + "<mi>x</mi>"
            + "</mrow>" * depth
            + "</math></jats:p>"
        )
        assert depth > sys.getrecursionlimit()
        assert len(text) <= MAX_ABSTRACT_LENGTH

        assert strip_jats_markup(text) == "x"

    def test_a_formula_reaches_the_stored_abstract(self):
        response = {
            "message": {
                **CROSSREF_RESPONSE_JSON["message"],
                "abstract": f"<jats:p>decreased by {SPRINGER_FORMULA} versus</jats:p>",
            }
        }
        http_client = MagicMock()
        http_client.request.return_value = _make_response(200, response)

        result = fetch_publication_metadata(doi=DOI, http_client=http_client)

        assert result["abstract"] == "decreased by $$3.150^\\circ $$ versus"
