"""启动对账：进程退出遗留的非终态任务 → `interrupted`（005-T246 / FR-017）。

- 语义：`interrupted` 区别于 `failed`（运行出错）与 `cancelled`（用户操作）——它只由本模块写入；
- 只改状态、绝不重放：对外调用（检索/抓取/发送/模型）不因对账自动重发，重跑一律用户点击触发；
- 幂等：非终态集合（queued/running/paused）一次收口后再次执行为空操作，且不重写首次的
  `finished_at`；终态一律不动（防"退出瞬间恰逢完成"被误标）；
- 挖掘任务联动其领域明细 `crawl_job`（`job.ref_type='crawl_job'`），保证台账与明细全周期一致。
"""

from __future__ import annotations

from datetime import UTC, datetime

from loguru import logger
from sqlalchemy.orm import Session, sessionmaker

from saler.core.leads.crawl_checkpoint import CrawlCheckpointStore
from saler.db.models import CrawlJob, Job, Seed
from saler.jobs.engine import JOB_STATUSES, TERMINAL_STATUSES

#: 非终态集合由 engine 的单一事实源派生（新增状态时不必改这里）
NON_TERMINAL_STATUSES = tuple(status for status in JOB_STATUSES if status not in TERMINAL_STATUSES)
#: 明细已到达这些终态时，把台账镜像为同一状态（修复"完成瞬间退出"竞态）
MIRRORABLE_DETAIL_STATUSES = ("completed", "failed", "cancelled")


def reconcile_interrupted_jobs(session_factory: sessionmaker[Session]) -> dict:
    """把进程退出遗留的非终态任务/明细/种子收口，并补齐断点摘要（幂等）。

    008 扩展（FR-010/014）：
    - 所有 `seed.status='running'` → `pending`（启动后不存在真实执行者）；
    - 非终态 Job 若关联明细已终态，则镜像为同一状态（不误标 interrupted）；
    - 中断的挖掘任务从范围/状态重算 `progress` 的阶段与完成/剩余摘要。

    返回 `{"jobs": 收口任务数, "crawl_jobs": 联动明细数, "seeds_reset": 复位种子数,
    "jobs_mirrored": 镜像任务数}`；应用启动时调用一次（create_app）。
    """
    now = datetime.now(UTC)
    interrupted_crawl_ids: list[tuple[int, int]] = []
    mirrored_failed_crawl_ids: list[tuple[int, int]] = []
    with session_factory() as db:
        seeds_reset = (
            db.query(Seed)
            .filter(Seed.status == "running")
            .update({"status": "pending"}, synchronize_session=False)
        )
        rows = db.query(Job).filter(Job.status.in_(NON_TERMINAL_STATUSES)).all()
        interrupted = 0
        crawl_jobs = 0
        mirrored = 0
        for job in rows:
            detail = (
                db.get(CrawlJob, job.ref_id)
                if job.ref_type == "crawl_job" and job.ref_id is not None
                else None
            )
            if detail is not None and detail.status in MIRRORABLE_DETAIL_STATUSES:
                # 明细已终态：台账镜像，不误标中断（也不提供无意义续跑）
                job.status = detail.status
                job.finished_at = detail.finished_at or now
                job.result = detail.stats or {}
                if detail.status == "failed":
                    # T354：failed 明细可能仍有未完成单元（引擎报错后进程才退出）。
                    # 不在这里写 phase=done；提交后按真实状态重算摘要。
                    mirrored_failed_crawl_ids.append((job.id, detail.id))
                else:
                    job.progress = {**(job.progress or {}), "phase": "done"}
                mirrored += 1
                continue
            job.status = "interrupted"
            job.finished_at = now
            interrupted += 1
            if detail is not None:
                if detail.status not in TERMINAL_STATUSES:
                    detail.status = "interrupted"
                    detail.finished_at = now
                    crawl_jobs += 1
                if detail.status == "interrupted":
                    interrupted_crawl_ids.append((job.id, detail.id))
        db.commit()

    # 第二遍：状态已提交，为中断/镜像失败且仍有断点的挖掘任务重算阶段与完成/剩余摘要
    summary_targets = interrupted_crawl_ids + mirrored_failed_crawl_ids
    if summary_targets:
        with session_factory() as db:
            for job_id, crawl_job_id in summary_targets:
                job = db.get(Job, job_id)
                if job is None or job.status not in ("interrupted", "failed"):
                    continue
                summary = CrawlCheckpointStore(
                    session_factory, crawl_job_id=crawl_job_id, job_id=job_id
                ).summary()
                job.progress = {
                    **(job.progress or {}),
                    **summary,
                    # interrupted 仅用于中断态；failed 明确清掉可能残留的旧标记
                    "interrupted": job.status == "interrupted",
                }
            db.commit()

    report = {
        "jobs": interrupted,
        "crawl_jobs": crawl_jobs,
        "seeds_reset": int(seeds_reset or 0),
        "jobs_mirrored": mirrored,
    }
    if any(report.values()):
        logger.info(
            "启动对账：收口 {jobs} 个中断任务、{crawl_jobs} 条挖掘明细、"
            "复位 {seeds_reset} 条种子、镜像 {jobs_mirrored} 个终态任务".format(**report)
        )
    return report
