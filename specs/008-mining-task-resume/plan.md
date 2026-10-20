# Implementation Plan: 挖掘任务断点续跑

**Branch**: `008-mining-task-resume` | **Date**: 2026-10-20 | **Spec**: [spec.md](spec.md)

**Input**: Feature specification from `/specs/008-mining-task-resume/spec.md`

## Summary

为挖掘（crawl）任务增加真正的断点续跑：应用退出/崩溃后，重启时把遗留任务收口为"已中断"，用户可在任务中心或挖掘任务页点击"继续"，**复用原任务与原挖掘明细记录**，只执行未完成的种子检索与域名抓取，累计统计与进度连续，不重复已完成工作、不遗漏处理中项、不越界处理其它任务的数据。

技术路径：以既有 `seed.status` / `domain.status` / `domain.attempts` 为单元级断点；在任务启动时把生效种子范围快照写入 `crawl_job.scope`；每个工作单元（一条种子检索、一个域名抓取）在一个事务内原子提交"单元状态 + 累计统计到 `crawl_job.stats`"；抓取阶段按本任务种子范围（`domain_seed_hit` + `first_job_id` 兜底）限定工作集；新增 `POST /jobs/{id}/continue` 与可继续能力目录；启动对账修复遗留"处理中"种子并镜像终态明细；前端增加"继续"入口、可继续分组与阶段化断点摘要。不新增数据库表、不引入新依赖、不自动重放对外调用。

## Technical Context

**Language/Version**: Python ≥ 3.12（后端）；TypeScript 5.x + Vue 3（前端）

**Primary Dependencies**: FastAPI、SQLAlchemy 2.x、SQLite（WAL）、httpx；Vue 3、Pinia、Element Plus；pytest / pytest-asyncio、vitest

**Storage**: SQLite；复用既有 `job`、`crawl_job`、`seed`、`domain`、`domain_seed_hit`、`company`、`contact` 表；本特性**不新增表/列**，仅扩展 JSON 字段 `crawl_job.scope` / `crawl_job.stats` / `job.progress` 的结构与写入时机

**Testing**: 后端 pytest（单元 / 契约 / 临时数据目录集成，假 Provider 全离线）；前端 vitest；真机验收沿用 005 的 `--server` + 临时数据目录 + headless Chrome CDP 配方

**Target Platform**: 桌面应用（Windows / macOS / Linux），本地服务 + SPA，离线可用

**Project Type**: desktop application（Python 本地服务 + Vue 前端）

**Performance Goals**: 点击"继续"后 ≤1s 返回 202 且任务进入运行中；UI ≤5s 可见续跑进度；每个单元增加的 checkpoint 事务为短事务，抓取吞吐相对现状下降不超过 5%；续跑不重复已完成单元（重复数 0）

**Constraints**: 单用户、单进程；只有用户显式点击才发起外部检索/抓取；不新增第三方依赖；API 仅增量字段；密钥处理不变；单任务范围通常数十至数百条种子、数百至数千个域名，种子 IN 查询按 500 分块

**Scale/Scope**: 同时活跃任务通常 ≤3；挖掘任务范围常见 10~200 条种子、最多数千个候选域名；`crawl_job.stats`/`progress` JSON 体积保持在 KB 级

## Constitution Check

*GATE: Must pass before Phase 0 research. Re-check after Phase 1 design.*

