"""T227 任务契约基座：多状态过滤 / 未知状态 422 / SSE 终态快照映射 / interrupted 控制拒绝。

对应契约 §1（过滤扩展）与 §2（状态值域 + 快照映射修正）；data-model.md §1 状态机。
SSE 用例沿用 test_sse_flow.py 的 httpx.AsyncClient 流式模式（TestClient 缓冲读取会等待流耗尽）。
"""

from __future__ import annotations

import asyncio
import json

import httpx

from saler.db.models import CrawlJob, Job
from tests.conftest import wait_job
from tests.fixtures.crawl_resume import (
    interrupt_crawl,
    make_crawl_job,
    make_harvest_domains,
    make_seeds,
)
from tests.fixtures.fakes.fetcher_fake import FakeFetcher
from tests.fixtures.fakes.search_fake import FakeSearchProvider


def _seed_jobs(session_factory, specs: list[tuple[str, str]]) -> list[int]:
    ids: list[int] = []
    with session_factory() as db:
        for job_type, status in specs:
            row = Job(job_type=job_type, name=f"{job_type}-{status}", status=status)
            db.add(row)
            db.commit()
            ids.append(row.id)
    return ids


async def _sse_events(ac: httpx.AsyncClient, job_id: int) -> tuple[list[str], list[dict]]:
    """读取一个已终态任务的事件流（快照 + 终态事件后即断）。"""
    events: list[str] = []
    payloads: list[dict] = []
    current: str | None = None
    async with ac.stream("GET", f"/api/v1/jobs/{job_id}/events") as resp:
        assert resp.status_code == 200, await resp.aread()
        async for line in resp.aiter_lines():
            if line.startswith("event:"):
                current = line.split(":", 1)[1].strip()
                events.append(current)
            elif line.startswith("data:") and current:
                payloads.append(json.loads(line.split(":", 1)[1].strip()))
                if current in ("done", "error"):
                    break
    return events, payloads


def _make_async_app(engine, session_factory):
    from saler.api.main import create_app

    return create_app(engine=engine, session_factory=session_factory, token="t")


# ---------- 多状态过滤（契约 §1） ----------


def test_list_jobs_multi_status_filter(client, session_factory):
    _seed_jobs(
        session_factory,
        [("t", "queued"), ("t", "running"), ("t", "paused"), ("t", "completed"), ("t", "failed")],
    )
    resp = client.get("/api/v1/jobs", params={"status": "running,paused,queued"})
    assert resp.status_code == 200, resp.text
    statuses = {item["status"] for item in resp.json()["items"]}
    assert statuses == {"queued", "running", "paused"}


def test_list_jobs_multi_status_ignores_blank_tokens(client, session_factory):
    _seed_jobs(session_factory, [("t", "running"), ("t", "completed")])
    resp = client.get("/api/v1/jobs", params={"status": " running , ,paused "})
    assert resp.status_code == 200, resp.text
    statuses = {item["status"] for item in resp.json()["items"]}
    assert statuses == {"running"}


def test_list_jobs_single_status_compat(client, session_factory):
    _seed_jobs(session_factory, [("t", "running"), ("t", "completed")])
    resp = client.get("/api/v1/jobs", params={"status": "running"})
    assert resp.status_code == 200, resp.text
    statuses = {item["status"] for item in resp.json()["items"]}
    assert statuses == {"running"}


def test_list_jobs_unknown_status_422(client):
    resp = client.get("/api/v1/jobs", params={"status": "running,bogus"})
    assert resp.status_code == 422, resp.text
    body = resp.json()
    assert body["code"] == "unprocessable"
    assert "bogus" in body["message"]


# ---------- SSE 终态快照映射（契约 §2 修正） ----------


async def _stream_terminal(engine, session_factory, job_type: str, status: str):
    app = _make_async_app(engine, session_factory)
    transport = httpx.ASGITransport(app=app)
    (job_id,) = _seed_jobs(session_factory, [(job_type, status)])
    async with httpx.AsyncClient(
        transport=transport, base_url="http://test", headers={"X-App-Token": "t"}, timeout=10
    ) as ac:
        return await asyncio.wait_for(_sse_events(ac, job_id), timeout=10)


