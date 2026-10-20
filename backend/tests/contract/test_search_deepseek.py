"""T306 契约测试：DeepSeek 搜索适配器（respx 离线）。

覆盖请求形状、结果映射、空结果与连通测试；错误矩阵见 T311，结果质量见 T315。
"""

from __future__ import annotations

import json

import httpx
import pytest
import respx

from saler.providers.errors import ProviderError
from saler.providers.search.base import SearchItem
from saler.providers.search.deepseek import DeepSeekSearchProvider

URL = "https://api.deepseek.com/v1/tools/search"


def provider(**kwargs) -> DeepSeekSearchProvider:
    return DeepSeekSearchProvider(api_key="sk-placeholder", **kwargs)


class TestRequest:
    @respx.mock
    def test_posts_bearer_and_preserves_query(self):
        route = respx.post(URL).mock(return_value=httpx.Response(200, json={"results": []}))
        provider().search(query="site:example.com lang:zh after:2026", count=20)
        request = route.calls[0].request
        assert request.method == "POST"
        assert request.headers["authorization"] == "Bearer sk-placeholder"
        assert request.headers["content-type"] == "application/json"
        body = json.loads(request.content)
        assert body == {
            "query": "site:example.com lang:zh after:2026",
            "count": 20,
            "need_content": False,
        }

    @respx.mock
    def test_default_endpoint_can_be_overridden(self):
        custom = "https://gateway.example/v1/tools/search"
        route = respx.post(custom).mock(return_value=httpx.Response(200, json={"results": []}))
        provider(base_url=custom).search(query="x", count=1)
        assert route.called


class TestParsing:
    RESULTS = {
        "results": [
            {"title": "A", "url": "https://a.example/", "snippet": "短摘要 A"},
            {"title": "无链接", "url": "", "snippet": "应被丢弃"},
            {"title": "B", "url": "https://b.example/", "snippet": "短摘要 B"},
        ]
    }

    @respx.mock
    def test_maps_items_drops_missing_url_and_keeps_order(self):
        respx.post(URL).mock(return_value=httpx.Response(200, json=self.RESULTS))
        items = provider().search(query="x", count=10)
        assert items == [
            SearchItem(title="A", url="https://a.example/", snippet="短摘要 A"),
            SearchItem(title="B", url="https://b.example/", snippet="短摘要 B"),
        ]

    @respx.mock
    def test_empty_results_is_legal_empty(self):
        respx.post(URL).mock(return_value=httpx.Response(200, json={"results": []}))
        assert provider().search(query="无结果", count=10) == []


class TestConnection:
    @respx.mock
    def test_success_includes_result_sample(self):
        respx.post(URL).mock(
            return_value=httpx.Response(
                200,
                json={"results": [{"title": "DeepSeek", "url": "https://deepseek.com/"}]},
            )
        )
        result = provider().test_connection()
        assert result.ok is True
        assert "DeepSeek" in result.detail
        assert "https://deepseek.com/" in result.detail

    @respx.mock
    def test_empty_result_is_still_ok(self):
        respx.post(URL).mock(return_value=httpx.Response(200, json={"results": []}))
        result = provider().test_connection()
        assert result.ok is True
        assert "未返回结果" in result.detail

    @respx.mock
    def test_auth_failure_has_kind_prefix(self):
        respx.post(URL).mock(return_value=httpx.Response(401, json={}))
        result = provider().test_connection()
        assert result.ok is False
        assert result.kind == "auth"
        assert "[auth]" in result.detail


class TestErrorMapping:
    """T311：DeepSeek 状态码 → 统一错误类别（不得把额度/超时/请求不合法误报为密钥）。"""

    @pytest.mark.parametrize(
        ("status", "kind"),
        [
            (400, "invalid_request"),
            (404, "invalid_request"),
            (413, "invalid_request"),
            (408, "timeout"),
            (504, "timeout"),
            (401, "auth"),
            (403, "auth"),
            (402, "quota"),
            (429, "rate_limit"),
            (500, "server"),
        ],
    )
    @respx.mock
    def test_status_maps_to_expected_kind(self, status, kind):
        respx.post(URL).mock(return_value=httpx.Response(status, json={}))
        with pytest.raises(ProviderError) as excinfo:
            provider().search(query="x", count=1)
        assert excinfo.value.kind == kind

    @respx.mock
    def test_network_error_maps_to_network(self):
        respx.post(URL).mock(side_effect=httpx.ConnectError("boom"))
        with pytest.raises(ProviderError) as excinfo:
            provider().search(query="x", count=1)
        assert excinfo.value.kind == "network"

    @respx.mock
    def test_read_timeout_maps_to_timeout(self):
        respx.post(URL).mock(side_effect=httpx.ReadTimeout("slow"))
        with pytest.raises(ProviderError) as excinfo:
            provider().search(query="x", count=1)
        assert excinfo.value.kind == "timeout"


class TestResultQuality:
    """T315：条数上限、摘要兜底与语言参数（US3 FR-009/FR-006/FR-012）。"""

    @respx.mock
    def test_count_caps_at_50(self):
        route = respx.post(URL).mock(return_value=httpx.Response(200, json={"results": []}))
        provider().search(query="x", count=80)
        body = json.loads(route.calls[0].request.content)
        assert body["count"] == 50

    @respx.mock
    def test_snippet_falls_back_to_summary(self):
        respx.post(URL).mock(
            return_value=httpx.Response(
                200,
                json={
                    "results": [
                        {"title": "A", "url": "https://a.example/", "snippet": "", "summary": "长摘要"}
                    ]
                },
            )
        )
        items = provider().search(query="x", count=1)
        assert items[0].snippet == "长摘要"

    @respx.mock
    def test_lang_appends_when_missing(self):
        route = respx.post(URL).mock(return_value=httpx.Response(200, json={"results": []}))
        provider().search(query="紧固件 供应商", count=1, lang="zh")
        body = json.loads(route.calls[0].request.content)
        assert body["query"] == "紧固件 供应商 lang:zh"

    @respx.mock
    def test_lang_not_duplicated_when_query_already_has_it(self):
        route = respx.post(URL).mock(return_value=httpx.Response(200, json={"results": []}))
        provider().search(query="site:example.com lang:en", count=1, lang="zh")
        body = json.loads(route.calls[0].request.content)
        assert body["query"] == "site:example.com lang:en"