| 原则 | 本计划的落实 | 结论 |
| --- | --- | --- |
| I. 测试驱动开发（不可协商） | 每个实现任务先写可复现失败测试：单元（断点/统计/范围）、契约（continue 端点与字段）、集成（中断→重启→继续）、前端（按钮/进度/去重）。quickstart 提供真机强杀验收 | PASS |
| II. 面向对象与封装 | 新增 `CrawlCheckpointStore` 对象封装单元状态与累计统计的持久化；续跑注册表与目录沿用既有 registry 惯用法；路由只做装配；不新增共享可变全局状态。既有 `CrawlEngine` 的 session 注入方式不变，新持久化集中到 store，不扩散 | PASS |
| III. 约定大于配置 | 沿用 `jobs/catalog.py` 单一事实源（新增 `continuable` 与 resumer 注册表）、现有错误包与序列化器；契约同步更新 `contracts/`；无新增用户配置 | PASS |
| IV. 技术栈限定 | 仅 Python + TypeScript/Vue；无新依赖、无新服务端组件 | PASS |
| V. 密钥零入库 | 不触碰凭证；续跑复用原配置快照中的渠道引用，不新增日志/导出字段 | PASS |
| 开发工作流 | 按 tasks.md 逐任务红→绿并逐任务提交；完成后运行 `/speckit-analyze`；文档与契约同步 | PASS |

**Gate 结论**: 无违反项，无需复杂度豁免。Phase 1 设计完成后复核：新增对象仍限于 `core/leads`、`jobs`、`api/routes` 与前端既有目录，未引入跨层直连。

## Project Structure

### Documentation (this feature)

```text
specs/008-mining-task-resume/
├── plan.md              # 本文件
├── research.md          # Phase 0：关键决策与取舍
├── data-model.md        # Phase 1：实体、状态机、断点不变量
├── quickstart.md        # Phase 1：自动化 + 真机验收指南
├── contracts/
│   └── checkpoint-resume-contract.md   # Phase 1：continue 端点与字段契约
├── checklists/
│   └── requirements.md  # /speckit-specify 产出
└── tasks.md             # /speckit-tasks 产出（本命令不创建）
```

### Source Code (repository root)

```text
backend/
├── src/saler/
│   ├── core/leads/
│   │   ├── crawl_engine.py          # 范围化检索/抓取；原子单元提交；续跑初始统计
│   │   ├── crawl_checkpoint.py      # 新增：CrawlCheckpointStore（断点读取/统计/工作集）
│   │   └── domain_service.py        # get_or_create_domain 支持不即时提交（单元事务）
│   ├── jobs/
│   │   ├── catalog.py               # continuable 元数据 + resumer 注册表
│   │   ├── engine.py                # is_active 守卫（复用 JobContext.checkpoint）
│   │   └── reconcile.py             # 种子 running→pending；终态明细镜像；断点摘要
│   └── api/
│       ├── routes/crawl.py          # 启动时范围快照；续跑 starter；关联任务摘要
│       ├── routes/jobs.py           # POST /jobs/{id}/continue
│       └── serializers.py           # checkpoint_resumable；crawl_job 关联 job
└── tests/
    ├── unit/test_crawl_engine.py            # 扩展：范围/断点/累计统计/中断重入
    ├── unit/test_crawl_checkpoint.py        # 新增：store 与原子统计
    ├── unit/test_jobs_catalog.py            # continuable 白名单与注册一致性
    ├── unit/test_jobs_reconcile.py          # 种子修复/终态镜像/摘要
    ├── contract/test_jobs_api.py            # continue 守卫与字段
    └── integration/test_crawl_resume_flow.py# 新增：中断→重启→继续→完成

frontend/
├── src/
│   ├── api/types.ts                 # JobPayload.checkpoint_resumable；CrawlJobRow.scope/job
│   ├── stores/jobCenter.ts          # continueJob；phase-first 进度；断点摘要
│   ├── components/common/TaskCenter.vue # 可继续分组 + 继续按钮
│   └── views/leads/CrawlJobs.vue    # 行内继续 + 范围/断点摘要
└── tests/
    ├── job-center-store.test.ts     # continue 动作/进度/摘要
    ├── task-center.test.ts          # 继续按钮与分组
    └── crawl-jobs-resume.test.ts    # 新增：挖掘页继续入口与范围标签
```

