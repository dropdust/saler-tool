---
description: "Task list for 挖掘任务断点续跑"
---

# Tasks: 挖掘任务断点续跑

**Input**: Design documents from `/specs/008-mining-task-resume/`

**Prerequisites**: [plan.md](plan.md)（required）, [spec.md](spec.md)（required）, [research.md](research.md), [data-model.md](data-model.md), [contracts/checkpoint-resume-contract.md](contracts/checkpoint-resume-contract.md), [quickstart.md](quickstart.md), `.specify/memory/constitution.md`

**Tests**: 必含——项目宪法第 I 条（测试驱动开发，不可协商）要求先写可失败的测试再实现。标注"红→绿"的任务严格先失败后实现；纯类型/文档类任务注明"书写即绿"。测试全部离线可跑（pytest + vitest；假检索/假抓取器、临时 SQLite），真机验证见 quickstart V1~V6。

**Organization**: 任务按用户故事分组（US1 从断点继续同一任务 / US2 状态真实与断点精度 / US3 可见性与一键继续 / US4 失败与异常路径）。US1 是 MVP；US2 依赖 US1 的续跑骨架；US3/US4 依赖 US1，可与 US2 并行（注意共享文件顺序）。

## Format: `[ID] [P?] [Story] Description`

- **[P]**: 可并行（不同文件、无未完成依赖）
- **[Story]**: 所属用户故事（US1–US4）；Setup/Foundational/Polish 不带标签
- 每个任务包含确切文件路径
- 任务编号自 **T322** 起（延续 007 的 T321 收尾，避免提交信息任务 ID 冲突）

## Path Conventions

- 后端：`backend/src/saler/`、后端测试：`backend/tests/`
- 前端：`frontend/src/`、前端测试：`frontend/tests/`
- 本特性**零新增依赖、无数据库迁移、无打包面变化**（复用 `crawl_job.scope/stats`、`job.progress` 等 JSON 列）

---

## Phase 1: Setup (Shared Infrastructure)

**Purpose**: 基线核对、规格工件入库、共享测试夹具

- [X] T322 基线核对与规格工件入库：在 `backend/` 运行 `uv run pytest -q` 与 `uv run ruff check src tests`，在 `frontend/` 运行 `pnpm test` 与 `pnpm lint`，记录基线；将 `specs/008-mining-task-resume/` 全部工件（spec/plan/research/data-model/contracts/quickstart/tasks/checklists）提交；隔离 `.agents/`、`agent_space/`、`chanzi.png`、`docs/commercialization.md` 等无关未跟踪文件，禁止 `git add -A`
- [X] T323 [P] 共享测试夹具：新建 `backend/tests/fixtures/crawl_resume.py`——`make_seeds(db, n)`、`make_harvest_domains(db, seed, n)`、`interrupt_crawl(session_factory, job_id, crawl_job_id, *, phase)`（把 Job/CrawlJob 置 interrupted、把中断种子置 running）、`scope_ids(detail)`；供 `backend/tests/unit/test_crawl_checkpoint.py`、`backend/tests/integration/test_crawl_resume_flow.py` 复用（书写即绿）

---

## Phase 2: Foundational (Blocking Prerequisites)

**Purpose**: 全部用户故事共同依赖的断点基座——能力目录/序列化、断点 store、前端契约类型

**⚠️ CRITICAL**: 本阶段完成前，任何用户故事不得开始

