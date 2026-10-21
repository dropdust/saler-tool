"""T050 单元测试：挖掘引擎——检索→域名→抓取→抽取→落库；断点续跑与失败重试。"""

from __future__ import annotations

import pytest

from saler.core.leads.crawl_checkpoint import CrawlCheckpointStore
from saler.core.leads.crawl_engine import CrawlConfig, CrawlEngine
from saler.core.seeds import service as seed_service
from saler.db.models import Company, Contact, CrawlJob, Domain, Seed
from saler.providers.errors import ProviderError
from tests.fixtures.crawl_resume import make_crawl_job, make_harvest_domains, make_seeds
from tests.fixtures.fakes.fetcher_fake import FakeFetcher
from tests.fixtures.fakes.search_fake import FakeSearchProvider

ACME_HOME = (
    '<html lang="en"><head><title>Acme Kenya</title></head><body>'
    '<a href="/contact">Contact us</a> '
    '<a href="mailto:sales@acme.co.ke">mail</a>'
    "</body></html>"
)
ACME_CONTACT = (
    '<html lang="en"><body><p>Tel: <a href="tel:+254712345678">+254</a></p>'
    '<a href="https://wa.me/254712345678">WhatsApp</a></body></html>'
)
BETA_HOME = '<html lang="sw"><body><p>info@beta.com</p></body></html>'


class _Ctx:
    """挖掘引擎用的 JobContext 轻量替身。"""

    job_id = None

    def __init__(self) -> None:
        self.checkpoints = 0
        self.progress_events: list[dict] = []
        self.logs: list[str] = []

    async def checkpoint(self) -> None:
        self.checkpoints += 1

    def progress(self, **data) -> None:
        self.progress_events.append(data)

    def log(self, message: str, **_kwargs) -> None:
        self.logs.append(message)


def _search() -> FakeSearchProvider:
    return FakeSearchProvider(
        {
            "q1": [
                {"url": "https://acme.co.ke/", "title": "Acme"},
                {"url": "https://beta.com/", "title": "Beta"},
            ],
            "q2": [{"url": "https://acme.co.ke/contact", "title": "Acme contact"}],
        }
    )


def test_default_results_per_query_is_50():
    """T320：默认每条查询取 50 条，最大限度利用检索接口（服务商上限由适配器截断）。"""
    assert CrawlConfig().results_per_query == 50


def _pages() -> dict[str, str]:
    return {
        "https://acme.co.ke/": ACME_HOME,
        "https://acme.co.ke/contact": ACME_CONTACT,
        "https://beta.com/": BETA_HOME,
    }


def _make_engine(session_factory, fetcher, *, max_attempts: int = 2) -> CrawlEngine:
    config = CrawlConfig(
        concurrency=2, per_host_delay_s=0, max_pages_per_site=4, max_attempts=max_attempts
    )
    return CrawlEngine(session_factory, _search(), fetcher, config=config)


def _seed(db, query: str, batch: str = "t"):
    return seed_service.create_seed(db, query=query, batch=batch)


async def test_full_run_creates_domains_companies_contacts(session_factory, db):
    _seed(db, "q1")
    _seed(db, "q2")
    fetcher = FakeFetcher(_pages())

    report = await _make_engine(session_factory, fetcher).run(_Ctx())

    assert report["seeds_processed"] == 2
    assert report["domains_found"] == 2          # acme 去重，命中计 1 次 new + 1 次 dup
    assert report["domains_done"] == 2
    assert report["contacts_created"] >= 3       # sales@ + phone + whatsapp + info@beta

    with session_factory() as check:
        acme = check.query(Domain).filter_by(domain="acme.co.ke").one()
        assert acme.status == "done"
        assert acme.country == "ke" and acme.country_source == "cctld"
        assert acme.language == "en" and acme.language_source == "html_lang"
        assert acme.fetched_pages == 2            # 首页 + /contact

        beta = check.query(Domain).filter_by(domain="beta.com").one()
        assert beta.status == "done"
        assert beta.language == "sw"

        company = check.query(Company).filter_by(name="Acme Kenya").one()
        emails = {
            c.value_normalized: c
            for c in check.query(Contact).filter_by(company_id=company.id, type="email")
        }
        assert "sales@acme.co.ke" in emails
        assert emails["sales@acme.co.ke"].category == "sales"
        types = {c.type for c in check.query(Contact).filter_by(company_id=company.id)}
        assert {"phone", "whatsapp"} <= types

        seed = check.query(Seed).filter_by(query="q1").one()
        assert seed.status == "done"