**Structure Decision**: 采用既有"后端 `backend/` + 前端 `frontend/`"桌面应用结构。后端逻辑分层保持现状：`core/leads` 承载挖掘与断点领域对象，`jobs` 承载任务目录/对账，`api/routes` 只做装配与守卫，`api/serializers` 只做输出映射；前端沿用 Pinia store + 页面/组件边界。

## Phase 0: Outline & Research

关键未知与决策已在 [research.md](research.md) 收敛，结论摘要：

1. **续跑复用同一任务记录**（`Job.id` / `CrawlJob.id` 不变），不新建任务；保留累计统计与订阅/通知语义。
2. **断点存储不新增表**：单元状态用既有 `seed.status` / `domain.status` / `attempts`；累计统计写入 `crawl_job.stats`；生效范围快照写入 `crawl_job.scope`。
3. **范围快照在启动时解析并固化**（显式种子或"全部待执行"的 ID 列表），续跑不再重新解析；旧记录 `seed_ids=null` 时一次性解析并标记 legacy。
4. **抓取阶段按任务种子范围限定工作集**（`domain_seed_hit.seed_id ∈ 范围` ∪ `domain.first_job_id = job_id`），同时修正初始运行"全局 pending 域名清扫"的范围越界。
5. **单元原子提交**：网络 I/O 在事务外；每个种子/域名的状态与统计在同一事务提交；并发抓取用 `asyncio.Lock` 串行化短事务，避免 `crawl_job.stats` 丢失更新。
6. **启动对账自愈**：全部 `running` 种子复位为 `pending`；明细已终态的任务把台账镜像为同一终态（修复"完成瞬间退出"竞态）；为中断任务重算阶段/完成/剩余摘要。
7. **仅手动继续**：启动只对账，不自动发起检索/抓取；仅在仍有待检索种子时才要求检索渠道可用。
8. **API 增量**：`POST /jobs/{id}/continue` + `checkpoint_resumable` 字段 + 挖掘任务关联任务摘要；沿用任务目录与注册表模式。

## Phase 1: Design & Contracts

产物：

- [data-model.md](data-model.md)：`Job` / `CrawlJob` / `Seed` / `Domain` / `DomainSeedHit` 的字段语义、状态机、范围与工作集定义、累计统计结构、断点不变量、兼容策略。
- [contracts/checkpoint-resume-contract.md](contracts/checkpoint-resume-contract.md)：`POST /api/v1/jobs/{id}/continue` 的请求/响应/守卫；`GET /jobs` 与 `GET /crawl/jobs` 的增量字段；状态转移与错误码。
- [quickstart.md](quickstart.md)：离线自动化命令 + 真实强杀/重启/继续验收场景（V1~V6）与 sqlite/API 取证方式。

## Implementation Approach

### Requirement Traceability

| 需求 | 设计落点 | 验收 |
| --- | --- | --- |
| FR-001~008（继续同一任务、只做未完成、累计统计） | 引擎范围化 + resume starter + `CrawlCheckpointStore` | V1/V2/V3、集成测试 |
| FR-009~014（断点精度、自愈、幂等、明细一致） | 单元原子事务 + 启动对账 + 明细/台账同源 | V2/V3、单测/集成 |
| FR-015~019（可见性、入口、通知、同类提示） | `checkpoint_resumable` + `resumableJobs` 分组 + 挖掘页入口 | V4/V5、前端测试 |
| FR-020~025（手动触发、范围隔离、前置校验、异常路径） | 无自动续跑 + 工作集 + 守卫 + legacy 分支 | V5/V6、契约测试 |
| SC-001~010 | 见 [quickstart.md](quickstart.md) 场景与证据命令 | V1~V6 |

### 1. 断点与范围基础设施

