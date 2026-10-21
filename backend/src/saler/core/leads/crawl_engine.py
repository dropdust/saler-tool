"""挖掘引擎（FR-019/024/026）：种子 → 检索 → 域名 → 抓取 → 抽取 → 落库。

断点续跑的设计要点：**任务状态全部落在数据库**（seed.status / domain.status /
domain.attempts），进程中断后重跑只处理 pending 项；协作点（ctx.checkpoint）
支撑暂停/取消。
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime

from loguru import logger
from sqlalchemy.orm import Session, sessionmaker

from saler.core.leads import domain_service
from saler.core.leads.company_service import get_or_create_company_for_domain, upsert_contact
from saler.core.leads.crawl_checkpoint import (
    SEARCH_SEED_STATUSES,
    CrawlCheckpointStore,
    iter_chunks,
)
from saler.core.leads.enrich import enrich_domain
from saler.core.leads.extractor import extract_contacts
from saler.core.leads.parser import contact_page_links, page_title
from saler.db.models import Domain, DomainSeedHit, Seed
from saler.jobs.engine import JobContext
from saler.providers.errors import ProviderError
from saler.services.operation_log import log_op


@dataclass
class CrawlConfig:
    results_per_query: int = 50
    concurrency: int = 5
    per_host_delay_s: float = 1.0
    max_pages_per_site: int = 6
    respect_robots: bool = True
    timeout_s: float = 20.0
    proxy: str | None = None
    max_attempts: int = 2

    def to_dict(self) -> dict:
        return {
            "results_per_query": self.results_per_query,
            "concurrency": self.concurrency,
            "per_host_delay_s": self.per_host_delay_s,
            "max_pages_per_site": self.max_pages_per_site,
            "respect_robots": self.respect_robots,
            "timeout_s": self.timeout_s,
            "proxy": self.proxy,
            "max_attempts": self.max_attempts,
        }

    @classmethod
    def from_dict(cls, data: dict | None) -> CrawlConfig:
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in (data or {}).items() if k in known and v is not None})


@dataclass
class _Report:
    data: dict = field(default_factory=dict)

    def bump(self, key: str, amount: int = 1) -> None:
        self.data[key] = self.data.get(key, 0) + amount


@asynccontextmanager
async def _maybe_lock(lock: asyncio.Lock | None):
    """有锁则串行化短事务（并发抓取统计不丢失）；无锁时直通。"""
    if lock is None:
        yield
    else:
        async with lock:
            yield


def _log_parse_failure(ctx: JobContext, url: str, exc: Exception) -> None:
    """单页解析异常：记入任务日志与进程日志后跳过该页，不中断挖掘。"""
    message = f"页面解析失败，已跳过：{url} — {type(exc).__name__}: {exc}"
    ctx.log(message, level="warning")
    logger.opt(exception=exc).warning(message)


class CrawlEngine:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        search,
        fetcher,
        *,
        config: CrawlConfig | None = None,
    ) -> None:
        self._sf = session_factory
        self._search = search
        self._fetcher = fetcher
        self._cfg = config or CrawlConfig()

    # ---------- 对外入口 ----------

    async def run(
        self,
        ctx: JobContext,
        *,
        seed_ids: list[int] | None = None,
        job_id: int | None = None,
        checkpoint_store: CrawlCheckpointStore | None = None,
    ) -> dict:
        if checkpoint_store is not None and job_id is None:
            job_id = checkpoint_store.job_id
        report = _Report(checkpoint_store.load_stats() if checkpoint_store is not None else {})
        if checkpoint_store is not None:
            # 续跑起点先发布当前范围摘要：范围内种子被删除/置 invalid 后即使没有
            # 检索循环，也不能沿用中断前的旧分母（FR-011/023）。
            ctx.progress(**checkpoint_store.summary())
        seed_list = await self._run_search_phase(
            ctx,
            report,
            seed_ids=seed_ids,
            job_id=job_id,
            checkpoint_store=checkpoint_store,
        )
        await self._run_fetch_phase(ctx, report, checkpoint_store=checkpoint_store)
        yield_seed_ids = (
            checkpoint_store.scope_seed_ids() if checkpoint_store is not None else seed_list
        )
        self._recompute_seed_yield(yield_seed_ids)
        if job_id is not None:
            with self._sf() as db:
                log_op(
                    db,
                    "crawl",
                    f"挖掘完成：种子 {report.data.get('seeds_processed', 0)}，"
                    f"新增域名 {report.data.get('domains_found', 0)}，"
                    f"联系方式 {report.data.get('contacts_created', 0)}",
                    ref_type="job",
                    ref_id=job_id,
                    payload=report.data,
                )
        ctx.progress(phase="done", **report.data)
        return report.data

    # ---------- 阶段 1：种子 → 检索 → 域名 ----------

    async def _run_search_phase(
        self,
        ctx: JobContext,
        report: _Report,
        *,
        seed_ids: list[int] | None,
        job_id: int | None,
        checkpoint_store: CrawlCheckpointStore | None = None,
    ) -> list[int]:
        if checkpoint_store is not None:
            scope: list[int] | None = checkpoint_store.scope_seed_ids()
        elif seed_ids:
            scope = list(seed_ids)
        else:
            scope = None

        seed_pairs: list[tuple[int, str]] = []
        with self._sf() as db:
            if scope is not None:
                # 范围快照：跳过已完成/非法种子（done 不再检索，FR-003）；
                # 按 500 分块，避免大范围时 SQLite 变量上限。
                for chunk in iter_chunks(scope):
                    rows = (
                        db.query(Seed.id, Seed.query)
                        .filter(
                            Seed.id.in_(chunk),
                            Seed.review_status == "approved",
                            Seed.status.in_(SEARCH_SEED_STATUSES),
                        )
                        .order_by(Seed.id.asc())
                        .all()
                    )
                    seed_pairs.extend((row[0], row[1]) for row in rows)
                seed_pairs.sort(key=lambda pair: pair[0])
            else:
                rows = (
                    db.query(Seed.id, Seed.query)
                    .filter(Seed.review_status == "approved", Seed.status == "pending")
                    .order_by(Seed.id.asc())
                    .all()
                )
                seed_pairs = [(row[0], row[1]) for row in rows]

        if checkpoint_store is not None:
            total_seeds = checkpoint_store.summary()["total_seeds"]
            if scope is not None:
                skipped = max(0, len(scope) - total_seeds)
                if skipped:
                    # FR-023：范围内被删除/非法/未采纳的种子不进入分母，但要向用户说明
                    ctx.log(
                        f"范围内有 {skipped} 条种子已删除、非法或未采纳，已安全跳过"
                    )
        else:
            total_seeds = len(seed_pairs)

        search_attempts = 0
        search_successes = 0
        for seed_id, query_text in seed_pairs:
            await ctx.checkpoint()
            with self._sf() as db:
                seed = db.get(Seed, seed_id)
                if seed is None or seed.status == "invalid":
                    continue
                seed.status = "running"
                db.commit()
            search_attempts += 1
            try:
                items = self._search.search(query=query_text, count=self._cfg.results_per_query)
            except ProviderError as exc:
                with self._sf() as db:
                    seed = db.get(Seed, seed_id)
                    if seed is not None:
                        if checkpoint_store is not None:
                            checkpoint_store.record_seed_result(
                                db,
                                seed,
                                status="pending",
                                stats_delta={"search_failures": 1},
                                note=f"检索失败：{exc}",
                            )
                        else:
                            seed.status = "pending"  # 保留待重试
                            seed.note = f"检索失败：{exc}"
                        db.commit()
                report.bump("search_failures")
                ctx.log(f"检索失败（保留待重试）：{query_text} — {exc}")
                self._progress_search(ctx, report, checkpoint_store, total_seeds)
                continue
            search_successes += 1

            # 单元事务：域名/命中 + 种子状态 + 累计统计同事务提交（research R5）。
            delta = {"seeds_processed": 1, "domains_found": 0, "domains_duplicate": 0}
            with self._sf() as db:
                seed = db.get(Seed, seed_id)
                if seed is None or seed.status == "invalid":
                    continue
                for item in items:
                    url = getattr(item, "url", "")
                    if not url:
                        continue
                    domain_row, created = domain_service.get_or_create_domain(
                        db,
                        domain=url,
                        homepage_url=url,
                        title=getattr(item, "title", None),
                        snippet=getattr(item, "snippet", None),
                        source=getattr(self._search, "type_key", "search"),
                        job_id=job_id,
                        commit=checkpoint_store is None,
                    )
                    hit = (
                        db.query(DomainSeedHit)
                        .filter_by(domain_id=domain_row.id, seed_id=seed_id)
                        .first()
                    )
                    if hit is None:
                        db.add(
                            DomainSeedHit(
                                domain_id=domain_row.id,
                                seed_id=seed_id,
                                job_id=job_id,
                            )
                        )
                        if checkpoint_store is None:
                            db.commit()
                        else:
                            db.flush()
                    key = "domains_found" if created else "domains_duplicate"
                    delta[key] += 1
                    report.bump(key)
                now = datetime.now(UTC)
                if checkpoint_store is not None:
                    checkpoint_store.record_seed_result(
                        db,
                        seed,
                        status="done",
                        stats_delta=delta,
                        last_run_at=now,
                    )
                else:
                    seed.status = "done"
                    seed.last_run_at = now
                db.commit()
            report.bump("seeds_processed")
            self._progress_search(ctx, report, checkpoint_store, total_seeds)

        failed_searches = search_attempts - search_successes
        if failed_searches:
            # T350 / spec Edge「检索渠道限额或故障」：ProviderError 表示该次已尝试
            # 全部渠道仍失败；只要留下 pending 种子，就不得把任务收口为 completed
            # ——否则终态任务无法继续，未完成种子只能靠新建任务重来。
            # 抛错让 runner/JobManager 收口为 failed，断点与累计统计保留，可再次继续。
            raise RuntimeError(
                f"检索渠道失败：{failed_searches} 条种子未完成检索（已尝试全部渠道）；"
                "断点已保留，请检查「设置 → 检索渠道」或跳过失败种子后继续"
            )
        return [seed_id for seed_id, _ in seed_pairs]

    def _progress_search(
        self,
        ctx: JobContext,
        report: _Report,
        checkpoint_store: CrawlCheckpointStore | None,
        total_seeds: int,
    ) -> None:
        processed = (
            checkpoint_store.summary()["seeds_processed"]
            if checkpoint_store is not None
            else report.data.get("seeds_processed", 0)
        )
        ctx.progress(
            phase="search",
            seeds_processed=processed,
            total_seeds=total_seeds,
            domains_found=report.data.get("domains_found", 0),
        )

    # ---------- 阶段 2：抓取与抽取 ----------

    async def _run_fetch_phase(
        self,
        ctx: JobContext,
        report: _Report,
        *,
        checkpoint_store: CrawlCheckpointStore | None = None,
    ) -> None:
        if checkpoint_store is not None:
            # T353 / spec Edge「中断期间域名被排除」：排除项不进工作集，但跳过
            # 不能是静默的——像种子跳过一样在任务日志里说明数量（含无待抓时）。
            excluded = checkpoint_store.excluded_domain_count()
            if excluded:
                ctx.log(f"范围内有 {excluded} 个域名已被排除，已跳过")
            pending_ids = checkpoint_store.pending_domain_ids()
            summary = checkpoint_store.summary()
            total_domains = summary["total_domains"]
            fetched_base = summary["fetched_domains"]
        else:
            with self._sf() as db:
                pending_ids = [
                    row.id
                    for row in db.query(Domain)
                    .filter(Domain.status == "pending", Domain.is_excluded.is_(False))
                    .order_by(Domain.id.asc())
                    .all()
                ]
            total_domains = len(pending_ids)
            fetched_base = 0
        if not pending_ids:
            return

        semaphore = asyncio.Semaphore(max(1, self._cfg.concurrency))
        stats_lock = asyncio.Lock() if checkpoint_store is not None else None
        terminal_processed = 0

        async def worker(domain_id: int) -> dict:
            nonlocal terminal_processed
            async with semaphore:
                delta = await self._process_domain(
                    ctx,
                    domain_id,
                    checkpoint_store=checkpoint_store,
                    stats_lock=stats_lock,
                )
            if any(
                delta.get(key)
                for key in ("domains_done", "domains_no_contact", "domains_failed")
            ):
                terminal_processed += 1
            ctx.progress(
                phase="fetch",
                fetched_domains=fetched_base + terminal_processed,
                total_domains=total_domains,
            )
            return delta

        results = await asyncio.gather(*(worker(domain_id) for domain_id in pending_ids))
        for delta in results:
            for key, value in delta.items():
                report.bump(key, value)

    async def _process_domain(
        self,
        ctx: JobContext,
        domain_id: int,
        *,
        checkpoint_store: CrawlCheckpointStore | None = None,
        stats_lock: asyncio.Lock | None = None,
    ) -> dict:
        await ctx.checkpoint()
        with self._sf() as db:
            domain_row = db.get(Domain, domain_id)
            if (
                domain_row is None
                or domain_row.status != "pending"
                or domain_row.is_excluded
            ):
                return {}
            domain_name = domain_row.domain
            homepage = domain_row.homepage_url or f"https://{domain_name}/"

        cfg = self._cfg
        pages: list[tuple[str, str]] = []  # (url, html)
        first = await self._fetcher.fetch(homepage)
        if first.error is None and first.status == 200:
            pages.append((homepage, first.text))
            try:
                links = contact_page_links(
                    first.text, base_url=homepage, limit=max(0, cfg.max_pages_per_site - 1)
                )
            except Exception as exc:  # noqa: BLE001 — 首页链接解析失败仍可用首页正文
                _log_parse_failure(ctx, homepage, exc)
                links = []
            for link in links:
                sub = await self._fetcher.fetch(link)
                if sub.error is None and sub.status == 200:
                    pages.append((link, sub.text))
                elif sub.error is not None:
                    logger.debug("联系页抓取失败，已跳过 {}：{}", link, sub.error)

        if not pages:
            async with _maybe_lock(stats_lock):
                return self._record_failure(
                    domain_id,
                    first.error or f"http_{first.status}",
                    checkpoint_store=checkpoint_store,
                )

        seen: set[tuple[str, str]] = set()
        contacts = []
        for page_url, html_text in pages:
            try:
                page_contacts = extract_contacts(html_text, page_url=page_url)
            except Exception as exc:  # noqa: BLE001 — 单页抽取失败只跳过该页
                _log_parse_failure(ctx, page_url, exc)
                continue
            for contact in page_contacts:
                key = (contact.type, contact.value_normalized)
                if key not in seen:
                    seen.add(key)
                    contacts.append(contact)

        async with _maybe_lock(stats_lock):
            return self._record_success(
                domain_id,
                pages,
                contacts,
                checkpoint_store=checkpoint_store,
            )

    def _record_failure(
        self,
        domain_id: int,
        error: str,
        *,
        checkpoint_store: CrawlCheckpointStore | None,
    ) -> dict:
        with self._sf() as db:
            row = db.get(Domain, domain_id)
            if row is None:
                return {}
            row.attempts += 1
            row.last_error = error
            if row.attempts >= self._cfg.max_attempts:
                row.status = "failed"
            failed = row.status == "failed"
            delta = {"domains_failed": 1} if failed else {"domains_retry": 1}
            if checkpoint_store is not None:
                # 单元状态与累计统计同事务提交（research R5）
                checkpoint_store.record_domain_result(
                    db, row, status=row.status, stats_delta=delta, last_error=error
                )
            db.commit()
        return delta

    def _record_success(
        self,
        domain_id: int,
        pages: list[tuple[str, str]],
        contacts: list,
        *,
        checkpoint_store: CrawlCheckpointStore | None,
    ) -> dict:
        delta = {"pages_fetched": len(pages)}
        with self._sf() as db:
            row = db.get(Domain, domain_id)
            if row is None:
                return {}
            row.attempts += 1
            row.fetched_pages = len(pages)
            row.status = "done" if contacts else "no_contact"
            row.last_crawled_at = datetime.now(UTC)
            row.last_error = None
            first_url, first_html = pages[0]
            try:
                title = page_title(first_html)
            except Exception as exc:  # noqa: BLE001 — 标题解析失败不影响入库
                logger.opt(exception=exc).warning("页面标题解析失败，已忽略 {}：{}", first_url, exc)
                title = None
            if title and not row.title:
                row.title = title
            try:
                enrich_domain(db, row, html=first_html)
            except Exception as exc:  # noqa: BLE001 — 富化解析失败不影响入库
                logger.opt(exception=exc).warning("域名富化解析失败，已忽略 {}：{}", row.domain, exc)
            company, created_company = get_or_create_company_for_domain(
                db,
                domain_row=row,
                name=title,
                commit=checkpoint_store is None,
            )
            delta["companies_created"] = 1 if created_company else 0
            created_contacts = 0
            for contact in contacts:
                _row, created = upsert_contact(
                    db,
                    company_id=company.id,
                    domain_id=row.id,
                    type_=contact.type,
                    value=contact.value,
                    value_normalized=contact.value_normalized,
                    category=contact.category,
                    source_url=contact.source_url,
                    validity=contact.validity,
                    commit=checkpoint_store is None,
                )
                created_contacts += 1 if created else 0
            delta["contacts_created"] = created_contacts
            delta["domains_done" if contacts else "domains_no_contact"] = 1
            if checkpoint_store is not None:
                checkpoint_store.record_domain_result(
                    db,
                    row,
                    status=row.status,
                    stats_delta=delta,
                    last_error=None,
                    pages_fetched=len(pages),
                    last_crawled_at=row.last_crawled_at,
                )
            db.commit()
        return delta

    def _recompute_seed_yield(self, seed_ids: list[int]) -> None:
        if not seed_ids:
            return
        from saler.core.seeds.yield_stats import recompute_seed_yield

        with self._sf() as db:
            recompute_seed_yield(db, seed_ids)