async def test_resume_skips_done_and_retries_pending(session_factory, db):
    _seed(db, "q1")
    failing = FakeFetcher(_pages(), failures={"https://beta.com/": "timeout"})
    report1 = await _make_engine(session_factory, failing, max_attempts=2).run(_Ctx())
    assert report1["domains_done"] == 1

    with session_factory() as check:
        beta = check.query(Domain).filter_by(domain="beta.com").one()
        assert beta.status == "pending" and beta.attempts == 1  # 未达上限 → 保持待重试

    healthy = FakeFetcher(_pages())
    await _make_engine(session_factory, healthy).run(_Ctx())
    with session_factory() as check:
        assert check.query(Domain).filter_by(domain="beta.com").one().status == "done"
    # 已完成的 acme 未被重新抓取
    assert all("acme.co.ke" not in url for url in healthy.calls)


async def test_attempts_exhausted_marks_failed(session_factory, db):
    _seed(db, "q1")
    failing = FakeFetcher(_pages(), failures={"https://beta.com/": "timeout"})
    await _make_engine(session_factory, failing, max_attempts=1).run(_Ctx())
    with session_factory() as check:
        beta = check.query(Domain).filter_by(domain="beta.com").one()
        assert beta.status == "failed"
        assert "timeout" in (beta.last_error or "")


async def test_checkpoints_are_called(session_factory, db):
    _seed(db, "q1")
    ctx = _Ctx()
    await _make_engine(session_factory, FakeFetcher(_pages())).run(ctx)
    assert ctx.checkpoints >= 3  # 种子循环 + 域名循环都设协作点


# ---------- 008 T327：检索阶段范围化与累计统计 ----------


def _checkpoint(session_factory, job, detail) -> CrawlCheckpointStore:
    return CrawlCheckpointStore(session_factory, crawl_job_id=detail.id, job_id=job.id)


async def test_search_scope_skips_done_and_accumulates_stats(session_factory, db):
    seeds = make_seeds(db, 2, batch="search-scope")
    done, pending = seeds
    done.status = "done"
    db.commit()
    job, detail = make_crawl_job(db, seed_ids=[done.id, pending.id])
    detail.stats = {"seeds_processed": 1}
    db.commit()

    url = f"https://{pending.id}-pending.example/"
    search = FakeSearchProvider({pending.query: [{"url": url, "title": "Pending"}]})
    fetcher = FakeFetcher({url: BETA_HOME})
    engine = CrawlEngine(
        session_factory,
        search,
        fetcher,
        config=CrawlConfig(concurrency=2, per_host_delay_s=0, max_pages_per_site=1),
    )

    report = await engine.run(
        _Ctx(), job_id=job.id, checkpoint_store=_checkpoint(session_factory, job, detail)
    )

    assert search.calls == [pending.query]  # done 种子不再检索
    with session_factory() as check:
        assert check.get(Seed, pending.id).status == "done"
        stats = check.get(CrawlJob, detail.id).stats
        assert stats["seeds_processed"] == 2  # 1（既有）+ 1（本次）
        assert stats["domains_found"] == 1
    assert report["seeds_processed"] == 2


async def test_search_scope_includes_running_seed(session_factory, db):
    seeds = make_seeds(db, 2, batch="search-running")
    seeds[0].status = "running"
    db.commit()
    job, detail = make_crawl_job(db, seed_ids=[seed.id for seed in seeds])

    search = FakeSearchProvider({seed.query: [] for seed in seeds})
    engine = CrawlEngine(
        session_factory,
        search,
        FakeFetcher({}),
        config=CrawlConfig(concurrency=2, per_host_delay_s=0),
    )
    await engine.run(
        _Ctx(), job_id=job.id, checkpoint_store=_checkpoint(session_factory, job, detail)
    )

    assert search.calls == [seed.query for seed in seeds]
    with session_factory() as check:
        assert check.get(CrawlJob, detail.id).stats["seeds_processed"] == 2


async def test_search_scope_excludes_out_of_scope_seed(session_factory, db):
    seeds = make_seeds(db, 2, batch="search-out-of-scope")
    job, detail = make_crawl_job(db, seed_ids=[seeds[0].id])

    search = FakeSearchProvider({seed.query: [] for seed in seeds})
    engine = CrawlEngine(
        session_factory,
        search,
        FakeFetcher({}),
        config=CrawlConfig(concurrency=2, per_host_delay_s=0),
    )
    await engine.run(
        _Ctx(), job_id=job.id, checkpoint_store=_checkpoint(session_factory, job, detail)
    )

    assert search.calls == [seeds[0].query]