- [X] T324 [P] 能力目录与序列化（红→绿）：`backend/src/saler/jobs/catalog.py` 的 `JobTypeMeta` 增 `continuable`（仅 `crawl=True`），新增 `register_resumer(job_type, starter)` / `get_resumer(job_type)` 注册表；`backend/src/saler/api/serializers.py` 的 `job_to_dict` 增 `checkpoint_resumable`（`continuable && status ∈ {interrupted, failed}`）；扩展 `backend/tests/unit/test_jobs_catalog.py`（声明集合、注册表往返、字段派生）与 `backend/tests/contract/test_jobs_api.py`（列表/详情/SSE 快照含字段）；声明↔真实 resumer 注册的双向一致断言在 T329 注册后补齐 → **红→绿**（FR-001/015、契约 §1）
- [X] T325 [P] 断点 store 与范围快照基础（红→绿）：新建 `backend/src/saler/core/leads/crawl_checkpoint.py`——`CrawlCheckpointStore`：读取/合并 `crawl_job.stats`、读取 `scope`、按 500 个种子 ID 分块计算域名工作集（`domain_seed_hit.seed_id ∈ scope` ∪ `domain.first_job_id = job_id`，排除 `is_excluded`）、计算待检索种子/终态域名/阶段摘要；`resolve_scope_seed_ids(db, requested)` 固化显式或全部待执行快照；`record_seed_result` / `record_domain_result` 在调用方 session 内更新单元状态与 stats；`backend/src/saler/core/leads/domain_service.py` 的 `get_or_create_domain` 增 `commit: bool = True`（搜索阶段单元事务传 False）；新建 `backend/tests/unit/test_crawl_checkpoint.py`（分块/并集/排除/统计合并/不提交路径）→ **红→绿**（FR-003/004/008/009/021、data-model §2/4/5）
- [X] T326 [P] 前端契约类型（书写即绿）：`frontend/src/api/types.ts`——`JobPayload` 增 `checkpoint_resumable: boolean`；`CrawlJobRow.scope` 增 `mode?: 'explicit' | 'all_pending' | 'legacy_pending'`；`CrawlJobRow` 增 `job?: { id: number; status: string; checkpoint_resumable: boolean; progress: Record<string, unknown> } | null`；在 `frontend/tests/job-center-store.test.ts` 的测试夹具中引用新字段，锁定编译期约束（契约 §1/§3）

**Checkpoint**: 基座就绪——能力字段、断点 store、范围快照、前端类型完成，用户故事可开始

---

## Phase 3: User Story 1 - 从断点继续同一个挖掘任务 (Priority: P1) 🎯 MVP

**Goal**: 中断任务点击「继续」后复用同一 `Job`/`CrawlJob`，只执行未完成种子检索与域名抓取，累计统计延续；提供后端端点与最小前端入口

**Independent Test**: 假检索/假抓取下构造中断态 → `POST /jobs/{id}/continue` → 同一任务 ID 完成；已完成种子检索 0 次、已完成域名抓取 0 次、`stats` 累计正确；前端任务中心可见「继续」并恢复进度（quickstart V1、V2 抓取路径）

### Tests for User Story 1 ⚠️（先写，确认失败）

