# Contract: 挖掘任务断点续跑

**Feature**: `008-mining-task-resume` | **Date**: 2026-10-20

本契约是 001 `contracts/local-api.md` 的增量扩展；通用约定（`/api/v1` 前缀、`X-App-Token` 校验、错误包 `{code, message, details}`、分页/时间格式）沿用 001。

---

## 1. 能力字段（`GET /api/v1/jobs`、`GET /api/v1/jobs/{job_id}`、SSE 快照）

### 响应新增字段

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `checkpoint_resumable` | boolean | 该任务当前是否可由用户点击"继续"从断点恢复。派生规则：任务类型 `continuable`（本期仅 `crawl`）且 `status ∈ {interrupted, failed}` |

- `can_pause`、`rerunnable` 等既有字段不变。
- 新增字段为纯增量；旧客户端忽略即可。
- SSE 快照同样包含该字段（`job_to_dict` 统一输出）。

示例（已中断的挖掘任务）：

```json
{
  "id": 42,
  "job_type": "crawl",
  "name": "客户线索挖掘",
  "status": "interrupted",
  "progress": {
    "phase": "fetch",
    "seeds_processed": 20,
    "total_seeds": 20,
    "fetched_domains": 35,
    "total_domains": 120,
    "interrupted": true
  },
  "result": null,
  "error": null,
  "ref_type": "crawl_job",
  "ref_id": 17,
  "created_at": "2026-10-20T02:00:00Z",
  "started_at": "2026-10-20T02:00:01Z",
  "finished_at": "2026-10-20T02:21:00Z",
  "can_pause": true,
  "rerunnable": true,
  "checkpoint_resumable": true
}
```

---

## 2. `POST /api/v1/jobs/{job_id}/continue`

从断点继续一个已中断或因运行异常失败、且仍有未完成工作的挖掘任务。

### 请求

- 无请求体。
- 路径参数 `job_id`：通用任务台账 ID（不是 `crawl_job.id`）。

### 成功响应

`202 Accepted`

```json
{
  "job_id": 42,
  "crawl_job_id": 17
}
```

- `job_id` 与请求路径一致；**不创建新任务**。
- `crawl_job_id` 为原挖掘明细 ID；**不创建新明细**。
- 返回时任务已被置为 `running` 并调度执行；前端可随后订阅 `/jobs/{job_id}/events`。
- 续跑沿用原 `crawl_job.scope`（生效范围快照）与 `config`（配置快照）。
- 续跑开始时的副作用：
  - `Job.finished_at = null`、`Job.error = null`、`Job.result = null`；
  - `CrawlJob.finished_at = null`、`CrawlJob.status = running`；
  - `Job.started_at` 与 `CrawlJob.started_at` 保持首次启动时间；
  - `job.progress` 保留累计值，`resume_count` 递增（如启用），`interrupted` 置 false/移除。

### 错误响应

| HTTP | `code` | 条件 | 建议文案要点 |
| --- | --- | --- | --- |
| 404 | `not_found` | 任务不存在 | "任务不存在" |
| 409 | `not_continuable` | 任务类型不支持断点续跑（本期仅挖掘） | "该任务类型不支持断点继续；请前往相关页面重新发起" |
| 409 | `not_resumable` | 状态不是 `interrupted`/`failed`（如 `completed`/`cancelled`/`running`/`paused`/`queued`） | 已完成："任务已完成，无需继续"；已取消："已取消的任务不提供继续；如需重跑请使用重新运行"；运行中："任务正在运行" |
| 409 | `already_running` | 该 `job_id` 已有活跃执行者（重复点击/并发请求） | "任务已在执行中，请勿重复继续" |
| 409 | `checkpoint_missing` | 原挖掘明细不存在、`scope`/`config` 无法复原、或旧记录无法解析范围 | "原任务的断点信息已丢失，无法继续；请重新发起挖掘" |
| 409 | `search_not_configured` | 仍有待检索种子，但当前没有任何启用的检索渠道 | 沿用原启动错误文案（"请在设置 → 检索渠道中添加并启用…"） |

