# Phase 0 Research: 挖掘任务断点续跑

**Feature**: `008-mining-task-resume` | **Date**: 2026-10-20 | **Plan**: [plan.md](plan.md)

本文件记录实现前必须收敛的技术决策。结论均已落到 [plan.md](plan.md) 与 [data-model.md](data-model.md)。

---

## R1. "继续"复用同一任务记录，而不是新建任务

**Decision**: `POST /jobs/{id}/continue` 复用原 `Job.id` 与原 `CrawlJob.id`，把状态从 `interrupted`/`failed` 切回 `running`，保留累计统计、进度、创建时间与原有订阅/通知语义；不创建新任务、不创建新挖掘明细。

**Rationale**:
- 规格 FR-002 明确"继续 MUST 恢复同一条任务记录"；用户的心智模型是"接着跑"，不是"再开一条"。
- 现有"重新运行"会新建 `Job` + `CrawlJob`，导致任务中心出现两条记录、统计分散、终态通知重复；对"断点继续"不适用。
- 复用同一 `job_id` 让 SSE 订阅、任务中心卡片、结果摘要、终态通知无需额外映射。

**Alternatives considered**:
- **新建任务并复制断点**：记录重复、旧任务永远停在"已中断"、通知/订阅需要重定向；用户需要区分两条记录，体验差。
- **把 `rerun` 语义改成续跑**：会破坏现有"重新运行"对取消/无断点任务的语义与契约，且非挖掘类型也共用该端点。
- **启动时自动续跑**：违反宪法"对外调用必须由用户主动触发"与现有用户手册"不会偷偷继续"，并可能产生意外检索费用。

---

## R2. 断点存储复用既有表与 JSON 字段，不新增表/列

**Decision**:
- 单元级状态：`seed.status`（pending/running/done/invalid）、`domain.status`（pending/done/no_contact/failed）、`domain.attempts`。
- 累计统计：写入 `crawl_job.stats`（JSON），运行期按单元原子更新，终态即最终统计。
- 生效范围快照：写入 `crawl_job.scope`（JSON），结构见 data-model.md。
- 任务进度：沿用 `job.progress`（JSON），补充累计计数与阶段。

**Rationale**:
- 现有引擎已把 `seed.status`/`domain.status` 当作断点（`crawl_engine.py` 文件头注释），扩展成本最低。
- 不引入 Alembic 迁移，避免升级风险；`scope`/`stats`/`progress` 已是 JSON 列，可容纳新增键。
- 单用户桌面场景数据量小，JSON 读写与短事务足够。

**Alternatives considered**:
- **新增 `crawl_checkpoint`/`crawl_job_seed` 表**：需要迁移、外键与更多写入；当前范围规模不需要。若未来单任务种子数达到数千且 IN 查询成为瓶颈，再评估关联表。
- **独立 checkpoint 文件**：与数据库事务不一致，崩溃时可能产生状态与统计分离；不予考虑。
- **只在终态写 stats**：中断时无累计统计，无法满足"统计延续"与断点摘要；必须运行期写。

---

## R3. 启动时固化生效种子范围快照

**Decision**: 创建挖掘任务时解析出生效种子 ID 列表并写入 `crawl_job.scope`：
- 显式选择：`{mode: "explicit", seed_ids: [...], requested_seed_ids: [...]}`；
- 全部待执行：`{mode: "all_pending", seed_ids: [当时 approved+pending 的 ID 快照]}`；
- 旧记录 `seed_ids` 为 `null`：续跑时一次性解析当前 approved+pending 种子，写入 `{mode: "legacy_pending", seed_ids: [...]}` 并提示为兼容路径。

**Rationale**:
- 若"全部待执行"不落快照，重启后无法知道原任务范围；`Seed.status` 已被改成 done/running，重新解析会得到不同集合，可能漏掉中断瞬间的种子或纳入新种子。
- 范围快照使"已完成/剩余"、检索跳过与抓取工作集都有确定依据。
- 快照同时为"重新运行"提供更精确的原范围（避免重跑时包含后来新增的种子）。

**Alternatives considered**:
- **续跑时按当前 `Seed.status == pending` 重新解析**：会包含中断后新增的种子、漏掉状态为 running 的中断种子（若未修复），范围不可复现。
- **保存到 `job.params`**：参数可能被其它类型复用，语义混杂；`crawl_job.scope` 是挖掘领域的自然位置。
- **新增关联表**：见 R2。

---

## R4. 抓取工作集按任务种子范围限定

**Decision**: 抓取阶段只处理"本任务范围种子命中的域名"：
- `domain_seed_hit.seed_id ∈ scope.seed_ids` 的域名；
- 并集 `domain.first_job_id = job_id`（兜底：域名已创建但命中行尚未写入时中断）；
- 排除 `domain.is_excluded`；只取 `status == 'pending'` 执行。
初始运行与续跑使用同一工作集定义。种子 ID 查询按 500 个分块。