- [X] T327 [US1] 检索阶段范围化与累计统计（红→绿，依赖 T325）：`backend/src/saler/core/leads/crawl_engine.py`——`run` 接收 `scope_seed_ids` / `crawl_job_id` / `checkpoint_store` / `initial_stats` / 可选 `search`；检索集合=范围内 `review_status='approved'` 且 `status ∈ {pending, running}`（跳过 `done`/`invalid`）；每种子一个事务：域名/命中（`get_or_create_domain(commit=False)`）+ 种子 `done`/`last_run_at` + stats 增量；`ProviderError` 在事务内标记 `pending` + note + `search_failures`；`total_seeds`/`seeds_processed` 由快照与累计值写入 progress；扩展 `backend/tests/unit/test_crawl_engine.py`（done 不重搜、running 可拾取、范围外不处理、统计累计、检索失败保留 pending）→ **红→绿**（FR-003/004/005/009/011）
- [X] T328 [US1] 抓取阶段工作集与原子统计（红→绿，依赖 T327）：`backend/src/saler/core/leads/crawl_engine.py`——`_run_fetch_phase` 改为 `checkpoint_store.pending_domain_ids()`（不再全库 pending）；`total_domains`=工作集全量（含已终态）、`fetched_domains`=终态累计；每域名网络 I/O 在事务外，事务内更新 domain/company/contact + stats 并提交；并发 worker 的提交用 `asyncio.Lock` 串行化；终态域名不重抓；扩展 `backend/tests/unit/test_crawl_engine.py`（范围隔离、终态跳过、并发统计不丢、失败重试/耗尽）→ **红→绿**（FR-003/004/005/009/012/013/021）
- [X] T329 [US1] 启动范围快照与同任务续跑装配（红→绿，依赖 T327/T328）：`backend/src/saler/api/routes/crawl.py`——`start_crawl_job` 启动时把生效种子 ID 快照写入 `CrawlJob.scope`（`explicit` / `all_pending`）；抽出共享 runner（启动/重跑/续跑共用引擎与抓取器构造）；新增 `_continue_crawl` starter：校验 status ∈ {interrupted, failed}、明细存在、无活跃执行者（`backend/src/saler/jobs/engine.py` 增 `is_active(job_id)`）、仅当仍有 pending/running 种子才 `resolve_search_chain`；保留 `started_at`，清空 `finished_at`/`error`/`result`，同步置 Job/CrawlJob 为 running 后 `manager.start(job_id, run_job)`（同一 Job/CrawlJob，不新建）；新建 `backend/tests/integration/test_crawl_resume_flow.py`（直接构造中断态→continue→完成；断言同一 ID、done 种子检索 0 次、done 域名抓取 0 次、统计累计）→ **红→绿**（FR-001~008、契约 §2）
- [X] T330 [US1] `POST /jobs/{id}/continue` 端点与守卫（红→绿，依赖 T324/T329）：`backend/src/saler/api/routes/jobs.py`——无请求体；成功 202 `{job_id, crawl_job_id}`；守卫 404 + 409 `not_continuable` / `not_resumable` / `already_running` / `checkpoint_missing` / `search_not_configured`；重复/并发只成功一次；扩展 `backend/tests/contract/test_jobs_api.py`（成功、各守卫、状态转移、同一 ID）→ **红→绿**（FR-001/007/012/020/022、契约 §2）

### Implementation for User Story 1

- [X] T331 [US1] 前端续跑动作与进度（红→绿，依赖 T326/T330）：`frontend/src/stores/jobCenter.ts`——`continueJob(jobId)` POST 成功后 `register(jobId)` 并同步 active，409 原样提示且不登记；`progressView` 改为 phase-first（`phase === 'fetch'` 时优先展示抓取进度）；`frontend/src/components/common/TaskCenter.vue`——`checkpoint_resumable` 任务渲染基础「继续」按钮（置顶分组留 US3）；扩展 `frontend/tests/job-center-store.test.ts`（continue 成功/409 不登记/重复点击只发一次、phase-first）与 `frontend/tests/task-center.test.ts`（按钮显隐）→ **红→绿**（FR-002/003/015/016）
- [X] T332 [US1] US1 验收（quickstart V1 + V2 抓取路径）：按 [quickstart.md](quickstart.md) §4 执行检索/抓取中断→重启→继续→完成；核对同一任务 ID、已完成种子/域名不重复、`stats` 连续；在 `specs/008-mining-task-resume/quickstart.md` 回填 V1/V2 结论与证据路径（SC-001/002/004）

**Checkpoint**: US1 完成——断点续跑的最小闭环可用，构成 MVP

---

## Phase 4: User Story 2 - 中断状态真实、断点精度可信 (Priority: P2)

**Goal**: 启动自愈遗留处理中标记、终态镜像、准确断点摘要；多次中断后仍能继续且统计不丢不重

**Independent Test**: 在检索/抓取多个时点强杀 5 次并重启；无种子永久停留 running，继续后最多重做中断瞬间一项，任务最终完成、统计与不中断运行一致（quickstart V2/V3）

### Tests for User Story 2 ⚠️（先写，确认失败）

