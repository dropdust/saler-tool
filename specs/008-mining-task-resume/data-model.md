# Data Model: 挖掘任务断点续跑

**Feature**: `008-mining-task-resume` | **Date**: 2026-10-20 | **Plan**: [plan.md](plan.md)

本特性**不新增数据库表或列**。以下描述既有实体在断点续跑语义下的字段扩展、状态机、工作集定义与不变量。所有 JSON 字段均为既有列，升级无需迁移。

---

## 1. `Job`（通用任务台账）

| 字段 | 类型 | 断点续跑语义 |
| --- | --- | --- |
| `id` | int PK | 续跑复用同一 ID；不新建 |
| `job_type` | str | 本期仅 `crawl` 具备 `continuable` |
| `name` | str? | 不变 |
| `status` | str | `queued/running/paused/completed/failed/cancelled/interrupted`（沿用 005） |
| `params` | JSON | 不变；挖掘范围以 `crawl_job.scope` 为准 |
| `progress` | JSON | 续跑延续累计值；新增/明确键见 §6 |
| `result` | JSON? | 续跑开始时清空；完成时写入累计结果 |
| `error` | str? | 续跑开始时清空；再次失败时写入新原因 |
| `ref_type` | str? | `crawl_job` |
| `ref_id` | int? | 关联 `CrawlJob.id` |
| `started_at` | datetime? | 首次启动时间；续跑**保留**，不重置 |
| `finished_at` | datetime? | 中断时已写入；续跑开始时清空，终态再写 |
| `created_at`/`updated_at` | datetime | 不变 |
| `checkpoint_resumable` | 派生字段（不落库） | `continuable && status ∈ {interrupted, failed}` |

### 1.1 `Job.status` 状态机（含续跑）

```text
queued ──start──▶ running ──pause──▶ paused ──resume──▶ running
                    │                                      │
                    ├──▶ completed                          │
                    ├──▶ failed ◀────────────────────────────┘
                    └──▶ cancelled

(进程退出时非终态) ──启动对账──▶ interrupted
interrupted ──continue──▶ running
failed      ──continue──▶ running
completed   ──continue──▶ （禁止）
cancelled   ──continue──▶ （禁止，沿用 rerun 新建任务）
```

- `continue` 只允许 `interrupted`/`failed`；`completed`/`cancelled` 明确拒绝。
- 续跑开始：`finished_at = NULL`、`error = NULL`、`result = NULL`；`started_at` 保持不变。
- 续跑结束：按实际结果写 `completed`/`failed`/`cancelled` 与 `finished_at`。
- `paused` 只在一次运行段内有效，不跨进程保留；重启对账将其收口为 `interrupted`（沿用 005）。

---

## 2. `CrawlJob`（挖掘领域明细）

| 字段 | 类型 | 断点续跑语义 |
| --- | --- | --- |
| `id` | int PK | 续跑复用同一 ID；不新建 |
| `name` | str? | 不变 |
| `scope` | JSON | **新增快照结构**，见 §2.1 |
| `config` | JSON | 启动时的配置快照；续跑沿用，不重新读取用户当前设置 |
| `status` | str | 与 `Job.status` 同源推进；仅 `interrupted`/`failed` 可 continue |
| `stats` | JSON | **运行期累计统计**，按单元原子更新；终态即最终统计，见 §5 |
| `started_at` | datetime? | 首次启动时间；续跑保留 |
| `finished_at` | datetime? | 中断时写入；续跑开始清空，终态再写 |
| `created_at`/`updated_at` | datetime | 不变 |

### 2.1 `scope` 结构

```json
{
  "mode": "explicit | all_pending | legacy_pending",
  "seed_ids": [1, 2, 3],
  "requested_seed_ids": [1, 2] 
}
```

- `mode`：
  - `explicit`：用户指定种子；`requested_seed_ids` 保留原始请求，`seed_ids` 为去重排序后的生效列表。
  - `all_pending`：启动时 approved 且 pending 的种子快照；`requested_seed_ids = null`。
  - `legacy_pending`：旧版本记录（`seed_ids` 为 null）在首次续跑时解析的快照；范围可能与原运行不完全一致，UI/契约标注为兼容路径。
- `seed_ids`：**生效范围快照**。一旦写入，不因种子后续状态变化而改写；续跑、重跑、工作集计算均以此为准。
- 空数组：允许（启动时无待执行种子），任务会立即完成；续跑没有可执行工作。
- 旧行缺少 `mode`：按 `legacy_pending` 处理。

