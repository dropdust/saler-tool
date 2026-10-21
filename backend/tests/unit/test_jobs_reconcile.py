"""启动对账（005-T246）：进程退出遗留的非终态任务 → interrupted（幂等，只改状态）。

覆盖：非终态三态收口 + finished_at、终态一律不动（防"退出瞬间恰逢完成"误标）、
crawl_job 明细联动、幂等（已收口的不重写时间）、create_app 装配点
（dev / 桌面 / --server / 测试四入口同覆盖——对账只改状态，绝不自动重放对外调用）。
"""

from __future__ import annotations

from datetime import UTC, datetime

from saler.api.main import create_app
from saler.db.models import CrawlJob, Job, Seed
from saler.jobs.reconcile import reconcile_interrupted_jobs
from tests.fixtures.crawl_resume import make_crawl_job, make_harvest_domains, make_seeds

DONE_AT = datetime(2026, 10, 15, 1, 0, tzinfo=UTC)
ZERO_REPORT = {"jobs": 0, "crawl_jobs": 0, "seeds_reset": 0, "jobs_mirrored": 0}


def _job(status: str, *, ref_type: str | None = None, ref_id: int | None = None) -> Job:
    return Job(job_type="crawl", name="任务", status=status, ref_type=ref_type, ref_id=ref_id)


def test_non_terminal_jobs_become_interrupted_with_finished_at(session_factory):
    with session_factory() as db:
        db.add_all([_job("queued"), _job("running"), _job("paused")])
        db.commit()

    report = reconcile_interrupted_jobs(session_factory)
    assert report["jobs"] == 3
    assert report["seeds_reset"] == 0
    assert report["jobs_mirrored"] == 0
    with session_factory() as db:
        rows = db.query(Job).order_by(Job.id).all()
    assert [row.status for row in rows] == ["interrupted"] * 3
    assert all(row.finished_at is not None for row in rows)


def test_terminal_jobs_untouched(session_factory):
    statuses = ("completed", "failed", "cancelled", "interrupted")
    with session_factory() as db:
        for status in statuses:
            job = _job(status)
            job.finished_at = DONE_AT
            db.add(job)
        db.commit()

    assert reconcile_interrupted_jobs(session_factory) == ZERO_REPORT
    with session_factory() as db:
        rows = db.query(Job).order_by(Job.id).all()
    assert [row.status for row in rows] == list(statuses)
    assert all(row.finished_at == DONE_AT.replace(tzinfo=None) for row in rows)  # 时间不被改写


def test_crawl_job_detail_follows_only_when_non_terminal(session_factory):
    with session_factory() as db:
        record = CrawlJob(name="挖掘", status="running")
        settled = CrawlJob(name="已取消的挖掘", status="cancelled")
        db.add_all([record, settled])
        db.commit()
        db.add_all(
            [
                _job("running", ref_type="crawl_job", ref_id=record.id),
                _job("running", ref_type="crawl_job", ref_id=settled.id),
                _job("running"),  # 无 ref 的任务不误伤任何明细
            ]
        )
        db.commit()
        record_id, settled_id = record.id, settled.id
        settled_job_id = (
            db.query(Job).filter_by(ref_type="crawl_job", ref_id=settled_id).one().id
        )

    report = reconcile_interrupted_jobs(session_factory)
    assert report["jobs"] == 2  # 两个无终态明细的任务 → interrupted
    assert report["crawl_jobs"] == 1
    assert report["jobs_mirrored"] == 1  # 终态明细把台账镜像为 cancelled
    with session_factory() as db:
        followed = db.get(CrawlJob, record_id)
        untouched = db.get(CrawlJob, settled_id)
        mirrored = db.get(Job, settled_job_id)
    assert followed.status == "interrupted" and followed.finished_at is not None
    assert untouched.status == "cancelled" and untouched.finished_at is None
    assert mirrored.status == "cancelled" and mirrored.finished_at is not None


def test_idempotent_and_keeps_first_finished_at(session_factory):
    with session_factory() as db:
        db.add(_job("running"))
        db.commit()

    assert reconcile_interrupted_jobs(session_factory)["jobs"] == 1
    with session_factory() as db:
        stamp = db.query(Job).one().finished_at

    assert reconcile_interrupted_jobs(session_factory) == ZERO_REPORT
    with session_factory() as db:
        assert db.query(Job).one().finished_at == stamp