async def test_sse_snapshot_completed_emits_done(engine, session_factory):
    events, payloads = await _stream_terminal(engine, session_factory, "t", "completed")
    assert events[0] == "progress"
    assert payloads[0]["snapshot"]["status"] == "completed"
    assert events[-1] == "done"


async def test_sse_snapshot_failed_emits_error_job_failed(engine, session_factory):
    events, payloads = await _stream_terminal(engine, session_factory, "t", "failed")
    assert events[0] == "progress"
    assert payloads[0]["snapshot"]["status"] == "failed"
    assert events[-1] == "error"
    assert payloads[-1]["code"] == "job_failed"


async def test_sse_snapshot_cancelled_emits_error_cancelled(engine, session_factory):
    events, payloads = await _stream_terminal(engine, session_factory, "crawl", "cancelled")
    assert events[0] == "progress"
    assert payloads[0]["snapshot"]["status"] == "cancelled"
    assert events[-1] == "error"
    assert payloads[-1]["code"] == "cancelled"


async def test_sse_snapshot_interrupted_emits_error_interrupted(engine, session_factory):
    events, payloads = await _stream_terminal(engine, session_factory, "crawl", "interrupted")
    assert events[0] == "progress"
    assert payloads[0]["snapshot"]["status"] == "interrupted"
    assert events[-1] == "error"
    assert payloads[-1]["code"] == "interrupted"
    assert "中断" in payloads[-1]["message"]


async def test_sse_snapshot_includes_checkpoint_resumable(engine, session_factory):
    """008 契约 §1：SSE 快照与列表/详情同源输出可继续能力。"""
    events, payloads = await _stream_terminal(engine, session_factory, "crawl", "interrupted")
    assert events[0] == "progress"
    assert payloads[0]["snapshot"]["checkpoint_resumable"] is True


# ---------- 008 可继续能力字段（契约 §1） ----------


def test_job_payload_includes_checkpoint_resumable(client, session_factory):
    (job_id,) = _seed_jobs(session_factory, [("crawl", "interrupted")])
    detail = client.get(f"/api/v1/jobs/{job_id}").json()
    assert detail["checkpoint_resumable"] is True

    listed = client.get("/api/v1/jobs", params={"status": "interrupted"}).json()["items"]
    assert listed[0]["checkpoint_resumable"] is True


def test_checkpoint_resumable_false_for_completed_and_non_crawl(client, session_factory):
    (crawl_completed,) = _seed_jobs(session_factory, [("crawl", "completed")])
    (backup_interrupted,) = _seed_jobs(session_factory, [("backup", "interrupted")])
    assert client.get(f"/api/v1/jobs/{crawl_completed}").json()["checkpoint_resumable"] is False
    assert (
        client.get(f"/api/v1/jobs/{backup_interrupted}").json()["checkpoint_resumable"] is False
    )


# ---------- interrupted 为终态：控制操作一律 409 ----------


def test_interrupted_rejects_control(client, session_factory):
    (job_id,) = _seed_jobs(session_factory, [("crawl", "interrupted")])
    for action in ("pause", "resume", "cancel"):
        resp = client.post(f"/api/v1/jobs/{job_id}/{action}")
        assert resp.status_code == 409, f"{action}: {resp.text}"


# ---------- 重跑（契约 §3：三守卫 + 成功 + 新任务元数据） ----------


def test_rerun_missing_job_404(client):
    assert client.post("/api/v1/jobs/404/rerun").status_code == 404


def test_rerun_type_without_starter_409(client, session_factory):
    (job_id,) = _seed_jobs(session_factory, [("campaign_send", "failed")])
    resp = client.post(f"/api/v1/jobs/{job_id}/rerun")
    assert resp.status_code == 409, resp.text
    body = resp.json()
    assert body["code"] == "not_rerunnable"
    assert "重新运行" in body["message"] and "重新发起" in body["message"]  # 附后续指引语义


def test_rerun_non_terminal_409(client, session_factory):
    (job_id,) = _seed_jobs(session_factory, [("company_import", "running")])
    resp = client.post(f"/api/v1/jobs/{job_id}/rerun")
    assert resp.status_code == 409 and resp.json()["code"] == "not_terminal"