async def test_all_search_failures_raise_and_keep_seed_pending(session_factory, db):
    """T350：全部检索调用失败时不得返回"完成"，必须抛错让任务进入可继续的失败态。"""
    seed = make_seeds(db, 1, batch="search-failure")[0]
    job, detail = make_crawl_job(db, seed_ids=[seed.id])

    search = FakeSearchProvider({})
    search.fail_next = ProviderError("timeout", "boom")
    engine = CrawlEngine(
        session_factory,
        search,
        FakeFetcher({}),
        config=CrawlConfig(concurrency=2, per_host_delay_s=0),
    )

    with pytest.raises(RuntimeError, match="检索渠道失败"):
        await engine.run(
            _Ctx(), job_id=job.id, checkpoint_store=_checkpoint(session_factory, job, detail)
        )

    with session_factory() as check:
        row = check.get(Seed, seed.id)
        assert row.status == "pending" and "检索失败" in (row.note or "")
        assert check.get(CrawlJob, detail.id).stats["search_failures"] == 1


async def test_any_search_failure_keeps_checkpoint_instead_of_completing(
    session_factory, db
):
    """T350 补强：部分种子成功、部分失败时也不能收口为完成（仍留下 pending 种子）。"""
    seeds = make_seeds(db, 2, batch="search-partial")
    job, detail = make_crawl_job(db, seed_ids=[seed.id for seed in seeds])
    search = FakeSearchProvider({})
    search.fail_next = ProviderError("timeout", "one query down")
    engine = CrawlEngine(
        session_factory,
        search,
        FakeFetcher({}),
        config=CrawlConfig(concurrency=1, per_host_delay_s=0),
    )

    with pytest.raises(RuntimeError, match="检索渠道失败"):
        await engine.run(
            _Ctx(), job_id=job.id, checkpoint_store=_checkpoint(session_factory, job, detail)
        )

    with session_factory() as check:
        failed, succeeded = seeds
        assert check.get(Seed, failed.id).status == "pending"
        assert check.get(Seed, succeeded.id).status == "done"
        stats = check.get(CrawlJob, detail.id).stats
        assert stats["search_failures"] == 1
        assert stats["seeds_processed"] == 1


async def test_explicit_seed_ids_skip_done_seed(session_factory, db):
    seeds = make_seeds(db, 2, batch="explicit-skip")
    seeds[0].status = "done"
    db.commit()
    search = FakeSearchProvider({seed.query: [] for seed in seeds})
    engine = CrawlEngine(
        session_factory,
        search,
        FakeFetcher({}),
        config=CrawlConfig(concurrency=2, per_host_delay_s=0),
    )

    await engine.run(_Ctx(), seed_ids=[seed.id for seed in seeds])

    assert search.calls == [seeds[1].query]


# ---------- 008 T328：抓取阶段工作集与原子统计 ----------


async def test_fetch_scope_uses_work_set_and_skips_terminal(session_factory, db):
    in_seed, out_seed = make_seeds(db, 2, batch="fetch-scope")
    in_seed.status = "done"
    out_seed.status = "done"
    db.commit()
    job, detail = make_crawl_job(db, seed_ids=[in_seed.id])

    terminal = make_harvest_domains(db, in_seed, 1, job_id=job.id)[0]
    terminal.status = "done"
    pending = make_harvest_domains(db, in_seed, 1, job_id=job.id)[0]
    out_of_scope = make_harvest_domains(db, out_seed, 1)[0]
    db.commit()

    fetcher = FakeFetcher(
        {
            terminal.homepage_url: BETA_HOME,
            pending.homepage_url: BETA_HOME,
            out_of_scope.homepage_url: BETA_HOME,
        }
    )
    engine = CrawlEngine(
        session_factory,
        FakeSearchProvider({}),
        fetcher,
        config=CrawlConfig(concurrency=2, per_host_delay_s=0, max_pages_per_site=1),
    )

    await engine.run(
        _Ctx(), job_id=job.id, checkpoint_store=_checkpoint(session_factory, job, detail)
    )

    assert pending.homepage_url in fetcher.calls
    assert terminal.homepage_url not in fetcher.calls  # 终态不重抓
    assert out_of_scope.homepage_url not in fetcher.calls  # 范围外不处理