- [X] T333 [P] [US2] 启动对账自愈（红→绿，依赖 T325）：`backend/src/saler/jobs/reconcile.py`——全部 `seed.status='running'` → `'pending'`；非终态 Job 若关联 CrawlJob 已终态则镜像状态/`result`/`finished_at`（`progress.phase='done'`），否则 Job + CrawlJob → `interrupted`；为中断 crawl 重算并写入 progress 摘要（`phase`/`seeds_processed`/`total_seeds`/`fetched_domains`/`total_domains`/`interrupted`）；报告增 `seeds_reset`/`jobs_mirrored`；保持幂等与终态不动；扩展 `backend/tests/unit/test_jobs_reconcile.py`（种子复位、终态镜像、摘要、幂等）→ **红→绿**（FR-010/014、SC-003/008）
- [X] T334 [US2] 断点摘要展示（红→绿，依赖 T331/T333）：`frontend/src/stores/jobCenter.ts` 增 `checkpointSummary(job)`（阶段/已完成/剩余，缺失 progress 时回退）；`frontend/src/components/common/TaskCenter.vue` 对 interrupted/failed 任务展示摘要；扩展 `frontend/tests/job-center-store.test.ts` / `frontend/tests/task-center.test.ts`（检索/抓取两阶段文案、缺失字段回退）→ **红→绿**（FR-011、SC-008）
- [X] T335 [US2] 多次中断与竞态集成（红→绿，依赖 T329/T333）：扩展 `backend/tests/integration/test_crawl_resume_flow.py`——5 次中断/继续循环、遗留 `running` 种子自愈、明细 `completed` 而台账 `running` 的镜像、终态不误标；断言永久卡住/跳过 0、统计不翻倍、记录唯一 → **红→绿**（FR-006/010/014、SC-003/004）

### Implementation for User Story 2

- [X] T336 [US2] US2 验收（quickstart V2/V3）：执行抓取中断继续、连续 5 次强杀；用 sqlite 核对无 `running` 种子、已完成域名 `last_crawled_at` 不变、`crawl_job.stats` 连续；在 `specs/008-mining-task-resume/quickstart.md` 回填 V2/V3（SC-002/003/004）

**Checkpoint**: US2 完成——断点状态真实、精度可信，可承受反复中断

---

## Phase 5: User Story 3 - 中断任务随处可见、可一键继续 (Priority: P3)

**Goal**: 任务中心置顶「可继续」分组（不受 24h/20 条窗口限制）、挖掘页行内继续、续跑终态通知一次、同类任务确认

**Independent Test**: 重启后从任务中心与挖掘页均能一键继续；暂不继续时任务保持可继续；续跑完成只通知一次；同类任务运行时继续有确认（quickstart V4/V5）

### Tests for User Story 3 ⚠️（先写，确认失败）

- [X] T337 [P] [US3] 可继续任务列表（红→绿，依赖 T326）：`frontend/src/stores/jobCenter.ts`——新增 `resumableJobs` 状态；`init()` 额外拉取 `status=interrupted,failed&page_size=100` 并过滤 `checkpoint_resumable`，**不受**既有 24h/20 条窗口限制；`continueJob` 成功后从列表移除并登记 active；扩展 `frontend/tests/job-center-store.test.ts`（窗口外中断仍可见、成功后迁移、非 crawl/不可继续过滤）→ **红→绿**（FR-015/018、SC-008）
- [X] T338 [US3] 任务中心可继续分组与按钮矩阵（红→绿，依赖 T331/T334/T337）：`frontend/src/components/common/TaskCenter.vue`——置顶「可继续」分组并与最近组去重；`checkpoint_resumable` 显示「继续」，`cancelled` 仍「重新运行」，`completed` 无按钮，非可继续的已中断/失败任务给指引文案；扩展 `frontend/tests/task-center.test.ts`（矩阵、分组去重、点击 continue）→ **红→绿**（FR-015/019、SC-008/009）
- [X] T339 [P] [US3] 挖掘页关联任务与行内继续（红→绿，依赖 T324/T330）：`backend/src/saler/api/serializers.py` 的 `crawl_job_to_dict` 增 `job` 摘要；`backend/src/saler/api/routes/crawl.py` 列表/详情批量查关联 Job（`ref_type='crawl_job'`）避免 N+1；扩展 `backend/tests/contract/test_jobs_api.py` 或 `backend/tests/integration/test_us2_crawl_flow.py` 的关联摘要断言；`frontend/src/views/leads/CrawlJobs.vue`——行内「继续」、范围标签按 `scope.mode`、旧任务不在 store 窗口时用 `row.job` 直接 continue/监控；新建 `frontend/tests/crawl-jobs-resume.test.ts`（行内继续、范围文案、窗口外可用）→ **红→绿**（FR-016、契约 §3）
- [X] T340 [US3] 续跑终态通知与同类任务确认（红→绿，依赖 T338）：`frontend/src/stores/jobCenter.ts` 确保续跑完成走既有终态通知一次；`frontend/src/composables/useSameTypeGuard.ts` / `frontend/src/components/common/TaskCenter.vue`——存在同类活跃任务时点击继续先确认，不静默并行；扩展 `frontend/tests/job-center-store.test.ts` / `frontend/tests/task-center.test.ts`（续跑完成通知一次、重复点击不重复、同类确认路径）→ **红→绿**（FR-017/019、SC-010）