- 所有错误遵循 `{code, message, details}`。
- **幂等/并发**：同一 `job_id` 的并发 continue 至多一个成功（202）；其余返回 `already_running` 或 `not_resumable`。
- **数据可写**：续跑的状态切换（`Job`/`CrawlJob` → running、清理终态字段、`resume_count` 递增）与调度登记在一次提交内完成；数据库不可写时请求失败，任务保持原终态，不进入"运行中"、不留半途执行者。
- **仅手动**：应用启动、对账、列表/详情读取都不会触发该端点或任何检索/抓取调用。

### 状态转移

```text
interrupted ──continue──▶ running ──▶ completed
     │                        ├──▶ failed ──continue──▶ running
     │                        └──▶ cancelled（用户取消，之后只能 rerun）
failed ──continue──▶ running
completed/cancelled ──continue──▶ 409
```

- 续跑段再次失败/中断后，任务仍为 `failed`/`interrupted`，可再次 continue。
- 用户主动取消续跑段后为 `cancelled`，不再提供 continue；沿用既有 `POST /jobs/{id}/rerun`（新建任务）。

---

## 3. 挖掘任务响应增量（`GET /api/v1/crawl/jobs`、`GET /api/v1/crawl/jobs/{crawl_job_id}`）

### `scope` 结构

```json
{
  "mode": "explicit | all_pending | legacy_pending",
  "seed_ids": [1, 2, 3],
  "requested_seed_ids": [1, 2]
}
```

- `seed_ids` 为启动时固化的生效范围快照；`all_pending` 模式不再是 `null`。
- 旧记录可能缺少 `mode` 且 `seed_ids=null`；客户端应按 `legacy_pending` 兼容展示。
- 前端范围文案：
  - `explicit` → "指定种子 N 条"；
  - `all_pending`/`legacy_pending` → "全部待执行种子（快照 N 条）"。

### 新增 `job` 关联摘要

```json
{
  "job": {
    "id": 42,
    "status": "interrupted",
    "checkpoint_resumable": true,
    "progress": { "phase": "fetch", "fetched_domains": 35, "total_domains": 120 }
  }
}
```

- 任务与明细一一对应（`Job.ref_type='crawl_job'`, `Job.ref_id=crawl_job.id`）；找不到时为 `null`。
- 列表接口批量查询关联任务，避免 N+1。
- `stats` 现在是运行期累计统计（不再只在终态写入）；字段集合见 data-model.md §5。

示例（已中断明细）：

```json
{
  "id": 17,
  "name": "客户线索挖掘",
  "scope": {"mode": "all_pending", "seed_ids": [1, 2, 3], "requested_seed_ids": null},
  "config": {"concurrency": 5, "per_host_delay_s": 1.0, "max_pages_per_site": 6},
  "status": "interrupted",
  "stats": {
    "seeds_processed": 20,
    "domains_found": 120,
    "domains_done": 30,
    "domains_no_contact": 5,
    "contacts_created": 41
  },
  "started_at": "2026-10-20T02:00:01Z",
  "finished_at": "2026-10-20T02:21:00Z",
  "created_at": "2026-10-20T02:00:00Z",
  "job": {
    "id": 42,
    "status": "interrupted",
    "checkpoint_resumable": true,
    "progress": {"phase": "fetch", "fetched_domains": 35, "total_domains": 120}
  }
}
```

---

## 4. 错误与兼容

- 错误码沿用 001 规范；本特性新增 `not_continuable`、`not_resumable`、`already_running`、`checkpoint_missing`（`search_not_configured` 复用既有）。
- API 只增字段；既有 `rerunnable`、`can_pause`、`POST /rerun` 语义不变。
- SSE：无协议变化；续跑后同一 `job_id` 继续发送 `progress/log/done/error`，终态映射沿用 005 契约（`completed→done`，其余终态→`error`）。
- 旧记录：`scope` 缺 `mode`、`seed_ids=null`、`stats` 为空均不报错；续跑走 `legacy_pending` 兼容路径。