async def test_fetch_stats_accumulate_with_concurrency(session_factory, db):
    seed = make_seeds(db, 1, batch="fetch-stats")[0]
    seed.status = "done"
    db.commit()
    job, detail = make_crawl_job(db, seed_ids=[seed.id])
    domains = make_harvest_domains(db, seed, 8, job_id=job.id)
    pages = {domain.homepage_url: BETA_HOME for domain in domains}
    engine = CrawlEngine(
        session_factory,
        FakeSearchProvider({}),
        FakeFetcher(pages),
        config=CrawlConfig(concurrency=4, per_host_delay_s=0, max_pages_per_site=1),
    )

    report = await engine.run(
        _Ctx(), job_id=job.id, checkpoint_store=_checkpoint(session_factory, job, detail)
    )

    with session_factory() as check:
        stats = check.get(CrawlJob, detail.id).stats
        assert stats["domains_done"] == 8
        assert stats["contacts_created"] == 8
        assert stats["pages_fetched"] == 8
    assert report["domains_done"] == 8


async def test_fetch_failure_records_stats_atomically(session_factory, db):
    seed = make_seeds(db, 1, batch="fetch-failure")[0]
    seed.status = "done"
    db.commit()
    job, detail = make_crawl_job(db, seed_ids=[seed.id])
    domain = make_harvest_domains(db, seed, 1, job_id=job.id)[0]
    engine = CrawlEngine(
        session_factory,
        FakeSearchProvider({}),
        FakeFetcher({}, failures={domain.homepage_url: "timeout"}),
        config=CrawlConfig(concurrency=2, per_host_delay_s=0, max_attempts=1),
    )

    await engine.run(
        _Ctx(), job_id=job.id, checkpoint_store=_checkpoint(session_factory, job, detail)
    )

    with session_factory() as check:
        row = check.get(Domain, domain.id)
        assert row.status == "failed" and row.attempts == 1
        assert check.get(CrawlJob, detail.id).stats["domains_failed"] == 1


async def test_fetch_progress_continues_from_terminal_count(session_factory, db):
    seed = make_seeds(db, 1, batch="fetch-progress")[0]
    seed.status = "done"
    db.commit()
    job, detail = make_crawl_job(db, seed_ids=[seed.id])
    domains = make_harvest_domains(db, seed, 3, job_id=job.id)
    domains[0].status = "done"
    db.commit()
    pages = {domain.homepage_url: BETA_HOME for domain in domains[1:]}
    engine = CrawlEngine(
        session_factory,
        FakeSearchProvider({}),
        FakeFetcher(pages),
        config=CrawlConfig(concurrency=2, per_host_delay_s=0, max_pages_per_site=1),
    )
    ctx = _Ctx()

    await engine.run(
        ctx, job_id=job.id, checkpoint_store=_checkpoint(session_factory, job, detail)
    )

    fetch_events = [event for event in ctx.progress_events if event.get("phase") == "fetch"]
    assert fetch_events
    assert fetch_events[-1]["total_domains"] == 3
    assert fetch_events[-1]["fetched_domains"] == 3


async def test_fetch_reports_excluded_domains_and_skips_them(session_factory, db):
    """T353：范围内被人工排除的域名不抓取、不计入分母，并在任务日志中说明。"""
    seed = make_seeds(db, 1, batch="fetch-excluded")[0]
    seed.status = "done"
    db.commit()
    job, detail = make_crawl_job(db, seed_ids=[seed.id])
    in_scope = make_harvest_domains(db, seed, 3, job_id=job.id)
    in_scope[1].is_excluded = True
    db.commit()
    # 范围外任务的排除域名不应计入本任务的说明
    other_seed = make_seeds(db, 1, batch="fetch-excluded-out")[0]
    other = make_harvest_domains(db, other_seed, 1)[0]
    other.is_excluded = True
    db.commit()

    pages = {row.homepage_url: BETA_HOME for row in in_scope if not row.is_excluded}
    fetcher = FakeFetcher(pages)
    engine = CrawlEngine(
        session_factory,
        FakeSearchProvider({}),
        fetcher,
        config=CrawlConfig(concurrency=1, per_host_delay_s=0, max_pages_per_site=1),
    )
    ctx = _Ctx()

    await engine.run(
        ctx, job_id=job.id, checkpoint_store=_checkpoint(session_factory, job, detail)
    )

    assert in_scope[1].homepage_url not in fetcher.calls
    assert other.homepage_url not in fetcher.calls
    assert any(
        "1 个域名" in message and "已被排除" in message for message in ctx.logs
    ), ctx.logs
    assert _checkpoint(session_factory, job, detail).summary()["total_domains"] == 2