### Implementation for User Story 3

- [X] T341 [US3] US3 验收（quickstart V4/V5）：任务中心与挖掘页入口、暂不继续、终态通知一次、无自动续跑、双击只执行一次、范围隔离；在 `specs/008-mining-task-resume/quickstart.md` 回填 V4/V5（SC-005/006/007/008/010）

**Checkpoint**: US3 完成——中断任务可发现、可一键继续、结果有提醒

---

## Phase 6: User Story 4 - 失败任务与异常路径也有明确出路 (Priority: P4)

**Goal**: 失败但仍有未完成工作的任务可继续；legacy 范围、仅剩抓取、渠道失效、种子删除、明细丢失、续跑再次中断均有明确原因与出路

**Independent Test**: 构造失败续跑、渠道缺失（仅检索/仅抓取）、删除种子、明细丢失、二次中断五类场景，核对继续入口、409 原因与后续路径（quickstart V6）

### Tests for User Story 4 ⚠️（先写，确认失败）

- [X] T342 [US4] 失败任务、legacy 范围与前置条件矩阵（红→绿，依赖 T330/T333）：`backend/src/saler/api/routes/crawl.py` / `backend/src/saler/api/routes/jobs.py`——`failed` 且仍有未完成工作的任务可继续；`scope.seed_ids=null` 走 `legacy_pending` 解析并落快照；仅剩抓取不要求检索渠道；`completed`/`cancelled`/`not_continuable`/`checkpoint_missing` 返回明确 409；扩展 `backend/tests/contract/test_jobs_api.py` 与 `backend/tests/integration/test_crawl_resume_flow.py`（失败续跑、legacy、仅抓取、各守卫）→ **红→绿**（FR-007/020/022/024、契约 §2）
- [X] T343 [P] [US4] 异常范围与再次中断（红→绿，依赖 T327/T328）：`backend/src/saler/core/leads/crawl_engine.py`——范围内种子被删除/变 invalid 时安全跳过并计入总进度；无剩余工作时立即完成；续跑再次异常/中断仍保留可继续终态与累计；扩展 `backend/tests/unit/test_crawl_engine.py` 与 `backend/tests/integration/test_crawl_resume_flow.py`（删除种子、无剩余、二次中断）→ **红→绿**（FR-023/025、SC-009）
- [X] T344 [US4] 前端异常指引（红→绿，依赖 T331/T338）：`frontend/src/stores/jobCenter.ts` 将 409 的 `message`/`code` 原样提示；`frontend/src/components/common/TaskCenter.vue` / `frontend/src/views/leads/CrawlJobs.vue` 对 `checkpoint_missing` / `not_resumable` 展示下一步（修复后继续/重新发起/重新运行）；扩展 `frontend/tests/job-center-store.test.ts` / `frontend/tests/task-center.test.ts`（各错误码文案与按钮显隐）→ **红→绿**（FR-022/024、SC-009）

### Implementation for User Story 4

- [X] T345 [US4] US4 验收（quickstart V6）：失败继续、渠道缺失（仅检索/仅抓取）、删除种子、明细丢失、续跑再次中断；在 `specs/008-mining-task-resume/quickstart.md` 回填 V6（SC-009）

**Checkpoint**: US4 完成——所有不可继续路径有明确原因与出路

---

## Phase 7: Polish & Cross-Cutting Concerns

