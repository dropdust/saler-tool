"""008 T329 集成：续跑复用同一 Job/CrawlJob，只做未完成工作。"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from saler.api.errors import ApiError
from saler.api.routes.crawl import _continue_crawl
from saler.api.serializers import job_to_dict
from saler.db.models import Company, Contact, CrawlJob, Domain, Job, Seed
from saler.jobs.engine import TERMINAL_STATUSES, JobManager
from saler.providers.errors import ProviderError
from tests.fixtures.crawl_resume import (
    interrupt_crawl,
    make_crawl_job,
    make_harvest_domains,
    make_seeds,
)
from tests.fixtures.fakes.fetcher_fake import FakeFetcher
from tests.fixtures.fakes.search_fake import FakeSearchProvider

BETA_HOME = '<html lang="sw"><body><p>info@beta.com</p></body></html>'
FIXED_AT = datetime(2026, 10, 20, 1, 0, tzinfo=UTC)


def _request(manager: JobManager, session_factory) -> SimpleNamespace:
    return SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(
                job_manager=manager,
                session_factory=session_factory,
            )
        )
    )


async def _wait_terminal(session_factory, job_id: int, timeout: float = 5.0) -> str:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        with session_factory() as db:
            job = db.get(Job, job_id)
            if job is not None and job.status in TERMINAL_STATUSES:
                return job.status
        await asyncio.sleep(0.02)
    raise AssertionError("任务未在超时内结束")


def _patch_pipeline(monkeypatch, search, fetcher) -> None:
    monkeypatch.setattr(
        "saler.api.routes.crawl.resolve_search_chain",
        lambda db, config, session_factory=None: search,
    )
    monkeypatch.setattr("saler.api.routes.crawl.Fetcher", lambda **_kwargs: fetcher)


async def test_continue_resumes_same_job_and_skips_done_work(
    session_factory, db, monkeypatch
):
    seeds = make_seeds(db, 3, batch="resume-flow")
    done, pending, out = seeds
    done.status = "done"
    done.last_run_at = FIXED_AT
    out.status = "done"
    db.commit()

    job, detail = make_crawl_job(
        db,
        seed_ids=[done.id, pending.id],
        config={"concurrency": 2, "per_host_delay_s": 0, "max_pages_per_site": 1},
    )
    detail.stats = {"seeds_processed": 1, "domains_found": 2, "domains_done": 1}
    db.commit()

    done_domain = make_harvest_domains(db, done, 1, job_id=job.id)[0]
    done_domain.status = "done"
    done_domain.last_crawled_at = FIXED_AT
    db.commit()
    pending_domain = make_harvest_domains(db, pending, 1, job_id=job.id)[0]
    out_domain = make_harvest_domains(db, out, 1)[0]
    db.commit()

    with session_factory() as check:
        done_last_run = check.get(Seed, done.id).last_run_at
        done_last_crawl = check.get(Domain, done_domain.id).last_crawled_at

    interrupt_crawl(session_factory, job.id, detail.id)
    job_id, detail_id = job.id, detail.id
    db.expire_all()
    job = db.get(Job, job_id)
    detail = db.get(CrawlJob, detail_id)

    search = FakeSearchProvider(
        {
            done.query: [{"url": done_domain.homepage_url}],
            pending.query: [{"url": pending_domain.homepage_url}],
            out.query: [{"url": out_domain.homepage_url}],
        }
    )
    fetcher = FakeFetcher(
        {
            done_domain.homepage_url: BETA_HOME,
            pending_domain.homepage_url: BETA_HOME,
            out_domain.homepage_url: BETA_HOME,
        }
    )
    _patch_pipeline(monkeypatch, search, fetcher)
    manager = JobManager(session_factory)

    result = _continue_crawl(_request(manager, session_factory), db, job)
    assert result == {"job_id": job_id, "crawl_job_id": detail_id}
    assert await _wait_terminal(session_factory, job_id) == "completed"

    with session_factory() as check:
        resumed_job = check.get(Job, job_id)
        resumed_detail = check.get(CrawlJob, detail_id)
        assert resumed_job is not None and resumed_job.status == "completed"
        assert resumed_detail is not None and resumed_detail.status == "completed"
        assert check.query(Job).count() == 1
        assert check.query(CrawlJob).count() == 1
        assert resumed_detail.stats["seeds_processed"] == 2
        assert resumed_detail.stats["domains_done"] == 2
        assert check.get(Seed, done.id).last_run_at == done_last_run
        assert check.get(Domain, done_domain.id).last_crawled_at == done_last_crawl

    assert search.calls == [pending.query]
    assert pending_domain.homepage_url in fetcher.calls
    assert done_domain.homepage_url not in fetcher.calls
    assert out_domain.homepage_url not in fetcher.calls


def test_continue_rejects_cancelled_job(session_factory, db):
    job, _detail = make_crawl_job(db, seed_ids=[], status="cancelled")
    manager = JobManager(session_factory)
    with pytest.raises(ApiError) as exc:
        _continue_crawl(_request(manager, session_factory), db, job)
    assert exc.value.status == 409
    assert exc.value.code == "not_resumable"


TERMINAL_DOMAIN = ("done", "no_contact", "failed")


class _CrashAfterFetcher(FakeFetcher):
    """处理 `crash_after` 个域名后抛错，模拟进程在抓取中途退出。"""

    def __init__(self, pages: dict[str, str], crash_after: int) -> None:
        super().__init__(pages)
        self.crash_after = crash_after

    async def fetch(self, url: str, **kwargs):
        if len(self.calls) >= self.crash_after:
            raise RuntimeError("simulated process crash")
        return await super().fetch(url, **kwargs)


async def _wait_inactive(manager: JobManager, job_id: int) -> None:
    for _ in range(200):
        if not manager.is_active(job_id):
            return
        await asyncio.sleep(0.01)
    raise AssertionError("任务协程未在超时内退出")


async def test_multiple_interruptions_converge_without_duplicates(
    session_factory, db, monkeypatch
):
    seed = make_seeds(db, 1, batch="multi")[0]
    job, detail = make_crawl_job(
        db,
        seed_ids=[seed.id],
        config={
            "concurrency": 1,
            "per_host_delay_s": 0,
            "max_pages_per_site": 1,
            "max_attempts": 1,
            "respect_robots": False,
        },
    )
    urls = [f"https://multi-{index}.example/" for index in range(12)]
    pages = {url: BETA_HOME for url in urls}
    search = FakeSearchProvider(
        {seed.query: [{"url": url, "title": f"Multi {index}"} for index, url in enumerate(urls)]}
    )
    monkeypatch.setattr(
        "saler.api.routes.crawl.resolve_search_chain",
        lambda db, config, session_factory=None: search,
    )
    current: dict[str, object] = {}
    monkeypatch.setattr(
        "saler.api.routes.crawl.Fetcher", lambda **_kwargs: current["fetcher"]
    )
    manager = JobManager(session_factory)
    job_id, detail_id = job.id, detail.id
    interrupt_crawl(session_factory, job_id, detail_id)

    for _cycle in range(5):
        with session_factory() as check:
            terminal_before = {
                row[0]
                for row in check.query(Domain.homepage_url)
                .filter(Domain.status.in_(TERMINAL_DOMAIN))
                .all()
            }
        fetcher = _CrashAfterFetcher(pages, crash_after=2)
        current["fetcher"] = fetcher
        db.expire_all()
        job = db.get(Job, job_id)
        assert job is not None
        _continue_crawl(_request(manager, session_factory), db, job)
        assert await _wait_terminal(session_factory, job_id) == "failed"
        await _wait_inactive(manager, job_id)
        assert not (set(fetcher.calls) & terminal_before)
        interrupt_crawl(session_factory, job_id, detail_id)

    current["fetcher"] = FakeFetcher(pages)
    db.expire_all()
    job = db.get(Job, job_id)
    assert job is not None
    _continue_crawl(_request(manager, session_factory), db, job)
    assert await _wait_terminal(session_factory, job_id, timeout=30) == "completed"
    await _wait_inactive(manager, job_id)

    with session_factory() as check:
        assert check.query(Job).count() == 1
        assert check.query(CrawlJob).count() == 1
        detail = check.get(CrawlJob, detail_id)
        assert detail is not None and detail.status == "completed"
        assert check.query(Domain).filter(Domain.status == "pending").count() == 0
        assert check.query(Domain).count() == 12
        assert check.query(Company).count() == 12
        assert check.query(Contact).count() == 12
        assert detail.stats["domains_done"] == 12
        assert detail.stats["pages_fetched"] == 12
        assert detail.stats["contacts_created"] == 12


async def test_all_search_failures_keep_task_resumable(session_factory, db, monkeypatch):
    """T350：续跑时全部检索调用失败 → failed 且保留断点；渠道恢复后可继续完成。"""
    seed = make_seeds(db, 1, batch="search-outage")[0]
    job, detail = make_crawl_job(
        db,
        seed_ids=[seed.id],
        config={"concurrency": 1, "per_host_delay_s": 0, "max_pages_per_site": 1},
    )
    interrupt_crawl(session_factory, job.id, detail.id)
    job_id, detail_id, query = job.id, detail.id, seed.query

    failing = FakeSearchProvider({})
    failing.fail_next = ProviderError("timeout", "all channels down")
    _patch_pipeline(monkeypatch, failing, FakeFetcher({}))
    manager = JobManager(session_factory)
    db.expire_all()
    job = db.get(Job, job_id)
    assert job is not None
    _continue_crawl(_request(manager, session_factory), db, job)
    assert await _wait_terminal(session_factory, job_id) == "failed"
    await _wait_inactive(manager, job_id)

    with session_factory() as check:
        failed_job = check.get(Job, job_id)
        failed_detail = check.get(CrawlJob, detail_id)
        assert failed_job is not None and failed_detail is not None
        assert failed_detail.status == "failed"
        assert failed_detail.stats["search_failures"] == 1
        assert check.get(Seed, seed.id).status == "pending"
        assert job_to_dict(failed_job)["checkpoint_resumable"] is True

    working = FakeSearchProvider({query: []})
    _patch_pipeline(monkeypatch, working, FakeFetcher({}))
    db.expire_all()
    job = db.get(Job, job_id)
    assert job is not None
    _continue_crawl(_request(manager, session_factory), db, job)
    assert await _wait_terminal(session_factory, job_id) == "completed"
    await _wait_inactive(manager, job_id)

    assert working.calls == [query]
    with session_factory() as check:
        final_detail = check.get(CrawlJob, detail_id)
        assert final_detail is not None and final_detail.status == "completed"
        assert final_detail.stats["search_failures"] == 1
        assert final_detail.stats["seeds_processed"] == 1


async def test_continue_while_active_returns_already_running(session_factory, db):
    """T351：已有活跃执行者时重复继续返回 409 already_running，不产生第二个执行者。"""
    job, _detail = make_crawl_job(db, seed_ids=[], status="interrupted")
    manager = JobManager(session_factory)
    started = asyncio.Event()
    release = asyncio.Event()

    async def hold(_ctx):
        started.set()
        await release.wait()
        return {}

    manager.start(job.id, hold)
    try:
        await asyncio.wait_for(started.wait(), timeout=5)
        db.expire_all()
        fresh = db.get(Job, job.id)
        assert fresh is not None

        with pytest.raises(ApiError) as excinfo:
            _continue_crawl(_request(manager, session_factory), db, fresh)

        assert excinfo.value.status == 409
        assert excinfo.value.code == "already_running"
        with session_factory() as check:
            assert check.query(Job).count() == 1
            assert check.query(CrawlJob).count() == 1
    finally:
        release.set()
        await _wait_inactive(manager, job.id)
