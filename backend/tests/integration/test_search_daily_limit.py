"""T375/T376：检索渠道每日调用上限（011）。

- daily_limit 达限 → 跳过该渠道并回退后续渠道；
- 未达限或上一日用量 → 正常进入检索链。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import respx

from saler.core.leads.search_setup import resolve_search_chain
from saler.db.models import SearchProvider

DEEPSEEK_URL = "https://api.deepseek.com/v1/tools/search"
DDG_URL = "https://html.duckduckgo.com/html/"
DDG_LITE = "https://lite.duckduckgo.com/lite/"
NORMAL_HTML = '<html><body><a class="result__a" href="https://ok.example/">Ok</a></body></html>'
DS_JSON = {"results": [{"title": "DS", "url": "https://ds.example/", "snippet": "s"}]}


def _today() -> str:
    return datetime.now(UTC).date().isoformat()


def test_daily_limit_reached_skips_provider_and_falls_back(db, session_factory):
    db.add(
        SearchProvider(
            type_key="deepseek",
            name="DS-达限",
            priority=1,
            secret_encrypted="sk-test",
            params={"daily_limit": 1},
            used_today=1,
            used_today_date=_today(),
        )
    )
    db.add(
        SearchProvider(
            type_key="ddg_html", name="DDG-兜底", priority=2, params={"interval_s": 0}
        )
    )
    db.commit()

    with respx.mock:
        ds_route = respx.post(DEEPSEEK_URL).mock(return_value=httpx.Response(200, json=DS_JSON))
        respx.get(DDG_URL).mock(return_value=httpx.Response(200, text=NORMAL_HTML))
        respx.get(DDG_LITE).mock(return_value=httpx.Response(200, text=""))
        chain = resolve_search_chain(db, session_factory=session_factory)
        assert chain is not None
        items = chain.search(query="限额测试")

    assert [i.url for i in items] == ["https://ok.example/"]
    assert not ds_route.called
    db.expire_all()
    ds = db.query(SearchProvider).filter_by(name="DS-达限").one()
    assert ds.used_today == 1


def test_daily_limit_not_reached_allows_provider(db, session_factory):
    db.add(
        SearchProvider(
            type_key="deepseek",
            name="DS-未达限",
            priority=1,
            secret_encrypted="sk-test",
            params={"daily_limit": 5},
            used_today=2,
            used_today_date=_today(),
        )
    )
    db.commit()

    with respx.mock:
        respx.post(DEEPSEEK_URL).mock(return_value=httpx.Response(200, json=DS_JSON))
        chain = resolve_search_chain(db, session_factory=session_factory)
        assert chain is not None
        items = chain.search(query="限额测试")

    assert [i.url for i in items] == ["https://ds.example/"]
    db.expire_all()
    ds = db.query(SearchProvider).filter_by(name="DS-未达限").one()
    assert ds.used_today == 3


def test_daily_limit_resets_on_new_day(db, session_factory):
    yesterday = (datetime.now(UTC).date() - timedelta(days=1)).isoformat()
    db.add(
        SearchProvider(
            type_key="deepseek",
            name="DS-昨日",
            priority=1,
            secret_encrypted="sk-test",
            params={"daily_limit": 1},
            used_today=99,
            used_today_date=yesterday,
        )
    )
    db.commit()

    with respx.mock:
        respx.post(DEEPSEEK_URL).mock(return_value=httpx.Response(200, json=DS_JSON))
        chain = resolve_search_chain(db, session_factory=session_factory)
        assert chain is not None
        items = chain.search(query="跨日测试")

    assert [i.url for i in items] == ["https://ds.example/"]