**Purpose**: 文档、性能回归、全量质量门与最终验收

- [X] T346 [P] 文档同步（书写即绿）：`docs/user-guide.md` 5.2 / 5.7 区分「继续」（同一任务、只做未完成项）与「重新运行」（新建任务），说明断点粒度、最多重做中断瞬间一项、检索用量不重复；`README.md` 更新测试基线；`specs/008-mining-task-resume/quickstart.md` 回填全部验收结论
- [X] T347 [P] 大范围性能与分块回归（红→绿）：扩展 `backend/tests/unit/test_crawl_checkpoint.py`——600+ 种子工作集分块、无 SQLite 变量上限、临时库查询耗时上限（如 <1s）；确认抓取每单元 checkpoint 事务开销可接受（断言每单元一次提交/无全表扫描）
- [X] T348 全量回归与一致性：`cd backend && uv run pytest -q && uv run ruff check src tests`；`cd frontend && pnpm test && pnpm lint`；运行 `/speckit-analyze` 复核 `specs/008-mining-task-resume/spec.md` / `plan.md` / `tasks.md` 一致；修复发现的问题（触碰 `backend/tests/`、`frontend/tests/` 与相关源码）
- [X] T349 最终验收与收尾：`cd frontend && pnpm build` 后按 `specs/008-mining-task-resume/quickstart.md` §4 全量复跑 V1~V6（同一 `SALER_DATA_DIR`、强杀/重启、headless Chrome 取证）；回填验收记录；确认无新增迁移/依赖/密钥入库

---

## Dependencies & Execution Order

### Phase Dependencies

- **Setup (Phase 1)**: 无依赖，可立即开始
- **Foundational (Phase 2)**: 依赖 Setup；**阻塞全部用户故事**
- **US1 (Phase 3)**: 依赖 Foundational；**MVP**
- **US2 (Phase 4)**: 依赖 US1 的 T327~T331（续跑骨架）与 T325
- **US3 (Phase 5)**: 依赖 US1 的 T331/T330 与 T324/T326；可与 US2 并行，但前端共享 `jobCenter.ts`/`TaskCenter.vue` 需顺序触碰
- **US4 (Phase 6)**: 依赖 US1 的 T330/T331 与 T333（对账）；后端 `crawl.py`/`jobs.py` 与 T339 有共享文件，需在其后或协调顺序
- **Polish (Phase 7)**: 依赖全部用户故事完成

### User Story Dependencies

- **US1 (P1)**: Foundational 完成后即可开始；无其它故事依赖
- **US2 (P2)**: 依赖 US1；独立验收 V2/V3
- **US3 (P3)**: 依赖 US1；独立验收 V4/V5
- **US4 (P4)**: 依赖 US1（+T333）；独立验收 V6

### Within Each User Story

- 测试先写并确认失败，再实现；同一任务内测试与实现同提交
- 引擎/存储 → 路由/端点 → 前端 store → 组件/页面 → 验收
- US1：T327 → T328 → T329 → T330 → T331 → T332
- US2：T333 → T334/T335 → T336
- US3：T337/T339 → T338 → T340 → T341
- US4：T342/T343 → T344 → T345

### Parallel Opportunities

- Phase 1：T323 与 T322 的基线核对可并行（不同文件）
- Phase 2：T324、T325、T326 可并行（不同文件）
- US1 内后端引擎任务顺序执行；T331 前端可在 T330 后与 T332 准备并行
- US2/US3/US4 的后端任务可在 US1 后并行：`reconcile.py`（T333）、`crawl.py` 关联摘要（T339）、`crawl_engine.py` 异常路径（T343）互不冲突；前端任务共享文件，按 T331 → T334 → T338 → T340 → T344 顺序触碰
- Polish：T346/T347 可并行

### Shared Files (avoid parallel edits)