def test_running_seed_reset_to_pending(session_factory, db):
    seeds = make_seeds(db, 2, batch="reset")
    seeds[0].status = "running"
    db.commit()

    report = reconcile_interrupted_jobs(session_factory)

    assert report["seeds_reset"] == 1
    with session_factory() as check:
        assert check.get(Seed, seeds[0].id).status == "pending"
        assert check.get(Seed, seeds[1].id).status == "pending"


def test_terminal_crawl_detail_mirrors_job(session_factory, db):
    job, detail = make_crawl_job(db, seed_ids=[], status="completed")
    detail.stats = {"domains_done": 3}
    db.commit()
    with session_factory() as session:
        row = session.get(Job, job.id)
        row.status = "running"
        row.finished_at = None
        session.commit()

    report = reconcile_interrupted_jobs(session_factory)

    assert report["jobs_mirrored"] == 1
    assert report["crawl_jobs"] == 0
    with session_factory() as check:
        row = check.get(Job, job.id)
        assert row.status == "completed"
        assert row.result == {"domains_done": 3}
        assert row.progress["phase"] == "done"
        assert row.finished_at is not None
        assert check.get(CrawlJob, detail.id).status == "completed"


def test_failed_crawl_detail_mirrors_job_with_remaining_summary(session_factory, db):
    """T354：明细已 failed、台账尚未收口时，镜像为 failed 并保留真实断点摘要。"""
    seeds = make_seeds(db, 2, batch="mirror-failed")
    seeds[0].status = "running"  # 崩溃遗留的处理中种子，对账应复位
    seeds[1].status = "done"
    db.commit()
    job, detail = make_crawl_job(
        db, seed_ids=[seeds[0].id, seeds[1].id], status="failed"
    )
    domains = make_harvest_domains(db, seeds[1], 2, job_id=job.id)
    domains[0].status = "done"
    db.commit()
    with session_factory() as session:
        row = session.get(Job, job.id)
        row.status = "running"  # 明细已 failed、台账未收口的崩溃窗口
        row.finished_at = None
        session.commit()

    report = reconcile_interrupted_jobs(session_factory)

    assert report["jobs_mirrored"] == 1
    with session_factory() as check:
        row = check.get(Job, job.id)
        assert row.status == "failed"
        # 仍有 1 条待检索种子 + 1 个待抓域名：不能谎报 phase=done
        assert row.progress["phase"] == "search"
        assert row.progress["seeds_processed"] == 1
        assert row.progress["total_seeds"] == 2
        assert row.progress["fetched_domains"] == 1
        assert row.progress["total_domains"] == 2
        assert row.progress.get("interrupted") is not True
        assert check.get(CrawlJob, detail.id).status == "failed"


def test_interrupted_crawl_gets_progress_summary(session_factory, db):
    seeds = make_seeds(db, 2, batch="summary")
    seeds[0].status = "done"
    db.commit()
    job, detail = make_crawl_job(db, seed_ids=[seeds[0].id, seeds[1].id])
    domains = make_harvest_domains(db, seeds[0], 2, job_id=job.id)
    domains[0].status = "done"
    db.commit()

    reconcile_interrupted_jobs(session_factory)

    with session_factory() as check:
        row = check.get(Job, job.id)
        assert row.status == "interrupted"
        assert row.progress["phase"] == "search"
        assert row.progress["seeds_processed"] == 1
        assert row.progress["total_seeds"] == 2
        assert row.progress["fetched_domains"] == 1
        assert row.progress["total_domains"] == 2
        assert row.progress["interrupted"] is True
        assert check.get(CrawlJob, detail.id).status == "interrupted"


def test_create_app_runs_reconcile(engine, session_factory, data_dir):
    """装配点：应用创建即对账（四个入口都经 create_app）——重启后不再有"永远在跑"的任务。"""
    with session_factory() as db:
        db.add(_job("running"))
        db.commit()

    app = create_app(engine=engine, session_factory=session_factory, token="t", data_dir=data_dir)

    with session_factory() as db:
        job = db.query(Job).one()
        assert job.status == "interrupted"
        job_id = job.id
    # 008：启动只收口状态，绝不自动续跑（外部调用必须由用户主动触发）
    assert app.state.job_manager.is_active(job_id) is False
