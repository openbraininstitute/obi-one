"""Tests for app.services.doi_metadata — DOI metadata fetching."""

import json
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

    def test_text_without_markup_only_has_its_whitespace_collapsed(self):
        assert strip_jats_markup("One.\n\nTwo &amp; three.  ") == "One. Two & three."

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
