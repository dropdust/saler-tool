"""挖掘任务与候选域名 API（FR-019~026）。

`crawl_job`（领域明细）与 `job`（任务台账）**全周期一致**（FR-019）：运行工厂在入口把明细
置 `running`（写 `started_at`），成功/失败/取消分别收口为 `completed`/`failed`/`cancelled`
（写 `finished_at`）；进程退出遗留的非终态由启动对账收口为 `interrupted`（jobs/reconcile.py）。
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session, sessionmaker

from saler.api.deps import get_session, paginate, pagination
from saler.api.errors import ApiError, not_found
from saler.api.serializers import crawl_job_to_dict
from saler.core.leads.crawl_checkpoint import (
    SEARCH_SEED_STATUSES,
    CrawlCheckpointStore,
    iter_chunks,
    resolve_scope_seed_ids,
)
from saler.core.leads.crawl_engine import CrawlConfig, CrawlEngine
from saler.core.leads.fetcher import Fetcher
from saler.core.leads.search_setup import resolve_search_chain
from saler.db.models import CrawlJob, Job, Seed
from saler.jobs.catalog import register_resumer, register_starter
from saler.jobs.engine import JobCancelled

router = APIRouter(tags=["crawl"])


def mark_crawl_detail(
    session_factory: sessionmaker[Session],
    crawl_job_id: int,
    status: str,
    *,
    stats: dict | None = None,
    keep_started: bool = False,
) -> None:
    """把挖掘领域明细推进到 `status`：running 写 started_at，终态写 finished_at（与状态同刻）。

    台账与明细同源推进是 FR-019 的硬要求——明细落后会让"挖掘任务页"显示与实际不符的状态。
    续跑时 `keep_started=True`：保留首次启动时间，只恢复运行态。
    """
    with session_factory() as session:
        row = session.get(CrawlJob, crawl_job_id)
        if row is None:
            return
        row.status = status
        now = datetime.now(UTC)
        if status == "running":
            if not keep_started or row.started_at is None:
                row.started_at = now
        else:
            row.finished_at = now
        if stats is not None:
            row.stats = stats
        session.commit()


class CrawlJobRequest(BaseModel):
    seed_ids: list[int] | None = None
    config: dict = Field(default_factory=dict)


def _has_pending_seeds(db: Session, scope_ids: list[int]) -> bool:
    """范围内是否仍有待检索/中断中的种子（决定是否必须要求检索渠道）。"""
    for chunk in iter_chunks(scope_ids):
        exists = (
            db.query(Seed.id)
            .filter(
                Seed.id.in_(chunk),
                Seed.review_status == "approved",
                Seed.status.in_(SEARCH_SEED_STATUSES),
            )
            .first()
        )
        if exists is not None:
            return True
    return False


def _make_crawl_runner(
    session_factory: sessionmaker[Session],
    *,
    job_id: int,
    crawl_job_id: int,
    config: CrawlConfig,
    search_chain,
    keep_started: bool,
):
    """启动、重跑（新明细）与续跑（原明细）共用的执行装配。"""

    async def run_job(ctx):
        mark_crawl_detail(
            session_factory, crawl_job_id, "running", keep_started=keep_started
        )
        fetcher = Fetcher(
            proxy=config.proxy,
            timeout_s=config.timeout_s,
            per_host_delay_s=config.per_host_delay_s,
            respect_robots=config.respect_robots,
        )
        store = CrawlCheckpointStore(
            session_factory, crawl_job_id=crawl_job_id, job_id=job_id
        )
        try:
            engine = CrawlEngine(session_factory, search_chain, fetcher, config=config)
            result = await engine.run(ctx, job_id=job_id, checkpoint_store=store)
        except (asyncio.CancelledError, JobCancelled):
            mark_crawl_detail(session_factory, crawl_job_id, "cancelled")  # 用户取消
            raise
        except Exception:
            mark_crawl_detail(session_factory, crawl_job_id, "failed")  # 运行出错
            raise
        else:
            mark_crawl_detail(
                session_factory, crawl_job_id, "completed", stats=result
            )
        finally:
            await fetcher.aclose()
        return result

    return run_job


def start_crawl_job(
    request: Request, db: Session, *, seed_ids: list[int] | None, config_raw: dict
) -> dict:
    """装配并启动一次挖掘（台账 + 明细）——原发端点与重跑 starter 共用同一路径。"""
    config = CrawlConfig.from_dict(config_raw)
    scope_ids, mode = resolve_scope_seed_ids(db, seed_ids)
    chain = None
    if _has_pending_seeds(db, scope_ids):
        chain = resolve_search_chain(
            db, config, session_factory=request.app.state.session_factory
        )
        if chain is None:
            raise ApiError(
                409,
                "search_not_configured",
                "尚未配置检索渠道：请在「设置 → 检索渠道」中添加并启用（官方 API 或免密钥网页渠道均可）",
            )
    manager = request.app.state.job_manager
    record = CrawlJob(
        name="客户线索挖掘",
        # 生效范围快照（008）：续跑/重跑不再重新解析，保证范围可复现
        scope={
            "mode": mode,
            "seed_ids": scope_ids,
            "requested_seed_ids": list(seed_ids) if seed_ids else None,
        },
        config=config.to_dict(),
        status="queued",
    )
    db.add(record)
    db.commit()
    job_id = manager.create("crawl", name="客户线索挖掘", ref_type="crawl_job", ref_id=record.id)

    runner = _make_crawl_runner(
        request.app.state.session_factory,
        job_id=job_id,
        crawl_job_id=record.id,
        config=config,
        search_chain=chain,
        keep_started=False,
    )
    manager.start(job_id, runner)
    return {"job_id": job_id, "crawl_job_id": record.id}


def _continue_crawl(request: Request, db: Session, job) -> dict:
    """续跑 starter（008 契约 §2）：复用原 Task/CrawlJob，只做未完成工作。"""
    manager = request.app.state.job_manager
    if manager.is_active(job.id):
        raise ApiError(409, "already_running", "任务已在执行中，请勿重复继续")

    if job.status not in ("interrupted", "failed"):
        if job.status == "completed":
            message = "任务已完成，无需继续"
        elif job.status == "cancelled":
            message = "已取消的任务不提供继续；如需重跑请使用重新运行"
        elif job.status == "running":
            message = "任务正在运行"
        else:
            message = f"当前状态（{job.status}）不支持继续"
        raise ApiError(409, "not_resumable", message)

    detail = (
        db.get(CrawlJob, job.ref_id)
        if job.ref_type == "crawl_job" and job.ref_id is not None
        else None
    )
    if detail is None:
        raise ApiError(
            409,
            "checkpoint_missing",
            "原任务的断点信息已丢失，无法继续；请重新发起挖掘",
        )

    scope = dict(detail.scope or {})
    if scope.get("seed_ids") is None:
        # 旧记录兼容：首次续跑解析当前待执行种子并落快照（research R10）
        resolved, _mode = resolve_scope_seed_ids(db, None)
        detail.scope = {
            "mode": "legacy_pending",
            "seed_ids": resolved,
            "requested_seed_ids": None,
        }
        db.commit()

    session_factory = request.app.state.session_factory
    config = CrawlConfig.from_dict(detail.config or {})
    store = CrawlCheckpointStore(
        session_factory, crawl_job_id=detail.id, job_id=job.id
    )
    chain = None
    if store.pending_seed_ids():
        # 只有仍需检索时才要求渠道；仅剩抓取时允许无渠道继续（FR-022）
        chain = resolve_search_chain(db, config, session_factory=session_factory)
        if chain is None:
            raise ApiError(
                409,
                "search_not_configured",
                "仍有待检索种子，但未配置可用检索渠道：请在「设置 → 检索渠道」中添加并启用后重试",
            )

    before = {
        "job_status": job.status,
        "job_finished": job.finished_at,
        "job_error": job.error,
        "job_result": job.result,
        "job_progress": dict(job.progress or {}),
        "detail_status": detail.status,
        "detail_finished": detail.finished_at,
    }
    now = datetime.now(UTC)
    job.status = "running"
    job.finished_at = None
    job.error = None
    job.result = None
    if job.started_at is None:
        job.started_at = now
    job.progress = {
        **before["job_progress"],
        "resume_count": int(before["job_progress"].get("resume_count", 0)) + 1,
        "interrupted": False,
    }
    detail.status = "running"
    detail.finished_at = None
    if detail.started_at is None:
        detail.started_at = now
    db.commit()

    runner = _make_crawl_runner(
        session_factory,
        job_id=job.id,
        crawl_job_id=detail.id,
        config=config,
        search_chain=chain,
        keep_started=True,
    )
    try:
        manager.start(job.id, runner)
    except Exception:  # 调度失败：回滚到可继续状态
        job.status = before["job_status"]
        job.finished_at = before["job_finished"]
        job.error = before["job_error"]
        job.result = before["job_result"]
        job.progress = before["job_progress"]
        detail.status = before["detail_status"]
        detail.finished_at = before["detail_finished"]
        db.commit()
        raise
    return {"job_id": job.id, "crawl_job_id": detail.id}


def _rerun_crawl(request: Request, db: Session, job) -> dict:
    """重跑 starter（契约 §3）：从原明细的 scope/config 复原，建新明细行并启动新任务。"""
    detail = db.get(CrawlJob, job.ref_id) if job.ref_id is not None else None
    if detail is None:
        raise ApiError(
            409,
            "not_rerunnable",
            "原挖掘明细已不存在，无法重新运行；请前往挖掘任务页重新发起",
        )
    return start_crawl_job(
        request,
        db,
        seed_ids=(detail.scope or {}).get("seed_ids"),
        config_raw=detail.config or {},
    )


register_starter("crawl", _rerun_crawl)
register_resumer("crawl", _continue_crawl)


@router.post("/crawl/jobs", status_code=202)
async def create_crawl_job(
    payload: CrawlJobRequest, request: Request, db: Session = Depends(get_session)
) -> dict:
    return start_crawl_job(request, db, seed_ids=payload.seed_ids, config_raw=payload.config)


def _jobs_by_crawl_id(db: Session, crawl_ids: list[int]) -> dict[int, Job]:
    """批量取挖掘明细关联任务（同明细多条时以最新为准），避免列表 N+1。"""
    if not crawl_ids:
        return {}
    rows = (
        db.query(Job)
        .filter(Job.ref_type == "crawl_job", Job.ref_id.in_(crawl_ids))
        .order_by(Job.id.asc())
        .all()
    )
    return {row.ref_id: row for row in rows}


@router.get("/crawl/jobs")
def list_crawl_jobs(
    page_params: tuple[int, int] = Depends(pagination),
    db: Session = Depends(get_session),
) -> dict:
    page, page_size = page_params
    result = paginate(db.query(CrawlJob).order_by(CrawlJob.id.desc()), page, page_size)
    rows = result["items"]
    jobs = _jobs_by_crawl_id(db, [row.id for row in rows])
    result["items"] = [crawl_job_to_dict(row, job=jobs.get(row.id)) for row in rows]
    return result


@router.get("/crawl/jobs/{crawl_job_id}")
def get_crawl_job(crawl_job_id: int, db: Session = Depends(get_session)) -> dict:
    row = db.get(CrawlJob, crawl_job_id)
    if row is None:
        raise not_found("挖掘任务")
    job = (
        db.query(Job)
        .filter(Job.ref_type == "crawl_job", Job.ref_id == row.id)
        .order_by(Job.id.desc())
        .first()
    )
    return crawl_job_to_dict(row, job=job)
