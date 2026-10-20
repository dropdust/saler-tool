"""008 断点续跑测试夹具：多数量种子、回灌域名、中断态构造。

供 `tests/unit/test_crawl_checkpoint.py`、`tests/unit/test_crawl_engine.py`、
`tests/integration/test_crawl_resume_flow.py` 复用；每个测试使用独立临时库，
因此这里的 ID/域名只需在单测范围内唯一。
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy.orm import Session, sessionmaker

from saler.core.seeds import service as seed_service
from saler.db.models import CrawlJob, Domain, DomainSeedHit, Job, Seed


def make_seeds(
    db: Session,
    count: int,
    *,
    batch: str = "resume",
    status: str = "pending",
    review_status: str = "approved",
) -> list[Seed]:
    """创建 `count` 条种子（query 唯一），可按需批量置状态。"""
    seeds: list[Seed] = []
    for index in range(count):
        seed = seed_service.create_seed(
            db,
            query=f"{batch}-seed-{uuid4().hex[:8]}-{index}",
            batch=batch,
            review_status=review_status,
        )
        if status != "pending":
            seed.status = status
            db.commit()
        seeds.append(seed)
    return seeds


def make_harvest_domains(
    db: Session,
    seed: Seed,
    count: int,
    *,
    job_id: int | None = None,
    status: str = "pending",
) -> list[Domain]:
    """为种子创建 `count` 个候选域名与命中行（模拟回灌/检索产物）。"""
    domains: list[Domain] = []
    for index in range(count):
        host = f"d{seed.id}-{index}-{uuid4().hex[:6]}.example.com"
        domain = Domain(
            domain=host,
            homepage_url=f"https://{host}/",
            title=f"Fixture {index}",
            source="harvest",
            status=status,
            first_job_id=job_id,
        )
        db.add(domain)
        db.flush()
        db.add(DomainSeedHit(domain_id=domain.id, seed_id=seed.id, job_id=job_id))
        domains.append(domain)
    db.commit()
    return domains


def make_crawl_job(
    db: Session,
    *,
    seed_ids: list[int],
    mode: str = "explicit",
    status: str = "running",
    config: dict | None = None,
) -> tuple[Job, CrawlJob]:
    """创建一条挖掘明细与关联任务台账（同一状态）。"""
    scope = {
        "mode": mode,
        "seed_ids": list(seed_ids),
        "requested_seed_ids": list(seed_ids) if mode == "explicit" else None,
    }
    detail = CrawlJob(
        name="客户线索挖掘",
        scope=scope,
        config=config or {},
        status=status,
    )
    db.add(detail)
    db.commit()
    job = Job(
        job_type="crawl",
        name="客户线索挖掘",
        status=status,
        ref_type="crawl_job",
        ref_id=detail.id,
        progress={},
    )
    db.add(job)
    db.commit()
    return job, detail


def interrupt_crawl(
    session_factory: sessionmaker[Session],
    job_id: int,
    crawl_job_id: int,
    *,
    phase: str = "search",
    running_seed_id: int | None = None,
) -> None:
    """把任务与明细收口为 interrupted；可选把一条种子置 running 模拟中断瞬间。"""
    now = datetime.now(UTC)
    with session_factory() as db:
        job = db.get(Job, job_id)
        detail = db.get(CrawlJob, crawl_job_id)
        if job is not None:
            job.status = "interrupted"
            job.finished_at = now
            job.progress = {**(job.progress or {}), "phase": phase, "interrupted": True}
        if detail is not None:
            detail.status = "interrupted"
            detail.finished_at = now
        if running_seed_id is not None:
            seed = db.get(Seed, running_seed_id)
            if seed is not None:
                seed.status = "running"
        db.commit()


def scope_ids(detail: CrawlJob) -> list[int]:
    """读取明细的范围快照种子 ID。"""
    return list((detail.scope or {}).get("seed_ids") or [])