- 新增 `core/leads/crawl_checkpoint.py`：
  - `CrawlCheckpointStore(session_factory, crawl_job_id)`：读取/写入 `crawl_job.stats`；读取范围快照；计算待检索种子、域名工作集、阶段与完成/剩余摘要。
  - 提供 `record_seed_result(session, ...)` / `record_domain_result(session, ...)`：在调用方事务内同时更新单元状态与累计统计，保证原子性。
  - 工作集查询按 500 个种子 ID 分块，合并 `first_job_id` 兜底，去重并排除 `is_excluded`。
- `CrawlJob.scope` 启动时写入 `{mode, seed_ids, requested_seed_ids}`；`CrawlJob.stats` 作为运行期累计统计（不再只在终态写）。
- `domain_service.get_or_create_domain` 增加可选的"不即时提交"路径，供搜索阶段的按种子事务使用；默认行为不变。

### 2. 挖掘引擎改造

- `CrawlEngine.run` 接收生效范围 `scope_seed_ids`、`crawl_job_id`、可选 `checkpoint_store`、初始统计与可选检索链。
- 检索阶段：
  - 只处理范围内、已采纳、未 done/invalid 的种子；已完成种子不再检索。
  - 每个种子一个事务：创建域名/命中、标记种子 `done`、累加统计、提交；检索失败则在事务内标记 `pending` + note + `search_failures`。
- 抓取阶段：
  - 工作集=任务范围命中的域名（含 `first_job_id` 兜底），只处理 `pending` 且未排除项；终态域名不重抓。
  - `total_domains` 在阶段开始时按工作集全量（含已终态）计算，`fetched_domains` 从累计终态数延续。
  - 每个域名：网络抓取在事务外；事务内更新域名/公司/联系方式、累加统计并提交；并发 worker 的短事务用 `asyncio.Lock` 串行化。
- 阶段进度写入 `job.progress`：`phase`、`seeds_processed/total_seeds`、`fetched_domains/total_domains`；续跑从累计值延续。

### 3. 续跑编排（同一任务）

- `api/routes/crawl.py` 抽出可复用的 runner 装配：启动、重跑（新建明细）与续跑（复用明细）共享引擎/抓取器构造。
- 新增续跑 starter：校验任务类型/状态/明细/范围/前置条件 → 保留 `started_at`、清空 `finished_at/error/result` → 置 `Job`/`CrawlJob` 为 running（同步返回 202）→ 用原明细的 scope/config 启动同一 `Job.id` 的协程。
- 若仍有待检索种子才要求检索渠道；仅剩抓取时允许在渠道不可用的情况下继续。
- 守卫：非 crawl 类型、completed/cancelled、已有活跃执行者、明细/范围缺失、无可用检索渠道分别返回明确 409 错误码。

### 4. 任务目录与启动对账

- `JobTypeMeta` 增加 `continuable`（本期仅 crawl=True）；新增 `register_resumer`/`get_resumer` 注册表；目录测试断言声明与注册双向一致。
- `serializers.job_to_dict` 增加 `checkpoint_resumable`（目录能力 + 状态）。
- `reconcile_interrupted_jobs`：
  - 全部 `seed.status='running'` → `pending`（进程启动后不存在真实执行者）。
  - 非终态 Job：若关联 `crawl_job` 已终态，则把 Job 镜像为同一终态；否则 Job 与明细同置 `interrupted`。
  - 为中断的 crawl 任务从范围/状态重算并写入 `job.progress` 的阶段与完成/剩余摘要。
  - 保持幂等与"终态不动"。

### 5. API 契约与前端