**Rationale**:
- 现有 `_run_fetch_phase` 处理**全局所有 pending 域名**，会替其它任务执行工作、把其它任务成果计入本任务，违反规格 FR-021/SC-007。
- `domain_seed_hit.job_id` 不能作为本任务归属依据：命中行按 `(domain_id, seed_id)` 唯一，若同一域名+种子在更早任务已命中，本任务不会写入自己的 `job_id`。
- 用种子范围而不是 job_id 归属，既覆盖历史命中，也保持"同一种子下的待抓域名"属于当前任务的直觉。

**Alternatives considered**:
- **`domain_seed_hit.job_id == job_id`**：会漏掉跨任务复用的域名，续跑不完整。
- **保留全局 pending 清扫**：初始与续跑工作集不一致，且无法保证范围隔离；续跑可能漏掉初始运行会处理的全局 pending 域名。
- **新增 `domain_job` 归属表**：需要迁移；当前通过 `(seed_id)` + `first_job_id` 已足够。

---

## R5. 每个工作单元原子提交"单元状态 + 累计统计"

**Decision**:
- 检索阶段：以**一条种子**为单元。搜索调用（外部 I/O）在事务外；成功后在一个事务内完成：创建/复用域名与命中、标记种子 `done`、累加 `crawl_job.stats`、提交。失败则在事务内标记种子 `pending` + note + `search_failures`。
- 抓取阶段：以**一个域名**为单元。抓取调用（外部 I/O）在事务外；成功后在一个事务内完成：域名状态/`last_crawled_at`/`attempts`、公司/联系方式 upsert、累加统计、提交。失败同样在一个事务内更新重试/失败状态与统计。
- 并发抓取 worker 的"短事务"用 `asyncio.Lock` 串行化（网络抓取仍并发），避免两个事务同时读改写 `crawl_job.stats` 造成丢失更新。

**Rationale**:
- 中断最多丢失当前一个单元；已完成单元的状态与统计同事务落盘，续跑不会重复计数。
- 若统计在单元事务之外单独更新，崩溃窗口会造成"域名已完成但统计少计"或"统计已计但域名未完成"的不一致，无法满足 SC-004 的统计一致。
- SQLite 单写者 + 短事务 + WAL，串行化短事务对吞吐影响很小。

**Alternatives considered**:
- **统计单独事务/定时批量写**：崩溃丢计数；批量写还会扩大丢失窗口。
- **SQLite 原子 JSON 更新（json_set）**：仍需读改写多个键，复杂度高且不便维护；锁更直接。
- **抓取并发降为 1**：牺牲吞吐，不必要。

---

## R6. 续跑 API 与任务目录：通用端点 + 域内 starter

**Decision**:
- 新增 `POST /api/v1/jobs/{job_id}/continue`，无请求体；返回 `202 {job_id, crawl_job_id}`。
- `JobTypeMeta` 增加 `continuable: bool`（本期仅 `crawl=True`）；新增 `register_resumer` / `get_resumer` 注册表，由 `api/routes/crawl.py` 在 import 时注册。
- `job_to_dict` 增加 `checkpoint_resumable`（目录能力 + 状态 ∈ {interrupted, failed}）。
- 守卫错误码：`not_continuable`、`not_resumable`、`already_running`、`checkpoint_missing`、`search_not_configured`。

**Rationale**:
- 任务中心以 `Job.id` 为操作对象；通用端点让前端与其它任务类型复用同一入口。
- 与既有 `register_starter`（重跑）模式对称，目录测试可断言"声明 ↔ 注册"双向一致，防止漂移。
- 将挖掘装配逻辑留在 `crawl.py`，`jobs.py` 只做通用守卫与分发，符合现有分层。

**Alternatives considered**:
- **重载 `/rerun`**：语义冲突（新建 vs 续跑），且取消任务的"重新运行"必须保留。
- **`POST /crawl/jobs/{id}/continue`**：需要由明细反查任务、重复实现守卫；任务中心的按钮拿不到 crawl_job id 时无法调用。
- **仅用 `rerunnable` 字段驱动**：无法区分"新建重跑"与"继续同一任务"。

---

## R7. 启动对账自愈：修复处理中标记 + 终态镜像 + 断点摘要

**Decision**: 扩展 `reconcile_interrupted_jobs`：
1. 启动时把所有 `seed.status == 'running'` 复位为 `pending`（进程启动后不存在真实执行者）。
2. 对每个非终态 `Job`：
   - 若 `ref_type='crawl_job'` 且关联明细已是终态（completed/failed/cancelled），把 `Job` 镜像为同一终态（修复"明细已 completed、台账还没来得及写"的退出竞态）；
   - 否则 `Job` 与明细同置 `interrupted`，写 `finished_at`。
3. 对中断的 crawl 任务，从范围/种子/域名状态重算并写入 `job.progress`：`phase`、`seeds_processed/total_seeds`、`fetched_domains/total_domains`、`interrupted=true`。
4. 幂等；终态一律不改写；返回新增计数 `seeds_reset`、`jobs_mirrored`。

**Rationale**:
- 规格 FR-010 要求不得有种子永久卡在处理中；当前对账只看 Job/CrawlJob，未处理 `seed.status='running'`。
- 终态镜像消除"任务实际已完成却显示已中断并可继续"的荒谬状态。
- 重算摘要让用户在重启后看到准确的阶段与剩余量，而不是最后一次进度事件的陈旧快照。

