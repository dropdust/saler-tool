"""T357 抓取层回归：坏 Cookie 与客户端异常只跳过单页，不击穿整个挖掘任务。"""

from __future__ import annotations

import httpx
import respx

from saler.core.leads.fetcher import Fetcher

# 站点 #15 的真实形态：Set-Cookie 值是原始非 ASCII 文本（阿拉伯文公司名）。
BAD_COOKIE = b"CompName=\xd8\xa7\xd9\x84\xd9\x86\xd9\x82\xd8\xa7\xd8\xa8\xd8\xa9 GUPU; path=/"


async def test_non_ascii_cookie_is_dropped_and_next_request_succeeds():
    with respx.mock:
        route = respx.route(host="bad.example").mock(
            return_value=httpx.Response(
                200, headers=[(b"set-cookie", BAD_COOKIE)], text="<html>ok</html>"
            )
        )
        fetcher = Fetcher(per_host_delay_s=0, respect_robots=False)
        try:
            first = await fetcher.fetch("https://bad.example/")
            assert (first.status, first.error) == (200, None)
            assert list(fetcher._client.cookies.jar) == []  # 坏 Cookie 没进共享 jar

            # 修复前这里会在 httpx build_request 抛 UnicodeEncodeError
            second = await fetcher.fetch("https://bad.example/next")
            assert (second.status, second.error) == (200, None)
        finally:
            await fetcher.aclose()
    assert route.call_count == 2


async def test_ascii_cookie_is_kept():
    with respx.mock:
        respx.route(host="good.example").mock(
            return_value=httpx.Response(
                200, headers=[(b"set-cookie", b"sid=abc123; path=/")], text="<html>ok</html>"
            )
        )
        fetcher = Fetcher(per_host_delay_s=0, respect_robots=False)
        try:
            await fetcher.fetch("https://good.example/")
            assert [(c.name, c.value) for c in fetcher._client.cookies.jar] == [("sid", "abc123")]
            second = await fetcher.fetch("https://good.example/next")
            assert second.error is None
        finally:
            await fetcher.aclose()


async def test_unexpected_client_exception_is_isolated(monkeypatch):
    fetcher = Fetcher(per_host_delay_s=0, respect_robots=False)
    calls = 0

    async def boom(url, **_kwargs):
        nonlocal calls
        calls += 1
        raise UnicodeEncodeError("ascii", "x", 0, 1, "bad")

    monkeypatch.setattr(fetcher._client, "get", boom)
    try:
        result = await fetcher.fetch("https://weird.example/")
    finally:
        await fetcher.aclose()

    assert result.status == 0
    assert result.error is not None and result.error.startswith("UnicodeEncodeError")
    assert calls == 1  # 非 HTTPError 不重试，记录后立即跳过


async def test_robots_unexpected_exception_is_treated_as_allowed(monkeypatch):
    fetcher = Fetcher(per_host_delay_s=0)

    async def boom(*_args, **_kwargs):
        raise RuntimeError("robots boom")

    monkeypatch.setattr(fetcher._client, "get", boom)
    try:
        assert await fetcher._robots_allows("https://x.example/page") is True
    finally:
        await fetcher.aclose()