- `POST /api/v1/jobs/{job_id}/continue`：202 `{job_id, crawl_job_id}`；错误包沿用 `{code,message,details}`。
- `GET /api/v1/crawl/jobs` 与详情增加关联 `job` 摘要（id/status/checkpoint_resumable/progress），支持挖掘页直接继续；`scope` 暴露 `mode` 与快照 `seed_ids`。
- 前端：
  - `JobPayload.checkpoint_resumable`；`CrawlJobRow.scope/job` 类型扩展。
  - store 新增 `continueJob` 与独立的 `resumableJobs` 列表：`init()` 额外拉取 `status=interrupted,failed` 并过滤 `checkpoint_resumable`，**不受**既有最近终态 24h/20 条窗口限制；任务中心据此渲染置顶"可继续"分组。
  - `progressView` 改为 phase-first（抓取阶段优先展示抓取进度）；新增断点摘要（阶段/完成/剩余）。
  - 任务中心增加"可继续"分组与"继续"按钮；`cancelled` 仍显示"重新运行"。
  - 挖掘任务页行内增加"继续"入口与范围标签（显式/全部待执行快照），并保留全量历史列表（不受任务中心窗口影响）。

### 6. 测试与验收

- 单元：引擎范围化检索/抓取、已完成单元不重复、累计统计、原子提交、并发统计不丢失；store 工作集；对账种子修复/终态镜像/摘要；目录注册一致性。
- 契约：continue 成功与全部 409 守卫、字段增量、状态转移；挖掘任务关联 job 字段。
- 集成：假检索/抓取器下模拟"中途中断→对账→继续→完成"，断言重复检索/抓取为 0、统计与不中断运行一致、任务/明细唯一。
- 前端：continue 动作、按钮渲染、phase-first 进度、断点摘要、重复点击只发一次。
- 真机：按 quickstart V1~V6 强杀/重启/继续，sqlite 取证。

### 7. 文档同步

- 更新 `docs/user-guide.md` 5.2 / 5.7：区分「继续」（同一任务、只做未完成项）与「重新运行」（新建任务）；说明断点粒度为一条种子/一个域名、最多重做中断瞬间一项、检索用量不重复。
- 实现收尾更新 README 的测试基线数字；无需新增用户配置说明。

## Dependencies & Sequencing

1. backend 断点 store + 引擎改造（`crawl_checkpoint.py` → `crawl_engine.py` → `domain_service.py`）
2. 目录/对账/序列化（`catalog.py` → `reconcile.py` → `serializers.py`）
3. 路由与契约（`crawl.py` → `jobs.py` → contract tests）
4. 前端类型/store/组件/页面（`types.ts` → `jobCenter.ts` → `TaskCenter.vue` → `CrawlJobs.vue`）
5. quickstart 自动化与真机验收收尾

共享文件顺序触碰（勿并行）：`crawl_engine.py`、`api/routes/crawl.py`、`api/routes/jobs.py`、`jobs/catalog.py`、`api/serializers.py`、`stores/jobCenter.ts`、`TaskCenter.vue`、`CrawlJobs.vue`。

## Risk & Mitigation

| 风险 | 缓解 |
| --- | --- |
| 范围 IN 查询在超大种子集下超限/变慢 | 按 500 分块；依赖 `domain_seed_hit.seed_id` 既有索引；范围通常数百 |
| SQLite 并发写导致统计丢失更新 | 每个单元短事务 + 抓取统计提交用 `asyncio.Lock` 串行化；WAL 已启用 |
| 旧版本中断记录无范围快照/统计 | legacy 分支：继续时解析当前待执行种子并落快照；统计从 DB 可推导项补齐，行为在 UI/文档标注 |
| "完成瞬间退出"造成明细 completed 而台账 interrupted | 对账按明细终态镜像台账，任务不再提供无意义继续 |
| 续跑与其它挖掘并行导致重复抓取 | 沿用同型任务提示并要求确认；范围隔离避免替其它任务执行 |
| 前端进度仍按检索优先展示 | `progressView` phase-first + vitest 锁定抓取阶段文案 |

## Complexity Tracking

> 无宪法违反项，无需豁免；本表无内容。

## Post-Design Constitution Re-check

Phase 1 产物确认：未新增表/依赖/全局状态；断点持久化集中在 `CrawlCheckpointStore`；API 为增量字段；前端仅在既有 store/组件内扩展。五项核心原则与开发工作流均保持 PASS。
