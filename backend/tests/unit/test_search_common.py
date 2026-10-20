"""单测：检索适配器共用的幌子结果判定（query_terms / looks_like_decoy）。"""

from __future__ import annotations

import httpx
import pytest

from saler.providers.errors import ErrorKind, ProviderError
from saler.providers.search._common import (
    looks_like_decoy,
    map_http_error,
    query_terms,
    request_json,
)
from saler.providers.search.base import SearchItem


def item(title: str, url: str = "https://x.example/", snippet: str = "") -> SearchItem:
    return SearchItem(title=title, url=url, snippet=snippet)


class TestQueryTerms:
    def test_strips_quotes_negations_and_operators(self):
        terms = query_terms('"pole line hardware" distributor OR -alibaba contact')
        assert terms == {"pole", "line", "hardware", "distributor", "contact"}

    def test_drops_short_words_and_cjk_runs(self):
        assert query_terms("电气电缆 cable 中国 输电线") == {"cable"}

    def test_empty_when_no_judicable_terms(self):
        assert query_terms("q -x") == set()
        assert query_terms("电气设备") == set()
        assert query_terms("") == set()


class TestLooksLikeDecoy:
    def test_zero_overlap_across_all_items_is_decoy(self):
        items = [item("Pizza in London"), item("Coffee shops in Seattle")]
        assert looks_like_decoy("pole line hardware", items)

    def test_any_overlap_is_not_decoy(self):
        items = [item("Pizza in London"), item("Pole line suppliers")]
        assert not looks_like_decoy("pole line hardware", items)

    def test_url_and_snippet_count_as_overlap(self):
        assert not looks_like_decoy("pole line", [item("Supplier", url="https://pole-line.example/")])
        assert not looks_like_decoy("pole line", [item("Supplier", snippet="pole fittings")])

    def test_word_prefix_counts_but_substring_does_not(self):
        # "poles"≈"pole"（词面前缀）；"online" 含 "line" 子串但不计（实证漏网原因）
        assert not looks_like_decoy("pole line", [item("Pole suppliers", snippet="poles & fittings")])
        assert looks_like_decoy(
            "pole line hardware",
            [item("Get help online", url="https://support.example/online-help")],
        )

    def test_no_terms_or_no_items_never_decoy(self):
        assert not looks_like_decoy("q", [item("Whatever")])
        assert not looks_like_decoy("pole line hardware", [])


class TestStatusMap:
    """T305：可选的按状态码覆盖——DeepSeek 用它把 400/408/504 归到正确类别。"""

    def test_status_map_overrides_default(self):
        err = map_http_error(
            None,
            status=400,
            provider="deepseek",
            status_map={400: ErrorKind.INVALID_REQUEST},
        )
        assert err.kind is ErrorKind.INVALID_REQUEST

    def test_status_map_timeout_overrides_5xx_default(self):
        err = map_http_error(
            None,
            status=504,
            provider="deepseek",
            status_map={408: ErrorKind.TIMEOUT, 504: ErrorKind.TIMEOUT},
        )
        assert err.kind is ErrorKind.TIMEOUT

    def test_default_mapping_unchanged_without_map(self):
        assert map_http_error(None, status=400, provider="x").kind is ErrorKind.AUTH
        assert map_http_error(None, status=429, provider="x").kind is ErrorKind.RATE_LIMIT
        assert map_http_error(None, status=402, provider="x").kind is ErrorKind.QUOTA

    def test_request_json_forwards_status_map(self):
        class _Client:
            def request(self, *args, **kwargs):
                return httpx.Response(400, json={"error": {"message": "bad"}})

        with pytest.raises(ProviderError) as excinfo:
            request_json(
                _Client(),
                "POST",
                "https://api.deepseek.com/v1/tools/search",
                provider="deepseek",
                status_map={400: ErrorKind.INVALID_REQUEST},
            )
        assert excinfo.value.kind is ErrorKind.INVALID_REQUEST
