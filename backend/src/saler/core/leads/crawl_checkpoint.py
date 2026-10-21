"""挖掘断点存储（008）：范围快照、域名工作集、累计统计与单元状态写入。

设计要点（research.md R2~R5）：
- 断点状态沿用 `seed.status` / `domain.status` / `domain.attempts`；
- 累计统计写入 `crawl_job.stats`，由每个工作单元在**调用方事务内**原子更新；
- 生效种子范围来自 `crawl_job.scope.seed_ids` 快照，续跑不再重新解析；
- 抓取工作集 = 范围内种子命中的域名 ∪ `domain.first_job_id = 当前任务`，
  排除 `is_excluded`；查询按 500 分块，避免 SQLite 变量上限。
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from saler.db.models import CrawlJob, Domain, DomainSeedHit, Seed

TERMINAL_DOMAIN_STATUSES = ("done", "no_contact", "failed")
SEARCH_SEED_STATUSES = ("pending", "running")
CHUNK_SIZE = 500


def iter_chunks(values: Iterable[int], size: int = CHUNK_SIZE) -> Iterator[list[int]]:
    chunk: list[int] = []
    for value in values:
        chunk.append(int(value))
        if len(chunk) >= size:
            yield chunk
            chunk = []
    if chunk:
        yield chunk


def resolve_scope_seed_ids(
    db: Session, requested: list[int] | None
) -> tuple[list[int], str]:
    """固化生效种子范围：显式列表原样去重排序；None/空列表=全部待执行快照。

    返回 `(seed_ids, mode)`；mode ∈ {"explicit", "all_pending"}。
    显式列表保留不存在的/已完成的 ID（运行时跳过），以便审计与进度分母一致。
    """
    if requested:
        return sorted({int(seed_id) for seed_id in requested}), "explicit"
    rows = (
        db.query(Seed.id)
        .filter(Seed.review_status == "approved", Seed.status == "pending")
        .order_by(Seed.id.asc())
        .all()
    )
    return [row[0] for row in rows], "all_pending"


class CrawlCheckpointStore:
    """单个挖掘任务的断点读取/统计写入对象（不持有长生命周期 session）。"""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        crawl_job_id: int,
        job_id: int | None = None,
    ) -> None:
        self._sf = session_factory
        self._crawl_job_id = crawl_job_id
        self._job_id = job_id

    @property
    def job_id(self) -> int | None:
        return self._job_id

    # ---------- 范围与统计 ----------

    def scope_seed_ids(self) -> list[int]:
        with self._sf() as db:
            return self._scope_seed_ids(db)

    def load_stats(self) -> dict[str, int]:
        with self._sf() as db:
            detail = db.get(CrawlJob, self._crawl_job_id)
            return {str(key): int(value) for key, value in (detail.stats or {}).items()} if detail else {}

    def pending_seed_ids(self) -> list[int]:
        with self._sf() as db:
            return self._pending_seed_ids(db, self._scope_seed_ids(db))

    def domain_work_ids(self) -> list[int]:
        with self._sf() as db:
            return self._work_domain_ids(db)

    def pending_domain_ids(self) -> list[int]:
        with self._sf() as db:
            ids = self._work_domain_ids(db)
            return self._ids_with_status(db, ids, ("pending",))

    def domain_total(self) -> int:
        with self._sf() as db:
            return len(self._work_domain_ids(db))

    def terminal_domain_count(self) -> int:
        with self._sf() as db:
            ids = self._work_domain_ids(db)
            return len(self._ids_with_status(db, ids, TERMINAL_DOMAIN_STATUSES))

    def summary(self) -> dict[str, Any]:
        """阶段与完成/剩余摘要（data-model §6）：用于启动对账与续跑初始化。"""
        with self._sf() as db:
            scope = self._scope_seed_ids(db)
            total_seeds, done_seeds, pending_seeds = self._seed_counts(db, scope)
            work_ids = self._work_domain_ids(db, scope)
            total_domains = len(work_ids)
            fetched_domains = len(
                self._ids_with_status(db, work_ids, TERMINAL_DOMAIN_STATUSES)
            )
        if pending_seeds:
            phase = "search"
        elif total_seeds == 0 and total_domains == 0:
            phase = "done"
        else:
            phase = "fetch"
        return {
            "phase": phase,
            "seeds_processed": done_seeds,
            "total_seeds": total_seeds,
            "fetched_domains": fetched_domains,
            "total_domains": total_domains,
        }

    def progress_snapshot(self) -> dict[str, Any]:
        """累计统计 + 阶段摘要（summary 为准，避免 stats 与 DB 状态不一致）。"""
        data: dict[str, Any] = self.load_stats()
        data.update(self.summary())
        return data

    # ---------- 单元写入（调用方持有同一 session 并负责 commit） ----------

    def bump_stats(self, session: Session, delta: dict[str, int]) -> None:
        detail = session.get(CrawlJob, self._crawl_job_id)
        if detail is None:
            return
        stats = {str(key): int(value) for key, value in (detail.stats or {}).items()}
        for key, value in delta.items():
            stats[key] = stats.get(key, 0) + int(value)
        detail.stats = stats
        session.flush()

    def record_seed_result(
        self,
        session: Session,
        seed: Seed,
        *,
        status: str,
        stats_delta: dict[str, int] | None = None,
        note: str | None = None,
        last_run_at: datetime | None = None,
    ) -> None:
        seed.status = status
        if note is not None:
            seed.note = note
        if last_run_at is not None:
            seed.last_run_at = last_run_at
        self.bump_stats(session, stats_delta or {})

    def record_domain_result(
        self,
        session: Session,
        domain: Domain,
        *,
        status: str,
        stats_delta: dict[str, int] | None = None,
        last_error: str | None = None,
        pages_fetched: int | None = None,
        last_crawled_at: datetime | None = None,
    ) -> None:
        domain.status = status
        if last_error is not None:
            domain.last_error = last_error
        if pages_fetched is not None:
            domain.fetched_pages = pages_fetched
        if last_crawled_at is not None:
            domain.last_crawled_at = last_crawled_at
        self.bump_stats(session, stats_delta or {})

    # ---------- 内部查询 ----------

    def _scope_seed_ids(self, db: Session) -> list[int]:
        detail = db.get(CrawlJob, self._crawl_job_id)
        if detail is None:
            return []
        return [int(seed_id) for seed_id in ((detail.scope or {}).get("seed_ids") or [])]

    def _pending_seed_ids(self, db: Session, scope: list[int]) -> list[int]:
        out: list[int] = []
        for chunk in iter_chunks(scope):
            rows = (
                db.query(Seed.id)
                .filter(
                    Seed.id.in_(chunk),
                    Seed.review_status == "approved",
                    Seed.status.in_(SEARCH_SEED_STATUSES),
                )
                .order_by(Seed.id.asc())
                .all()
            )
            out.extend(row[0] for row in rows)
        return sorted(out)

    def _seed_counts(self, db: Session, scope: list[int]) -> tuple[int, int, int]:
        """(有效种子总数, 已完成数, 待检索数)；invalid/删除/未采纳不计入分母。"""
        total = 0
        done = 0
        pending = 0
        for chunk in iter_chunks(scope):
            rows = (
                db.query(Seed.status)
                .filter(
                    Seed.id.in_(chunk),
                    Seed.review_status == "approved",
                    Seed.status != "invalid",
                )
                .all()
            )
            for (status,) in rows:
                total += 1
                if status == "done":
                    done += 1
                elif status in SEARCH_SEED_STATUSES:
                    pending += 1
        return total, done, pending

    def _candidate_domain_ids(
        self, db: Session, scope: list[int] | None = None
    ) -> list[int]:
        """工作集候选：范围内种子命中的域名 ∪ 本任务 `first_job_id` 兜底。"""
        scope = self._scope_seed_ids(db) if scope is None else scope
        candidates: set[int] = set()
        for chunk in iter_chunks(scope):
            rows = (
                db.query(DomainSeedHit.domain_id)
                .filter(DomainSeedHit.seed_id.in_(chunk))
                .all()
            )
            candidates.update(row[0] for row in rows)
        if self._job_id is not None:
            rows = db.query(Domain.id).filter(Domain.first_job_id == self._job_id).all()
            candidates.update(row[0] for row in rows)
        return sorted(candidates)

    def _work_domain_ids(
        self, db: Session, scope: list[int] | None = None
    ) -> list[int]:
        candidates = self._candidate_domain_ids(db, scope)
        if not candidates:
            return []
        eligible: set[int] = set()
        for chunk in iter_chunks(candidates):
            rows = (
                db.query(Domain.id)
                .filter(Domain.id.in_(chunk), Domain.is_excluded.is_(False))
                .all()
            )
            eligible.update(row[0] for row in rows)
        return sorted(eligible)

    def excluded_domain_count(self) -> int:
        """范围内被人工排除的域名数量（排除项不进工作集；续跑需向用户说明）。"""
        with self._sf() as db:
            candidates = self._candidate_domain_ids(db)
            count = 0
            for chunk in iter_chunks(candidates):
                count += (
                    db.query(Domain.id)
                    .filter(Domain.id.in_(chunk), Domain.is_excluded.is_(True))
                    .count()
                )
            return count

    def _ids_with_status(
        self, db: Session, ids: list[int], statuses: tuple[str, ...]
    ) -> list[int]:
        out: list[int] = []
        for chunk in iter_chunks(ids):
            rows = (
                db.query(Domain.id)
                .filter(Domain.id.in_(chunk), Domain.status.in_(statuses))
                .order_by(Domain.id.asc())
                .all()
            )
            out.extend(row[0] for row in rows)
        return out
