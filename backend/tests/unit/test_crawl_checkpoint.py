"""T325 断点 store：范围快照、域名工作集、累计统计与单元状态记录。"""

from __future__ import annotations

from datetime import UTC, datetime
from time import perf_counter

from sqlalchemy import event, text
from sqlalchemy.orm import Session

from saler.core.leads import domain_service
from saler.core.leads.crawl_checkpoint import CrawlCheckpointStore, resolve_scope_seed_ids
from saler.db.models import CrawlJob, Domain, Seed
from tests.fixtures.crawl_resume import make_crawl_job, make_harvest_domains, make_seeds


def _store(session_factory, job, detail) -> CrawlCheckpointStore:
    return CrawlCheckpointStore(session_factory, crawl_job_id=detail.id, job_id=job.id)


def test_resolve_scope_explicit_and_all_pending(db):
    seeds = make_seeds(db, 3, batch="scope")
    seeds[1].status = "done"
    db.commit()

    explicit = resolve_scope_seed_ids(db, [seeds[2].id, seeds[0].id])
    assert explicit == ([seeds[0].id, seeds[2].id], "explicit")
    pending = resolve_scope_seed_ids(db, None)
    assert pending == ([seeds[0].id, seeds[2].id], "all_pending")
    assert resolve_scope_seed_ids(db, []) == pending


def test_scope_seed_ids_reads_snapshot(db, session_factory):
    seeds = make_seeds(db, 2, batch="snapshot")
    job, detail = make_crawl_job(db, seed_ids=[seeds[0].id])
    assert _store(session_factory, job, detail).scope_seed_ids() == [seeds[0].id]


def test_domain_work_set_uses_seed_hits_and_first_job(db, session_factory):
    seeds = make_seeds(db, 2, batch="work")
    job, detail = make_crawl_job(db, seed_ids=[seeds[0].id])
    in_scope = make_harvest_domains(db, seeds[0], 3, job_id=job.id)
    other_seed = make_harvest_domains(db, seeds[1], 2)
    orphan = Domain(domain="orphan-work.example.com", first_job_id=job.id, status="pending")
    db.add(orphan)
    db.commit()
    in_scope[2].is_excluded = True
    db.commit()

    store = _store(session_factory, job, detail)
    ids = set(store.domain_work_ids())
    assert {row.id for row in in_scope[:2]} <= ids
    assert orphan.id in ids
    assert not ({row.id for row in other_seed} & ids)
    assert in_scope[2].id not in ids


def test_pending_and_terminal_domain_counts(db, session_factory):
    seed = make_seeds(db, 1, batch="counts")[0]
    job, detail = make_crawl_job(db, seed_ids=[seed.id])
    domains = make_harvest_domains(db, seed, 4, job_id=job.id)
    domains[0].status = "done"
    domains[1].status = "no_contact"
    domains[2].status = "failed"
    db.commit()

    store = _store(session_factory, job, detail)
    assert store.domain_total() == 4
    assert store.terminal_domain_count() == 3
    assert store.pending_domain_ids() == [domains[3].id]


def test_summary_phase_and_counts(db, session_factory):
    seeds = make_seeds(db, 2, batch="summary")
    job, detail = make_crawl_job(db, seed_ids=[seeds[0].id, seeds[1].id])
    seeds[0].status = "done"
    db.commit()
    domains = make_harvest_domains(db, seeds[0], 2, job_id=job.id)
    domains[0].status = "done"
    db.commit()

    store = _store(session_factory, job, detail)
    summary = store.summary()
    assert summary == {
        "phase": "search",
        "seeds_processed": 1,
        "total_seeds": 2,
        "fetched_domains": 1,
        "total_domains": 2,
    }

    seeds[1].status = "done"
    db.commit()
    assert store.summary()["phase"] == "fetch"


def test_summary_done_for_empty_scope(db, session_factory):
    job, detail = make_crawl_job(db, seed_ids=[])
    assert _store(session_factory, job, detail).summary()["phase"] == "done"


def test_stats_bump_is_cumulative(db, session_factory):
    job, detail = make_crawl_job(db, seed_ids=[])
    detail.stats = {"domains_done": 2}
    db.commit()

    store = _store(session_factory, job, detail)
    with session_factory() as session:
        store.bump_stats(session, {"domains_done": 1, "contacts_created": 3})
        session.commit()

    assert store.load_stats() == {"domains_done": 3, "contacts_created": 3}