**Alternatives considered**:
- **续跑时再修复 running 种子**：任务中心在续跑前仍显示不准确；且其它读取路径可能误判。
- **只复位关联任务的种子**：种子表没有 job_id 归属；进程启动时所有 running 种子都必然是遗留状态。
- **不镜像终态**：完成竞态下用户会看到"已中断"，点击继续后瞬间完成，体验与语义都差。

---

## R8. 进度语义：phase-first 与累计计数

**Decision**:
- `job.progress` 写入：`phase`（search/fetch/done）、`seeds_processed`/`total_seeds`、`fetched_domains`/`total_domains`、`resume_count`（可选）。
- 前端 `progressView` 改为 phase-first：`phase === 'fetch'` 时优先展示抓取进度；否则按检索进度。
- 中断/失败任务在任务中心与挖掘页展示断点摘要：阶段、已完成、剩余（由 progress 字段派生）。
- `total_seeds` = 范围内存在、已采纳且非 invalid 的种子数；`total_domains` = 工作集全量（含已终态，排除 excluded）。

**Rationale**:
- 现有 `progressView` 先判断 `total_seeds`，导致抓取阶段仍显示检索进度（50%），续跑时用户会误以为没有进展。
- 累计计数让续跑从"5/10"接着显示，而不是从 0 开始。
- 阶段+剩余量满足规格 FR-011 与 SC-008 的可理解性。

**Alternatives considered**:
- **新增独立 checkpoint 端点/字段**：当前 progress 已持久化并经 SSE 推送，增加端点属重复。
- **仅显示百分比**：中断任务无法表达"停在哪个阶段、还剩多少"。

---

## R9. 仅手动继续；前置条件按剩余阶段校验

**Decision**:
- 启动只对账与展示，绝不自动发起检索/抓取；只有 `POST /jobs/{id}/continue` 触发执行。
- 续跑前校验：
  - 仍有待检索种子 → 必须存在启用的检索渠道，否则 409 `search_not_configured`；
  - 仅剩抓取（所有种子已 done）→ 不要求检索渠道，直接用原配置构造抓取器；
  - 任务明细/范围/config 可复原；否则 409 `checkpoint_missing`。

**Rationale**:
- 宪法与用户手册均要求外部调用由用户主动触发；自动续跑可能产生费用与不可控行为。
- 检索渠道可能在中断期间被删除/停用；若只剩余抓取，强行要求渠道会阻止本可完成的续跑。

**Alternatives considered**:
- **启动自动续跑**：违反原则，且用户可能不想继续。
- **一律要求检索渠道**：对仅剩抓取的任务过度严格。

---

## R10. 兼容策略：增量字段与 legacy 记录

**Decision**:
- API 只增字段（`checkpoint_resumable`、`crawl_job.job`、`scope.mode`），现有字段语义不变。
- 旧 `crawl_job.scope.seed_ids = null`：续跑时解析当前 approved+pending 种子并落快照，标记 `mode='legacy_pending'`；UI 与契约注明"兼容路径，范围可能不完全等同原运行"。
- 旧 `crawl_job.stats` 为空：中断摘要从 DB 推导种子/域名计数；累计统计从 0 起算（`contacts_created` 无法精确回推，UI 以"本次续跑起"标注）。
- 已完成/已取消任务行为不变；"重新运行"继续按新建任务处理。

**Rationale**:
- 升级不能破坏现有任务列表、SSE、重跑与前端；旧中断任务即使无法完美续跑，也应给出明确路径。
- 无源数据可回填旧任务的实际范围与统计，强行补齐会制造错误数据。

**Alternatives considered**:
- **拒绝旧记录续跑**：用户升级后无法处理历史中断任务；体验差。
- **数据库迁移回填**：无来源数据，不可行。

---

## R11. 中断测试策略：确定性模拟 + 真机强杀

**Decision**:
- 单元/集成测试用可控的"中断点"模拟：在假检索/假抓取器中抛出异常或让 `JobContext.checkpoint` 触发取消，保留数据库状态后调用 `reconcile_interrupted_jobs`，再发起续跑；断言已完成单元未重复、统计连续、最终完成。
- 契约测试覆盖 continue 的全部守卫与状态转移。
- 真机 quickstart 用"运行中杀进程 → 重启同一数据目录 → 点击继续"验证真实进程边界。
- 测试不依赖外网：假 Provider + 临时 SQLite。

**Rationale**:
- 真杀进程的自动化测试在 pytest 内不稳定；确定性模拟能覆盖同样的数据库中间态。
- 真机验收覆盖进程退出、SSE 重连与 UI 入口等模拟难以覆盖的路径。

**Alternatives considered**:
- **只做进程级测试**：慢、易碎、难以断言中间状态。
- **只做 mock**：可能漏掉真实装配（路由、对账、前端）问题。

---

## Open Questions

无。所有 Technical Context 项已由现有代码与规格确定，无需 `NEEDS CLARIFICATION`。
