"""T213 集成测试：混合链故障转移 + 运行时记账闭环（FR-005/006 / SC-004；R9）。

真实 `SearchFailover` + `RecordingSearchAdapter` + 临时 SQLite（conftest 夹具）+ respx 回放：
链 [渠道A(限流) → 渠道B(成功)] ——调用不中断返回结果；A 行记账失败（rate_limit）、B 行成功；
used_today 按**渠道调用尝试**计一次（契约 §3：形态回退不重复计数）。
"""

from __future__ import annotations

import httpx
import respx

from saler.core.leads.search_setup import resolve_search_chain
from saler.db.models import SearchProvider

DDG_URL = "https://html.duckduckgo.com/html/"
DDG_LITE = "https://lite.duckduckgo.com/lite/"
NORMAL_HTML = '<html><body><a class="result__a" href="https://ok.example/">Ok</a></body></html>'


def test_mixed_chain_failover_records_stats(db, session_factory):
    db.add(SearchProvider(type_key="ddg_html", name="A-限流", priority=10, params={"interval_s": 0}))
    db.add(SearchProvider(type_key="ddg_html", name="B-可用", priority=20, params={"interval_s": 0}))
    db.commit()

    with respx.mock:
        # A：html 429 → lite 429（同一次 search() 内的形态回退）；B：html 直接成功
        respx.get(DDG_URL).mock(
            side_effect=[httpx.Response(429), httpx.Response(200, text=NORMAL_HTML)]
        )
        respx.get(DDG_LITE).mock(return_value=httpx.Response(429))

        chain = resolve_search_chain(db, session_factory=session_factory)
        assert chain is not None
        items = chain.search(query="混合链测试")

    assert [i.url for i in items] == ["https://ok.example/"]  # 单渠道失败 0 中断，B 出结果

    db.expire_all()
    rows = {r.name: r for r in db.query(SearchProvider).all()}
    a, b = rows["A-限流"], rows["B-可用"]
    assert (a.used_today, a.health, a.last_error_kind) == (1, "failing", "rate_limit")
    assert a.last_error_at is not None
    assert (b.used_today, b.health, b.last_error_kind) == (1, "healthy", None)
    assert b.last_error_at is None


DEEPSEEK_URL = "https://api.deepseek.com/v1/tools/search"


def test_deepseek_failover_to_backup_records_stats(db, session_factory):
    """T309：DeepSeek 429 → DDG 备用成功；两行按尝试记账。"""
    db.add(
        SearchProvider(
            type_key="deepseek",
            name="DS-限流",
            priority=10,
            secret_encrypted="sk-placeholder",
        )
    )
    db.add(
        SearchProvider(
            type_key="ddg_html",
            name="DDG-备用",
            priority=20,
            params={"interval_s": 0},
        )
    )
    db.commit()

    with respx.mock:
        respx.post(DEEPSEEK_URL).mock(return_value=httpx.Response(429))
        respx.get(DDG_URL).mock(return_value=httpx.Response(200, text=NORMAL_HTML))

        chain = resolve_search_chain(db, session_factory=session_factory)
        assert chain is not None
        items = chain.search(query="DeepSeek 故障转移")

    assert [i.url for i in items] == ["https://ok.example/"]

    db.expire_all()
    rows = {r.name: r for r in db.query(SearchProvider).all()}
    ds, backup = rows["DS-限流"], rows["DDG-备用"]
    assert (ds.used_today, ds.health, ds.last_error_kind) == (1, "failing", "rate_limit")
    assert ds.last_error_at is not None
    assert (backup.used_today, backup.health, backup.last_error_kind) == (1, "healthy", None)


def test_deepseek_empty_results_does_not_failover(db, session_factory):
    """T309：合法空结果不触发故障转移，备用渠道不被调用。"""
    db.add(
        SearchProvider(
            type_key="deepseek",
            name="DS-空结果",
            priority=10,
            secret_encrypted="sk-placeholder",
        )
    )
    db.add(
        SearchProvider(
            type_key="ddg_html",
            name="DDG-不应调用",
            priority=20,
            params={"interval_s": 0},
        )
    )
    db.commit()

    with respx.mock:
        respx.post(DEEPSEEK_URL).mock(return_value=httpx.Response(200, json={"results": []}))
        backup_route = respx.get(DDG_URL).mock(
            return_value=httpx.Response(200, text=NORMAL_HTML)
        )

        chain = resolve_search_chain(db, session_factory=session_factory)
        assert chain is not None
        items = chain.search(query="无结果查询")

    assert items == []
    assert backup_route.called is False

    db.expire_all()
    rows = {r.name: r for r in db.query(SearchProvider).all()}
    assert rows["DS-空结果"].used_today == 1
    assert rows["DDG-不应调用"].used_today == 0