### 2.2 `CrawlJob.status` 状态机

与 `Job` 同构：

```text
queued ──▶ running ──▶ completed
              ├──▶ failed ──continue──▶ running
              └──▶ cancelled
(进程退出) ──▶ interrupted ──continue──▶ running
```

- 明细终态必须与关联 `Job` 终态一致（FR-014）。
- 启动对账若发现明细已终态而任务仍非终态，把任务镜像为明细终态，而不是标记中断（见 §8）。

---

## 3. `Seed`（检索工作单元）

| 字段 | 类型 | 断点语义 |
| --- | --- | --- |
| `id` | int PK | 范围快照元素 |
| `query` | str unique | 检索词 |
| `status` | str | `pending/running/done/invalid` |
| `review_status` | str | 仅 `approved` 参与挖掘 |
| `last_run_at` | datetime? | 完成检索时写入；续跑可用于核对未重复检索 |
| `note` | str? | 检索失败原因 |
| `n_candidates`/`n_contacts` | int | 产量统计；任务结束后重算 |

### 3.1 状态与续跑

- `running` 是**瞬态标记**：进程启动后不存在真实执行者，启动对账统一复位为 `pending`（FR-010）。
- `done`：检索已完成，续跑**不得**再次检索（FR-003）。
- `invalid`：跳过，不计入 `total_seeds`。
- 检索集合（初始与续跑一致）：`scope.seed_ids` 中仍存在、`review_status='approved'`、`status ∈ {pending, running}` 的种子，按 `id` 升序。
- `total_seeds`：范围内存在、approved、非 invalid 的种子数量；种子被删除或变 invalid 后，续跑会重算总量（进度可收敛到 100%）。
- 单条种子的原子单元：搜索调用在事务外；事务内写域名/命中 + `seed.status='done'` + `stats` 增量。

---

## 4. `Domain` 与 `DomainSeedHit`（抓取工作单元与归属）

### 4.1 `Domain` 状态

| 状态 | 含义 | 续跑处理 |
| --- | --- | --- |
| `pending` | 未抓取或抓取中断（无独立 running 标记） | 继续抓取 |
| `done` | 抓取完成且有联系方式 | 跳过 |
| `no_contact` | 抓取完成但无联系方式 | 跳过 |
| `failed` | 重试耗尽 | 跳过 |

- `attempts`：每次失败递增；未达 `max_attempts` 保持 `pending`，达上限转 `failed`。
- `is_excluded=true`：不参与工作集。
- 终态判据：`done`/`no_contact`/`failed`。
- 中断瞬间正在抓取的域名仍是 `pending`，续跑至多重抓一次（FR-003/SC-002）。

### 4.2 任务工作集

```text
work_set(job) =
  { d | ∃h ∈ domain_seed_hit: h.domain_id = d.id ∧ h.seed_id ∈ job.scope.seed_ids }
  ∪ { d | d.first_job_id = job_id }
  减去 d.is_excluded = true
```

- 用种子范围而非 `domain_seed_hit.job_id`：命中行按 `(domain_id, seed_id)` 唯一，跨任务复用时不会记录当前任务 ID（见 research R4）。
- `first_job_id = job_id` 是兜底：域名已创建但命中行尚未写入时进程中断，仍归本任务。
- 抓取执行集：`work_set` 中 `status='pending'` 的域名，按 `id` 升序。
- `total_domains`：`work_set` 全量（含终态，排除 excluded）。
- `fetched_domains`：`work_set` 中终态域名数量（累计）。
- 查询实现按 500 个种子 ID 分块，避免 SQLite 变量上限；`domain_seed_hit.seed_id` 已有索引。

### 4.3 `DomainSeedHit`

- 唯一约束 `(domain_id, seed_id)`；`job_id` 记录首次命中任务，**不作为续跑归属依据**。
- 搜索阶段的单元事务内创建/复用；续跑重试期间可能再次命中，唯一约束保证幂等。

---

## 5. `CrawlJob.stats` 累计统计

运行期与终态使用同一结构；每个单元事务原子更新，续跑沿用并累加：

```json
{
  "seeds_processed": 0,
  "search_failures": 0,
  "domains_found": 0,
  "domains_duplicate": 0,
  "domains_done": 0,
  "domains_no_contact": 0,
  "domains_failed": 0,
  "domains_retry": 0,
  "pages_fetched": 0,
  "companies_created": 0,
  "contacts_created": 0
}
```