async def test_search_scope_skips_invalid_and_deleted_seeds(session_factory, db):
    seeds = make_seeds(db, 3, batch="scope-invalid")
    active, invalid, deleted = seeds
    invalid.status = "invalid"
    db.delete(deleted)
    db.commit()
    job, detail = make_crawl_job(db, seed_ids=[seed.id for seed in seeds])

    search = FakeSearchProvider({active.query: []})
    engine = CrawlEngine(
        session_factory,
        search,
        FakeFetcher({}),
        config=CrawlConfig(concurrency=2, per_host_delay_s=0),
    )
    ctx = _Ctx()
    await engine.run(
        ctx, job_id=job.id, checkpoint_store=_checkpoint(session_factory, job, detail)
    )

    assert search.calls == [active.query]
    with session_factory() as check:
        assert check.get(CrawlJob, detail.id).stats["seeds_processed"] == 1
    # 分母也只含仍存在且有效的种子（invalid/已删除不计入）
    assert _checkpoint(session_factory, job, detail).summary()["total_seeds"] == 1
    # FR-023：跳过不是静默的——任务日志说明跳过了多少条
    assert any(
        "2 条种子" in message and "已安全跳过" in message for message in ctx.logs
    ), ctx.logs


async def test_resume_publishes_current_scope_summary_without_search_loop(
    session_factory, db
):
    """T345：范围内种子已完成/删除后，续跑起点必须发布当前分母，不沿用旧值。"""
    seeds = make_seeds(db, 2, batch="scope-progress")
    done, deleted = seeds
    done.status = "done"
    db.delete(deleted)
    db.commit()
    job, detail = make_crawl_job(db, seed_ids=[seed.id for seed in seeds])
    engine = CrawlEngine(
        session_factory,
        FakeSearchProvider({}),
        FakeFetcher({}),
        config=CrawlConfig(concurrency=1, per_host_delay_s=0),
    )
    ctx = _Ctx()

    await engine.run(
        ctx, job_id=job.id, checkpoint_store=_checkpoint(session_factory, job, detail)
    )

    summaries = [event for event in ctx.progress_events if "total_seeds" in event]
    assert summaries, "续跑起点未发布范围摘要"
    assert summaries[0]["total_seeds"] == 1
    assert summaries[0]["seeds_processed"] == 1
    assert all(event.get("total_seeds", 1) == 1 for event in ctx.progress_events)


# ---------- T357：单页解析异常只跳过该页，不中断任务 ----------


async def test_contact_extract_failure_skips_page_and_keeps_domain(
    session_factory, db, monkeypatch
):
    _seed(db, "q1")
    ctx = _Ctx()
    from saler.core.leads import crawl_engine as engine_module

    real_extract = engine_module.extract_contacts

    def flaky_extract(html, *, page_url):
        if page_url.endswith("/contact"):
            raise ValueError("bad contact page")
        return real_extract(html, page_url=page_url)

    monkeypatch.setattr(engine_module, "extract_contacts", flaky_extract)

    report = await _make_engine(session_factory, FakeFetcher(_pages())).run(ctx)

    assert report["domains_done"] == 2
    assert any("页面解析失败" in msg and "/contact" in msg for msg in ctx.logs)
    with session_factory() as check:
        acme = check.query(Domain).filter_by(domain="acme.co.ke").one()
        assert acme.status == "done"
        types = {c.type for c in check.query(Contact).filter_by(domain_id=acme.id)}
        assert "email" in types        # 首页仍被抽取
        assert "phone" not in types    # 联系页被跳过


async def test_link_discovery_failure_keeps_homepage_extraction(
    session_factory, db, monkeypatch
):
    _seed(db, "q1")
    ctx = _Ctx()
    from saler.core.leads import crawl_engine as engine_module

    def boom(*_args, **_kwargs):
        raise ValueError("link parse boom")

    monkeypatch.setattr(engine_module, "contact_page_links", boom)

    fetcher = FakeFetcher(_pages())
    report = await _make_engine(session_factory, fetcher).run(ctx)

    assert report["domains_done"] == 2
    assert any("页面解析失败" in msg and "acme.co.ke" in msg for msg in ctx.logs)
    assert "https://acme.co.ke/contact" not in fetcher.calls


