"""DeepSeek 搜索适配器（官方 API；按成功请求计费）。"""

from __future__ import annotations

from typing import Any

import httpx

from saler.providers.errors import ErrorKind, ProviderError
from saler.providers.llm.base import TestResult
from saler.providers.registry import ProviderManifest, registry
from saler.providers.search._common import build_client, request_json
from saler.providers.search.base import SearchItem

DEFAULT_BASE = "https://api.deepseek.com"
SEARCH_PATH = "/v1/tools/search"

#: DeepSeek 文档中的错误码：请求不合法/超时需与默认的 auth/server 区分（007 FR-014）。
STATUS_MAP: dict[int, ErrorKind] = {
    400: ErrorKind.INVALID_REQUEST,
    404: ErrorKind.INVALID_REQUEST,
    413: ErrorKind.INVALID_REQUEST,
    408: ErrorKind.TIMEOUT,
    504: ErrorKind.TIMEOUT,
}


class DeepSeekSearchProvider:
    type_key = "deepseek"

    def __init__(
        self,
        *,
        api_key: str,
        proxy: str | None = None,
        base_url: str = DEFAULT_BASE,
        client: httpx.Client | None = None,
        params: dict | None = None,  # 渠道级参数（装配统一注入；本适配器暂不读取）
    ) -> None:
        self._api_key = api_key
        self._proxy = proxy
        self._base_url = base_url.rstrip("/")
        self._client = client

    def _endpoint(self) -> str:
        if self._base_url.endswith(SEARCH_PATH):
            return self._base_url
        return f"{self._base_url}{SEARCH_PATH}"

    def _client_for(self, timeout_s: float) -> httpx.Client:
        return self._client or build_client(timeout_s=timeout_s, proxy=self._proxy)

    def search(
        self,
        *,
        query: str,
        count: int = 20,
        lang: str | None = None,
        country: str | None = None,
        timeout_s: float = 30,
    ) -> list[SearchItem]:
        client = self._client_for(timeout_s)
        effective_query = query
        if lang and "lang:" not in query:
            effective_query = f"{query} lang:{lang}"
        body: dict[str, Any] = {
            "query": effective_query,
            "count": max(1, min(count, 50)),
            "need_content": False,
        }
        data = request_json(
            client,
            "POST",
            self._endpoint(),
            provider="deepseek",
            status_map=STATUS_MAP,
            json=body,
            headers={
                "Authorization": f"Bearer {self._api_key}",
                "Content-Type": "application/json",
            },
        )
        return [
            SearchItem(
                title=item.get("title", ""),
                url=item.get("url", ""),
                snippet=item.get("snippet") or item.get("summary") or "",
            )
            for item in (data.get("results") or [])
            if item.get("url")
        ]

    def test_connection(self) -> TestResult:
        try:
            items = self.search(query="DeepSeek", count=1, timeout_s=15)
            if items:
                sample = items[0]
                detail = f"连接成功：{sample.title} — {sample.url}"
            else:
                detail = "连接成功（未返回结果）"
            return TestResult(ok=True, detail=detail)
        except ProviderError as exc:
            return TestResult(ok=False, detail=f"[{exc.kind.value}] {exc}", kind=exc.kind.value)


MANIFEST = ProviderManifest(
    kind="search",
    type_key="deepseek",
    display_name="DeepSeek 搜索（官方 API）",
    config_schema={
        "type": "object",
        "properties": {"api_key": {"type": "string", "title": "API 密钥", "format": "password"}},
        "required": ["api_key"],
    },
    secret_fields=("api_key",),
    factory=DeepSeekSearchProvider,
    preset={
        "endpoint": DEFAULT_BASE,
        "note": (
            "5 元/1,000 次成功请求（失败/无结果/超时不收费）；"
            "当前免费政策以官方公告为准；搜索限流约 100 次/秒"
        ),
        "apply_url": "https://platform.deepseek.com/api_keys",
        "access_mode": "official_api",
        "market": "全球（自研索引；中文与多语言检索）",
        "risk": "按成功请求计费，余额不足将报 402；免费期可能结束，请以官方计费公告为准；密钥与大模型服务通用，请勿泄露",
    },
)
registry.register(MANIFEST)