def test_rerun_completed_409(client, session_factory):
    (job_id,) = _seed_jobs(session_factory, [("company_import", "completed")])
    resp = client.post(f"/api/v1/jobs/{job_id}/rerun")
    assert resp.status_code == 409 and resp.json()["code"] == "already_completed"


def test_rerun_import_rebuilds_request_and_drops_old_payload(client, session_factory):
    """以原 `params` 重建请求；新任务**不复制** progress/result/error（哨兵值验证）。"""
    with session_factory() as db:
        original = Job(
            job_type="ingest_harvest",
            name="回灌收割结果",
            status="failed",
            params={"path": "/nonexistent/rerun.csv", "content": None},
            progress={"phase": "SENTINEL-PROGRESS"},
            result={"rows": 999},
            error="SENTINEL-ERROR",
        )
        db.add(original)
        db.commit()
        original_id = original.id

    resp = client.post(f"/api/v1/jobs/{original_id}/rerun")
    assert resp.status_code == 202, resp.text
    new_id = resp.json()["job_id"]
    assert new_id != original_id

    row = wait_job(client, new_id)  # 坏路径必然失败，但失败是"它自己"的
    assert row["job_type"] == "ingest_harvest" and row["name"] == "回灌收割结果"
    assert row["result"] is None
    assert "SENTINEL" not in json.dumps(row, ensure_ascii=False)
    with session_factory() as db:  # params 不进 API 负载（可能含整份名单内容）→ 落库侧核对
        rerun = db.get(Job, new_id)
        assert rerun.params == {"path": "/nonexistent/rerun.csv", "content": None}
        assert rerun.progress == {} and rerun.result is None
        assert "SENTINEL" not in (rerun.error or "")  # 失败原因是它自己的


def test_rerun_failed_harvest_after_fix_end_to_end(client, session_factory, tmp_path):
    """真实起点：回灌失败（文件缺失）→ 补上文件 → 重跑同参数并完成（用户主动操作）。"""
    harvest = tmp_path / "harvest.jsonl"
    failed = client.post("/api/v1/seeds/ingest", json={"path": str(harvest)})
    assert failed.status_code == 202
    original = wait_job(client, failed.json()["job_id"])
    assert original["status"] == "failed"

    harvest.write_text(
        '{"seed_query": "rerun 电力金具", "results": [{"url": "https://r.example.com/", "title": "R"}]}\n',
        encoding="utf-8",
    )
    resp = client.post(f"/api/v1/jobs/{original['id']}/rerun")
    assert resp.status_code == 202, resp.text
    rerun = wait_job(client, resp.json()["job_id"])
    assert rerun["status"] == "completed"
    assert rerun["job_type"] == "ingest_harvest" and rerun["name"] == original["name"]
    assert rerun["id"] != original["id"]
    with session_factory() as db:  # params 不进 API 负载 → 落库侧核对"原样重建"
        assert db.get(Job, rerun["id"]).params["path"] == str(harvest)


# ---------- 008 断点续跑（契约 §2） ----------


def _interrupted_crawl(session_factory, *, seed_pending: bool = True):
    with session_factory() as db:
        seed = make_seeds(db, 1, batch="continue")[0]
        if not seed_pending:
            seed.status = "done"
            db.commit()
        job, detail = make_crawl_job(db, seed_ids=[seed.id])
        domain = make_harvest_domains(db, seed, 1, job_id=job.id)[0]
        interrupt_crawl(session_factory, job.id, detail.id)
        return job.id, detail.id, seed.id, seed.query, domain.homepage_url


def _patch_continue_pipeline(monkeypatch, *, query: str, url: str):
    search = FakeSearchProvider({query: [{"url": url}]})
    fetcher = FakeFetcher(
        {url: '<html><body><p>info@resume.example</p></body></html>'}
    )
    monkeypatch.setattr(
        "saler.api.routes.crawl.resolve_search_chain",
        lambda db, config, session_factory=None: search,
    )
    monkeypatch.setattr("saler.api.routes.crawl.Fetcher", lambda **_kwargs: fetcher)
    return search, fetcher


def test_continue_missing_job_404(client):
    assert client.post("/api/v1/jobs/404/continue").status_code == 404