- 语义与现有 `CrawlEngine._Report` 一致；新增键只增不减。
- 单元提交规则：
  - 种子完成：`seeds_processed+1`，并累加该种子检索产生的 `domains_found`/`domains_duplicate`。
  - 种子检索失败：`search_failures+1`，种子回 `pending`。
  - 域名完成：`pages_fetched`、`domains_done/no_contact`、`companies_created`、`contacts_created` 对应累加。
  - 域名失败：`domains_retry` 或 `domains_failed` 累加（达上限时）。
- 续跑初始化：从 `stats` 读取；旧记录 stats 为空时从 0 起算（可推导的种子/域名计数用于展示，见 §8）。
- 终态 `result` 与 `stats` 同值（沿用现有 `mark_crawl_detail(..., stats=result)` 语义，但 result 来自累计值）。

---

## 6. `Job.progress` 断点摘要

续跑相关键（与既有键合并，不删除）：

```json
{
  "phase": "search | fetch | done",
  "seeds_processed": 5,
  "total_seeds": 20,
  "fetched_domains": 30,
  "total_domains": 120,
  "resume_count": 1,
  "interrupted": true
}
```

- `phase`：最后进入的阶段；续跑开始时按“是否还有待检索种子”设为 `search` 或 `fetch`。
- `seeds_processed`/`total_seeds`：累计已完成检索种子 / 范围内有效种子。
- `fetched_domains`/`total_domains`：累计终态域名 / 工作集全量。
- `resume_count`：续跑次数（诊断用，可选）。
- `interrupted`：启动对账为中断任务写入；续跑开始后清除或置 false。
- 进度事件与 `job.progress` 同源；SSE 订阅者续跑后继续收到同一 `job_id` 的进度。

---

## 7. 断点不变量

1. **原子性**：每个工作单元的单元状态与 `crawl_job.stats` 增量在同一事务提交；网络 I/O 不在事务内。
2. **不重复**：`seed.status='done'` 不再检索；`domain.status ∈ {done,no_contact,failed}` 不再抓取。
3. **不遗漏**：启动后不存在 `seed.status='running'`；中断瞬间的 `pending` 种子/域名会进入续跑执行集。
4. **范围隔离**：抓取只处理工作集；不触碰其它任务的 pending 种子/域名，不把其它任务成果计入本任务。
5. **状态一致**：`Job.status` 与 `CrawlJob.status` 在静息态一致；启动对账按明细终态镜像任务。
6. **统计单计**：每个完成单元只累加一次；中断单元在重试成功时才累加。
7. **同一记录**：任意次中断/继续后仍只有一条 `Job` 与一条 `CrawlJob`。
8. **手动触发**：启动对账与其它自动流程不产生检索/抓取调用。

---

## 8. 启动对账规则（扩展 005-T246）

对每个非终态 `Job`：

1. 复位遗留种子：所有 `seed.status='running'` → `pending`（启动时无真实执行者）。
2. 若 `ref_type='crawl_job'` 且关联 `CrawlJob` 已是终态：
   - 把 `Job.status` 镜像为明细终态；`finished_at` 取明细 `finished_at`（缺失则当前时间）；
   - 用明细 `stats` 补齐 `Job.result`，`progress.phase='done'`；
   - 不标记 `interrupted`，不允许无意义续跑。
3. 否则：`Job` → `interrupted`，`finished_at=now`；关联明细若非终态 → `interrupted`。
4. 对中断的 crawl 任务重算摘要并写入 `progress`：
   - `total_seeds`/`seeds_processed` 由范围快照与种子状态计算；
   - `total_domains`/`fetched_domains` 由工作集与域名状态计算；
   - `phase = 'fetch'`（无待检索种子）否则 `'search'`；
   - `interrupted = true`。
5. 幂等：再次执行不改变已收口状态与首次 `finished_at`；终态一律不动。

返回报告扩展为 `{jobs, crawl_jobs, seeds_reset, jobs_mirrored}`（既有键保留）。

---

## 9. 兼容与升级

- **无迁移**：不新增表/列；旧库直接可用。
- 旧 `scope.seed_ids=null`：首次续跑解析当前 approved+pending 种子，写 `mode='legacy_pending'`；契约与 UI 标注兼容路径。
- 旧 `stats` 为空：续跑从 0 起算；中断摘要可从 DB 推导种子/域名计数，`contacts_created` 无法回推，UI 以“本次续跑起”表述。
- API 仅增字段：`checkpoint_resumable`、`crawl_job.job`、`scope.mode`；既有客户端忽略新增字段即可。
- 已完成/已取消任务的“重新运行”行为保持不变。