`backend/src/saler/core/leads/crawl_engine.py`（T327/T328/T343）、`backend/src/saler/api/routes/crawl.py`（T329/T339/T342）、`backend/src/saler/api/routes/jobs.py`（T330/T342）、`backend/src/saler/api/serializers.py`（T324/T339）、`backend/src/saler/jobs/catalog.py`（T324）、`frontend/src/stores/jobCenter.ts`（T331/T334/T337/T340/T344）、`frontend/src/components/common/TaskCenter.vue`（T331/T334/T338/T340/T344）、`frontend/src/views/leads/CrawlJobs.vue`（T339/T344）。

---

## Parallel Example: User Story 1

```bash
# Foundational 完成后，先并行准备（不同文件）：
Task: "T324 能力目录与序列化（catalog.py/serializers.py）"
Task: "T325 断点 store 与范围快照（crawl_checkpoint.py/domain_service.py）"
Task: "T326 前端契约类型（types.ts）"

# US1 后端顺序推进：
T327 → T328 → T329 → T330
# 前端与验收：
T331 → T332
```

## Parallel Example: US2 / US3 / US4 后端线

```bash
# US1 完成后可并行的后端任务（不同文件）：
Task: "T333 启动对账自愈（jobs/reconcile.py）"
Task: "T339 挖掘页关联任务摘要（api/routes/crawl.py + serializers.py）"
Task: "T343 异常范围与再次中断（core/leads/crawl_engine.py）"
# 前端按共享文件顺序串行：T331 → T334 → T338 → T340 → T344
```

---

## Implementation Strategy

### MVP First (User Story 1 Only)

1. 完成 Phase 1（T322/T323）
2. 完成 Phase 2（T324/T325/T326）
3. 完成 US1（T327~T332）
4. **STOP and VALIDATE**：按 quickstart V1/V2 验证断点续跑最小闭环
5. 通过后进入 US2/US3/US4

### Incremental Delivery

1. Setup + Foundational → 基座就绪
2. US1 → 断点续跑可用（MVP）
3. US2 → 反复中断/状态真实可信
4. US3 → 入口可见、一键继续、通知
5. US4 → 失败与异常路径完整
6. Polish → 文档、性能、全量质量门

### Notes

- [P] 任务=不同文件且无未完成依赖；共享文件按上文顺序触碰
- 每个任务完成即按宪法要求提交（提交信息含任务 ID 与"为什么"）
- 测试先失败再实现；不得为通过 CI 删除/跳过/弱化测试
- 真机验收改动前端后必须重新 `pnpm build`
- 提交时只暂存本任务触碰的文件，禁止 `git add -A`（仓库存在无关未跟踪文件）

---

## Phase 8: Convergence

**Purpose**: 关闭 2026-10-21 复核发现的规格/计划缺口；按严重度排序，完成后重跑全量测试并复验相关 quickstart 场景