def test_continue_type_without_resumer_409(client, session_factory):
    (job_id,) = _seed_jobs(session_factory, [("backup", "interrupted")])
    resp = client.post(f"/api/v1/jobs/{job_id}/continue")
    assert resp.status_code == 409, resp.text
    body = resp.json()
    assert body["code"] == "not_continuable"
    assert "不支持断点继续" in body["message"]


def test_continue_completed_409(client, session_factory):
    (job_id,) = _seed_jobs(session_factory, [("crawl", "completed")])
    resp = client.post(f"/api/v1/jobs/{job_id}/continue")
    assert resp.status_code == 409 and resp.json()["code"] == "not_resumable"
    assert "已完成" in resp.json()["message"]


def test_continue_cancelled_409(client, session_factory):
    (job_id,) = _seed_jobs(session_factory, [("crawl", "cancelled")])
    resp = client.post(f"/api/v1/jobs/{job_id}/continue")
    assert resp.status_code == 409 and resp.json()["code"] == "not_resumable"
    assert "取消" in resp.json()["message"]


def test_continue_running_409(client, session_factory):
    (job_id,) = _seed_jobs(session_factory, [("crawl", "running")])
    resp = client.post(f"/api/v1/jobs/{job_id}/continue")
    assert resp.status_code == 409 and resp.json()["code"] == "not_resumable"
    assert "正在运行" in resp.json()["message"]


def test_continue_requires_search_channel_when_pending_seed(
    client, session_factory, monkeypatch
):
    job_id, detail_id, _seed_id, _query, _url = _interrupted_crawl(session_factory)
    monkeypatch.setattr(
        "saler.api.routes.crawl.resolve_search_chain",
        lambda db, config, session_factory=None: None,
    )

    resp = client.post(f"/api/v1/jobs/{job_id}/continue")

    assert resp.status_code == 409, resp.text
    assert resp.json()["code"] == "search_not_configured"
    with session_factory() as db:
        assert db.get(Job, job_id).status == "interrupted"
        assert db.get(CrawlJob, detail_id).status == "interrupted"


def test_continue_success_reuses_same_ids(client, session_factory, monkeypatch):
    job_id, detail_id, _seed_id, query, url = _interrupted_crawl(session_factory)
    _patch_continue_pipeline(monkeypatch, query=query, url=url)

    resp = client.post(f"/api/v1/jobs/{job_id}/continue")

    assert resp.status_code == 202, resp.text
    assert resp.json() == {"job_id": job_id, "crawl_job_id": detail_id}
    job = wait_job(client, job_id)
    assert job["status"] == "completed"
    detail = client.get(f"/api/v1/crawl/jobs/{detail_id}").json()
    assert detail["status"] == "completed"
    with session_factory() as db:
        assert db.query(Job).count() == 1
        assert db.query(CrawlJob).count() == 1


def test_crawl_job_payload_includes_linked_job_summary(client, session_factory):
    """008 契约 §3：挖掘明细列表/详情携带关联任务摘要，供挖掘页直接续跑。"""
    with session_factory() as db:
        seed = make_seeds(db, 1, batch="linked")[0]
        job, detail = make_crawl_job(db, seed_ids=[seed.id], status="interrupted")

    resp = client.get("/api/v1/crawl/jobs")

    assert resp.status_code == 200
    item = next(row for row in resp.json()["items"] if row["id"] == detail.id)
    assert item["job"] == {
        "id": job.id,
        "status": "interrupted",
        "checkpoint_resumable": True,
        "progress": {},
    }
    detail_resp = client.get(f"/api/v1/crawl/jobs/{detail.id}")
    assert detail_resp.status_code == 200
    assert detail_resp.json()["job"]["id"] == job.id


def test_continue_failed_job_resumes_from_checkpoint(client, session_factory, monkeypatch):
    """US4：运行异常失败但仍有未完成工作的任务可继续。"""
    with session_factory() as db:
        seed = make_seeds(db, 1, batch="failed-resume")[0]
        job, detail = make_crawl_job(db, seed_ids=[seed.id], status="failed")
        domain = make_harvest_domains(db, seed, 1, job_id=job.id)[0]
        job_id, detail_id = job.id, detail.id
        query, url = seed.query, domain.homepage_url
    _patch_continue_pipeline(monkeypatch, query=query, url=url)

    resp = client.post(f"/api/v1/jobs/{job_id}/continue")

    assert resp.status_code == 202, resp.text
    assert resp.json() == {"job_id": job_id, "crawl_job_id": detail_id}
    assert wait_job(client, job_id)["status"] == "completed"
    assert client.get(f"/api/v1/crawl/jobs/{detail_id}").json()["status"] == "completed"