def test_record_seed_result_updates_seed_and_stats(db, session_factory):
    seed = make_seeds(db, 1, batch="record")[0]
    job, detail = make_crawl_job(db, seed_ids=[seed.id])
    store = _store(session_factory, job, detail)
    now = datetime.now(UTC)

    with session_factory() as session:
        row = session.get(Seed, seed.id)
        store.record_seed_result(
            session,
            row,
            status="done",
            stats_delta={"seeds_processed": 1},
            last_run_at=now,
        )
        session.commit()

    with session_factory() as session:
        row = session.get(Seed, seed.id)
        assert row is not None and row.status == "done" and row.last_run_at is not None
        assert session.get(CrawlJob, detail.id).stats["seeds_processed"] == 1


def test_record_domain_result_updates_domain_and_stats(db, session_factory):
    seed = make_seeds(db, 1, batch="domain-record")[0]
    job, detail = make_crawl_job(db, seed_ids=[seed.id])
    domain = make_harvest_domains(db, seed, 1, job_id=job.id)[0]
    store = _store(session_factory, job, detail)
    now = datetime.now(UTC)

    with session_factory() as session:
        row = session.get(Domain, domain.id)
        store.record_domain_result(
            session,
            row,
            status="done",
            stats_delta={"domains_done": 1, "contacts_created": 2},
            pages_fetched=2,
            last_crawled_at=now,
        )
        session.commit()

    with session_factory() as session:
        row = session.get(Domain, domain.id)
        assert row is not None and row.status == "done" and row.fetched_pages == 2
        assert session.get(CrawlJob, detail.id).stats["contacts_created"] == 2


def test_get_or_create_domain_no_commit_rolls_back(db):
    domain_service.get_or_create_domain(db, domain="no-commit.example.com", commit=False)
    assert db.query(Domain).filter_by(domain="no-commit.example.com").first() is not None
    db.rollback()
    assert db.query(Domain).filter_by(domain="no-commit.example.com").first() is None


def test_get_or_create_domain_default_still_commits(db, session_factory):
    domain_service.get_or_create_domain(db, domain="commit.example.com")
    with session_factory() as check:
        assert check.query(Domain).filter_by(domain="commit.example.com").first() is not None


def test_large_scope_chunking_stays_fast_and_indexed(db, session_factory):
    """T347：600+ 种子工作集按 500 分块，不触发 SQLite 变量上限且查询可控。"""
    seeds = make_seeds(db, 650, batch="large-scope")
    for seed in seeds[:620]:
        seed.status = "done"
    db.commit()
    job, detail = make_crawl_job(db, seed_ids=[seed.id for seed in seeds])
    domains = [
        domain
        for seed in seeds[:50]
        for domain in make_harvest_domains(db, seed, 3, job_id=job.id)
    ]
    for domain in domains[:30]:
        domain.status = "done"
    db.commit()
    store = _store(session_factory, job, detail)

    started = perf_counter()
    summary = store.summary()
    elapsed = perf_counter() - started
    pending = store.pending_domain_ids()

    assert summary == {
        "phase": "search",
        "seeds_processed": 620,
        "total_seeds": 650,
        "fetched_domains": 30,
        "total_domains": 150,
    }
    assert len(pending) == 120
    assert elapsed < 1.0, f"650 种子工作集摘要耗时 {elapsed:.3f}s"

    plan = db.execute(
        text("EXPLAIN QUERY PLAN SELECT domain_id FROM domain_seed_hit WHERE seed_id IN (1, 2, 3)")
    ).all()
    details = [row[-1] for row in plan]
    assert details and any("USING" in detail for detail in details), details


def test_fetch_unit_checkpoint_commits_once_per_unit(db, session_factory):
    """T347：每个抓取单元只提交一次，且单元开销远低于网络 I/O。"""
    seed = make_seeds(db, 1, batch="unit-commit")[0]
    job, detail = make_crawl_job(db, seed_ids=[seed.id])
    domains = make_harvest_domains(db, seed, 20, job_id=job.id)
    store = _store(session_factory, job, detail)
    commits: list[object] = []

    def on_commit(_session: Session) -> None:
        commits.append(object())

    event.listen(Session, "after_commit", on_commit)
    started = perf_counter()
    try:
        for index, domain in enumerate(domains, start=1):
            with session_factory() as session:
                row = session.get(Domain, domain.id)
                store.record_domain_result(
                    session,
                    row,
                    status="done",
                    stats_delta={"domains_done": 1},
                    last_crawled_at=datetime.now(UTC),
                )
                # 单元内不隐式提交：状态与统计在调用方事务里一起落盘
                assert len(commits) == index - 1
                session.commit()
            assert len(commits) == index
    finally:
        event.remove(Session, "after_commit", on_commit)

    elapsed = perf_counter() - started
    assert len(commits) == len(domains)  # 每单元恰好一次提交
    assert elapsed < 1.0, f"20 个抓取单元耗时 {elapsed:.3f}s"
    assert store.load_stats()["domains_done"] == len(domains)
    assert store.pending_domain_ids() == []