- [X] T350 [US4] 全渠道检索失败收口为可继续的失败态（红→绿）：`backend/src/saler/core/leads/crawl_engine.py` 记录本段检索成功次数；检索阶段只要任一次检索调用抛 `ProviderError`（表示该次已尝试全部渠道）且仍有待检索种子，MUST 抛出明确异常而非返回完成——由 `backend/src/saler/api/routes/crawl.py` runner 与 `jobs/engine.py` 收口 Job/CrawlJob 为 `failed`，保留 pending 种子、累计 `stats` 与 `search_failures`，使 `checkpoint_resumable=true` 且失败原因可见；渠道恢复后「继续」只处理这些种子且统计不翻倍。扩展 `backend/tests/unit/test_crawl_engine.py`、`backend/tests/integration/test_crawl_resume_flow.py` 覆盖全失败→failed→继续→completed per spec.md Edge Cases「续跑遇到检索渠道限额或故障」/ FR-025 (partial)
- [X] T351 [US1] 补服务端并发/幂等守卫测试（红→绿）：在 `backend/tests/contract/test_jobs_api.py`（或 `backend/tests/integration/test_crawl_resume_flow.py`）构造同一 job 已有活跃执行者的场景，断言 `POST /api/v1/jobs/{id}/continue` 返回 409 `already_running`；连续/并发调用只产生一个 202，其余为 `already_running`/`not_resumable`，Job/CrawlJob 仍各一条且 stats 不重复累加 per T330 / FR-012 / SC-006 (partial)
- [X] T352 [US3] 续跑快速收口时保留任务中心记录（红→绿）：`frontend/src/stores/jobCenter.ts` 的 `continueJob` 在 `register()` 返回后只移除续跑前的旧卡片，不得删除 `register` 因任务已终态而刚写入 `recentJobs`/`resumableJobs` 的记录（快速完成或快速失败路径）；扩展 `frontend/tests/job-center-store.test.ts`——详情立即 completed/failed 时任务仍出现在最近/可继续组且终态通知恰好一次，正常 running 路径仍从旧组迁移 per plan §5「continueJob 成功后迁移」/ T331 (partial)
- [X] T353 [US4] 续跑跳过被排除域名时给出说明（红→绿）：`backend/src/saler/core/leads/crawl_engine.py` / `crawl_checkpoint.py` 在进入抓取阶段前统计工作集内因 `is_excluded` 被排除的域名数量，并通过 `ctx.log` 说明（如「范围内有 N 个域名已被排除，已跳过」）；排除项 MUST NOT 被抓取、MUST NOT 计入 `total_domains`/`fetched_domains`。扩展 `backend/tests/unit/test_crawl_engine.py` 断言不抓取且日志可见 per spec.md Edge Cases「中断期间种子/域名被编辑或排除」 (partial)
- [X] T354 [US2] 对账镜像 failed 明细时重算断点摘要（红→绿）：`backend/src/saler/jobs/reconcile.py` 在把非终态 Job 镜像为明细的 `failed` 状态时，若仍有未完成单元，使用 `CrawlCheckpointStore.summary()` 重算并写入 `progress`（不得无条件 `phase='done'`）；`completed` 明细仍写 `phase='done'`。扩展 `backend/tests/unit/test_jobs_reconcile.py`：failed 明细 + pending 种子/域名 → Job failed、摘要为实际阶段与完成/剩余、`checkpoint_resumable=true` 且可继续 per FR-011 / FR-025 (partial)
- [X] T355 [US3] 可继续列表不因客户端截断而丢失入口（红→绿）：`frontend/src/stores/jobCenter.ts` 的 `resumableJobs` 当前 `.slice(0, 50)` 会在超过 50 条时隐藏可继续任务，与 SC-008 的 100% 入口覆盖不符；改为保留本次拉取的全部 `checkpoint_resumable` 任务（100 条）或提供「查看全部/分页」入口。扩展 `frontend/tests/job-center-store.test.ts`（>50 条时全部保留或可展开） per FR-015 / SC-008 (partial)
- [X] T356 [P] 修正用户手册中已中断挖掘的按钮口径（书写即绿）：`docs/user-guide.md` §7 FAQ「重启后任务显示已中断」及 §5.7 的「继续 vs 重新运行」——已中断/失败且仍有未完成工作的挖掘任务卡片显示「继续」（同一任务、只做未完成项）；「重新运行」仅用于已取消或无法继续的任务；避免让用户以为中断的挖掘要新建任务。同步 README（如无变化可不动） per T346 / plan §7 (partial)
- [X] T357 [US4] 抓取/解析异常只跳过单页或单域名、不得击穿任务（红→绿）：`backend/src/saler/core/leads/fetcher.py` 用 `_AsciiCookieJar` 拒收名称/值非 ASCII 的 Cookie（站点下发原始非 ASCII 文本时，httpx 回填请求头会抛 `UnicodeEncodeError`），并把非 `httpx.HTTPError` 的客户端异常、`robots.txt` 异常收敛为单页失败/视为允许；`backend/src/saler/core/leads/crawl_engine.py` 对 `contact_page_links` / `extract_contacts` / `page_title` / `enrich_domain` 的解析异常记入任务日志与进程日志后跳过该页，首页解析失败仍用已取正文，单个坏站点 MUST NOT 让整个挖掘任务 failed。扩展 `backend/tests/unit/test_fetcher.py`、`backend/tests/unit/test_crawl_engine.py` 覆盖坏 Cookie、客户端异常、联系页/链接解析失败 per FR-025 / SC-003 (partial)