def test_continue_legacy_scope_resolves_pending_seeds(client, session_factory, monkeypatch):
    """US4：旧记录 scope.seed_ids=null 时，首次续跑解析待执行种子并落 legacy 快照。"""
    with session_factory() as db:
        seed = make_seeds(db, 1, batch="legacy")[0]
        job, detail = make_crawl_job(db, seed_ids=[seed.id], status="interrupted")
        detail.scope = {"seed_ids": None}
        db.commit()
        interrupt_crawl(session_factory, job.id, detail.id)
        job_id, detail_id = job.id, detail.id
        query = seed.query
    _patch_continue_pipeline(
        monkeypatch, query=query, url="https://legacy-resume.example/"
    )

    resp = client.post(f"/api/v1/jobs/{job_id}/continue")

    assert resp.status_code == 202, resp.text
    assert wait_job(client, job_id)["status"] == "completed"
    scope = client.get(f"/api/v1/crawl/jobs/{detail_id}").json()["scope"]
    assert scope["mode"] == "legacy_pending"
    assert scope["seed_ids"] == [seed.id]


def test_continue_fetch_only_does_not_require_search(client, session_factory, monkeypatch):
    """US4：所有种子已完成时只续抓取，不要求检索渠道。"""
    with session_factory() as db:
        seed = make_seeds(db, 1, batch="fetch-only")[0]
        seed.status = "done"
        db.commit()
        job, detail = make_crawl_job(db, seed_ids=[seed.id])
        domain = make_harvest_domains(db, seed, 1, job_id=job.id)[0]
        interrupt_crawl(session_factory, job.id, detail.id)
        job_id = job.id
        url = domain.homepage_url
    chain_calls: list[int] = []
    monkeypatch.setattr(
        "saler.api.routes.crawl.resolve_search_chain",
        lambda db, config, session_factory=None: chain_calls.append(1) or None,
    )
    fetcher = FakeFetcher(
        {url: "<html><body><p>info@fetch-only.example</p></body></html>"}
    )
    monkeypatch.setattr("saler.api.routes.crawl.Fetcher", lambda **_kwargs: fetcher)

    resp = client.post(f"/api/v1/jobs/{job_id}/continue")

    assert resp.status_code == 202, resp.text
    assert wait_job(client, job_id)["status"] == "completed"
    assert chain_calls == []
    assert url in fetcher.calls


def test_continue_missing_checkpoint_409(client, session_factory):
    """US4：明细丢失时拒绝继续并给出 checkpoint_missing。"""
    with session_factory() as db:
        job = Job(
            job_type="crawl",
            name="缺失明细",
            status="interrupted",
            ref_type="crawl_job",
            ref_id=999,
        )
        db.add(job)
        db.commit()
        job_id = job.id

    resp = client.post(f"/api/v1/jobs/{job_id}/continue")

    assert resp.status_code == 409
    assert resp.json()["code"] == "checkpoint_missing"
    assert "断点信息已丢失" in resp.json()["message"]


def test_continue_with_no_remaining_work_completes(client, session_factory):
    """US4：没有剩余工作（种子已完成、无待抓域名）时续跑立即完成。"""
    with session_factory() as db:
        seed = make_seeds(db, 1, batch="no-work")[0]
        seed.status = "done"
        db.commit()
        job, detail = make_crawl_job(db, seed_ids=[seed.id])
        interrupt_crawl(session_factory, job.id, detail.id)
        job_id, detail_id = job.id, detail.id

    resp = client.post(f"/api/v1/jobs/{job_id}/continue")

    assert resp.status_code == 202, resp.text
    assert wait_job(client, job_id)["status"] == "completed"
    assert client.get(f"/api/v1/crawl/jobs/{detail_id}").json()["status"] == "completed"
