---
description: "Task list for 新增 DeepSeek 搜索检索渠道"
---

# Tasks: 新增 DeepSeek 搜索检索渠道

**Input**: Design documents from `/specs/007-deepseek-search-channel/`

**Prerequisites**: [plan.md](plan.md)（required）, [spec.md](spec.md)（required）, [research.md](research.md), [data-model.md](data-model.md), [contracts/deepseek-search-contract.md](contracts/deepseek-search-contract.md), [quickstart.md](quickstart.md), `.specify/memory/constitution.md`

**Tests**: 必含——项目宪法第 I 条（测试驱动开发，不可协商）要求先写可失败的测试再实现；本特性测试全部离线可跑（pytest + respx + vitest），不依赖真实密钥与真实网络。标注"红→绿"的任务严格先失败后实现；行为锁定类（既有能力回归/接线验证）注明"书写即绿"。

**Organization**: 任务按用户故事分组（US1 渠道接入与使用 / US2 计费透明与故障可诊断 / US3 检索语法与结果质量），每个故事可独立实现、独立测试、独立交付。

## Format: `[ID] [P?] [Story] Description`

- **[P]**: 可并行（不同文件、无未完成依赖）
- **[Story]**: 所属用户故事（US1–US3）；Setup/Foundational/Polish 不带标签
- 每个任务都包含确切文件路径
- 任务编号自 **T303** 起（现有仓库最高为 T302，避免提交信息任务 ID 冲突）

## Path Conventions

- 后端：`backend/src/saler/`、后端测试：`backend/tests/`
- 前端：`frontend/src/`、前端测试：`frontend/tests/`
- 规格与文档：`specs/007-deepseek-search-channel/`、`specs/001-sales-tool/contracts/`、`docs/`
- 本特性**零新增依赖、无数据库迁移、无打包面变化**

---

## Phase 1: Setup (Shared Infrastructure)

**Purpose**: 基线核对，建立 TDD 红→绿对照基线

- [X] T303 基线绿灯核对：执行 `cd backend && uv run pytest -q && uv run ruff check src tests` 与 `cd frontend && pnpm test && pnpm lint`，记录实际通过数（后端 **472 passed**、前端 **243 passed**；ruff/lint 均 clean）；确认 `specs/007-deepseek-search-channel/` 工件齐全；本任务无代码改动，同期将 007 规格/计划/任务工件入库

---

## Phase 2: Foundational (Blocking Prerequisites)

**Purpose**: 全部用户故事共同依赖的最小基座——错误类别与状态映射覆盖能力（适配器与前端诊断共用）

**⚠️ CRITICAL**: 本阶段完成前，任何用户故事不得开始

- [X] T304 [P] 错误类别扩展（红→绿）：`backend/src/saler/providers/errors.py` 增 `INVALID_REQUEST = "invalid_request"`（注释：请求不合法——查询为空/超长、字段非法、请求体过大；**不可重试**）；扩展 `backend/tests/unit/test_provider_errors.py`——枚举值正确、`RETRYABLE_KINDS` 不含 `invalid_request`、`ProviderError(kind="invalid_request")` 可构造且 `retryable=False`（data-model.md §3 / contract §4）→ **3 项红→绿（6 passed）**
- [X] T305 [P] 状态映射覆盖能力（红→绿）：`backend/src/saler/providers/search/_common.py` 为 `map_http_error` 与 `request_json` 增**可选** `status_map: dict[int, ErrorKind] | None = None`——先查覆盖表、再走既有映射；缺省 `None` 时既有渠道行为完全不变；扩展 `backend/tests/unit/test_search_common.py`——`status_map={400: INVALID_REQUEST, 408: TIMEOUT, 504: TIMEOUT}` 时对应归类、`status_map=None` 时 400 仍归 `auth`/429 仍归 `rate_limit`（向后兼容锁定）→ **4 项红→绿（18 passed，含既有 9 项）**

**Checkpoint**: 基座就绪——`invalid_request` 值域与可覆盖状态映射可用，US1/US2 可开始

---

## Phase 3: User Story 1 - 添加 DeepSeek 搜索渠道并用于获客检索 (Priority: P1) 🎯 MVP

**Goal**: 新增 `deepseek` 官方 API 渠道：可添加/命名/设优先级/启停/编辑/删除/多实例，粘贴 DeepSeek 平台密钥后测试成功并返回真实结果样例；启用后参与种子发现与图谱扩展，候选按既有口径记录来源渠道与命中查询

**Independent Test**: 只配置一个 DeepSeek 搜索渠道，完成"添加 → 测试 → 启用 → 一次小批量检索"，核对候选入库与来源可追溯；编辑时密钥留空仍可用；删除/停用后不再调用（quickstart V5）

### Tests for User Story 1 ⚠️（先写，确认失败）

- [X] T306 [US1] 适配器请求/响应契约测试（红）：新建 `backend/tests/contract/test_search_deepseek.py`（respx 离线）——① 请求 `POST https://api.deepseek.com/v1/tools/search`，带 `Authorization: Bearer <key>` 与 `Content-Type: application/json`；② 请求体 `query` 原样（含 `site:`/`lang:`/`after:` 等语法不被改写）、`count=20`、`need_content=false`；③ 解析 `results[]` 为 `SearchItem{title,url,snippet}`，无 `url` 条目丢弃、顺序保持；④ `results: []` 返回 `[]`；⑤ `test_connection()` 成功明细含首条标题/链接样例、空结果明细可读、失败带 `[kind]` 前缀（contract §2/§3/§5）→ **6 项确认失败（模块不存在）→ T307 转绿**

### Implementation for User Story 1

- [X] T307 [US1] 实现 DeepSeek 适配器与注册（转绿 T306）：新建 `backend/src/saler/providers/search/deepseek.py`——`type_key="deepseek"`、`DEFAULT_BASE="https://api.deepseek.com"`、路径 `/v1/tools/search`（若自定义端点已以该路径结尾则不重复拼接）；`__init__(api_key, proxy, base_url, client, params)` 与既有 Serper/Tavily 同构；`search()` 发送 `{query, count: max(1, count), need_content: False}`（50 上限留待 US3），解析 `title/url/snippet`、丢弃无 `url` 条目；`test_connection()` 用 `query="DeepSeek", count=1, timeout_s=15` 并在成功明细附首条样例；MANIFEST 含 `config_schema`（api_key 必填/password）、`secret_fields=("api_key",)`、完整 `preset`（`display="DeepSeek 搜索（官方 API）"`、`endpoint`、`note` 含"5 元/1,000 次成功请求（失败/无结果/超时不收费）；当前免费政策以官方公告为准；搜索限流约 100 次/秒"、`apply_url="https://platform.deepseek.com/api_keys"`、`access_mode="official_api"`、`market="全球（自研索引；中文与多语言检索）"`、`risk` 含 `402`/计费/密钥共用提示）；错误映射先用 `request_json` 默认（401/403→auth、402→quota、429→rate_limit、5xx→server；400/408/504 精确覆盖留待 US2）；在 `backend/src/saler/providers/search/__init__.py` 增加 `import saler.providers.search.deepseek  # noqa: F401`（contract §1/§2/§6 / research R2/R4）→ **T306 转绿（6 passed），`test_search_presets.py` 动态完整性保持绿（11 passed）**
- [X] T308 [US1] 路由/注册表接线验证（书写即绿）：扩展 `backend/tests/contract/test_search_providers_api.py`——`GET /api/v1/search/presets` 含 `deepseek` 且 `display/endpoint/needs_key/note/apply_url/access_mode/market/risk` 完整（`needs_key=True`）；`POST /api/v1/search/providers` 以 `type_key="deepseek"` + 占位密钥创建返回 201 且不读回密钥；`POST /api/v1/search/providers/{id}/test` 以 respx 200 返回 `ok=true` 并写 `health=healthy`/`used_today=1`，401 时 `ok=false`、`health=failing`、`last_error_kind=auth`（contract §1/§5/§6）→ **接线成立即绿（14 passed）**
- [X] T309 [US1] 故障转移与记账集成（书写即绿）：扩展 `backend/tests/integration/test_search_failover_stats.py`——链 [`deepseek` 429 → 备用假 Provider 200]：`SearchFailover` 返回备用结果、任务不中断；`deepseek` 行 `used_today=1`、`health=failing`、`last_error_kind=rate_limit`；备用行 `used_today=1`、`health=healthy`；空结果场景 [`deepseek` 返回 `{"results":[]}` → 备用不被调用] 返回 `[]`（FR-010/FR-013~FR-017 / contract §4/§5）→ **接线成立即绿（3 passed）**
- [ ] T310 [US1] 验收（quickstart V5）：按 [quickstart.md](quickstart.md) V5 执行——`pnpm build` 后以 `SALER_DATA_DIR=<临时目录> SALER_MASTER_PASSPHRASE=<口令> uv run python -m saler.desktop --server --port <端口>` 启动；添加 `deepseek` 渠道（用户提供的真实密钥，**不得入库/截图**）→ 测试成功并显示真实样例 → 仅保留该渠道执行一次小批量种子发现 → 核对候选来源/命中查询；结论勾注 quickstart V5（SC-001/SC-004）；若无密钥或网络不可达，如实记录阻塞原因，不判产品缺陷。**状态：BLOCKED（2026-10-20）——已用占位密钥验证端点可达与 401→auth 记账；真实成功路径待用户提供密钥后补完**

**Checkpoint**: US1 完成——DeepSeek 渠道可添加、测试、启用并产出可溯源候选，构成 MVP

---

## Phase 4: User Story 2 - 计费透明与故障可诊断 (Priority: P2)

**Goal**: 添加/编辑界面一屏可见官方申请入口、5 元/1,000 次成功请求的计费口径、当前免费政策以官方公告为准、100 次/秒限流与余额风险；失败原因可区分密钥/额度/限流/超时/网络/服务端/请求不合法；测试会计入用量并提示消耗真实请求

**Independent Test**: 打开添加/编辑对话框核对计费与申请入口；注入 400/401/402/403/408/413/429/5xx/网络失败，核对健康列原因分类；执行一次测试后核对 `used_today` +1（quickstart V2/V3/V6）

### Tests for User Story 2 ⚠️（先写，确认失败）

- [X] T311 [P] [US2] 完整错误矩阵契约测试（红→绿）：扩展 `backend/tests/contract/test_search_deepseek.py`——400/404/413→`invalid_request`、408/504→`timeout`、401/403→`auth`、402→`quota`、429→`rate_limit`、500→`server`、连接异常→`network`；随后在 `backend/src/saler/providers/search/deepseek.py` 的 `request_json` 调用传入 `status_map={400: INVALID_REQUEST, 404: INVALID_REQUEST, 413: INVALID_REQUEST, 408: TIMEOUT, 504: TIMEOUT}`（contract §4 / research R3）→ **5 项先红（400/404/413/408/504）→ 接线后 19 passed**
- [X] T312 [P] [US2] 预置计费/诊断契约测试（书写即绿）：扩展 `backend/tests/contract/test_search_presets.py` 或 `backend/tests/contract/test_search_providers_api.py`——`deepseek` 的 `apply_url == "https://platform.deepseek.com/api_keys"`；`note` 同时含 `5 元/1,000`、`失败/无结果/超时不收费`、`官方公告`；`risk` 含 `402` 与计费提示；`access_mode="official_api"`、`market` 含 `全球`；文案不含"永久免费/固定价格"式承诺（FR-003/FR-019 / contract §6）→ **预置已在 T307 落地，书写即绿（8 passed）**

### Implementation for User Story 2

- [X] T313 [US2] 前端失败标签与指引（红→绿）：`frontend/src/views/settings/SearchProviders.vue`——`ERROR_KIND_LABELS` 增 `invalid_request: '请求不合法'`；页面指引 alert 补 `DeepSeek 搜索（官方 API，按成功请求计费）` 与"测试会发起一次真实检索请求（非免费期可能计费）"提示；扩展 `frontend/tests/search-providers.test.ts`——构造 `last_error_kind="invalid_request"` 行断言显示"请求不合法"、指引文案含 DeepSeek 与测试计费提示（FR-014/FR-016/FR-018）→ **2 项红→绿；前端 243 passed + lint clean**
- [X] T314 [US2] 验收（[quickstart.md](quickstart.md) V2/V3/V6）：执行 V2 错误矩阵（T311 输出 + 路由级 402/429 注入）、V3 预置/注册核对、V6 前端标签与文档一致性；记录证据（截图/测试摘要）并勾注 quickstart；核对添加/编辑信息卡可见申请地址/计费/市场/风险/测试提示（SC-002/SC-006）→ **✅ V2/V3 真实 API 验收通过（占位密钥 401→auth 记账）；V6 组件测试 243 passed + lint clean；文档一致性已由 T318/T319 完成、T321 复核一致**

**Checkpoint**: US2 完成——费用与失败原因透明，用户可按类别处置

---

## Phase 5: User Story 3 - 高级检索语法与结果质量对齐既有渠道 (Priority: P3)

**Goal**: 查询原样支持 `site:`/`-site:`/精确短语/`lang:`/`after:`/`before:`；结果按服务商顺序、标题/直达链接/摘要完整；短摘要缺失用长摘要兜底；单次条数上限 50；空结果按合法零结果处理

**Independent Test**: 用站点/语言/时间语法查询核对不被改写；用无结果查询核对返回 `[]` 且任务继续；核对短摘要缺失时使用 `summary`、条数超限截断、顺序保持（quickstart V1/V4）

### Tests for User Story 3 ⚠️（先写，确认失败）

- [X] T315 [P] [US3] 结果质量契约测试（红）：扩展 `backend/tests/contract/test_search_deepseek.py`——① `count=80` 时请求体 `count=50`（data-model.md §4：1–50，超出截断）；② 首条 `snippet=""` 且 `summary="长摘要"` 时 `SearchItem.snippet == "长摘要"`；③ 两条结果顺序与响应一致；④ `results: []` 返回 `[]`；⑤ `query="site:example.com lang:zh after:2026"` 原样发送；⑥ `search(query="x", lang="zh")` 在查询后追加 `lang:zh`（前加一个空格），查询已含 `lang:` 时不重复（FR-006~FR-012 / contract §2/§3）→ **①②⑥ 确认失败 → T316 转绿（21 passed）**

### Implementation for User Story 3

- [X] T316 [US3] 结果质量实现（转绿 T315）：`backend/src/saler/providers/search/deepseek.py`——`count = max(1, min(count, 50))`；`snippet = item.get("snippet") or item.get("summary") or ""`；`results or []` 保证空数组安全；若 `lang` 提供且查询不含 `lang:`，在查询后追加 `lang:<code>`（前加一个空格；`country` 忽略）；保持 `results[]` 原序、无 `url` 条目丢弃（contract §2/§3 / research R2）→ **T315 全绿（21 passed）**
- [X] T317 [US3] 验收（[quickstart.md](quickstart.md) V1/V4）：运行 T306/T315 离线契约与 V4 故障转移/空结果场景，核对"查询语法原样""摘要兜底""条数截断""合法空结果不切换"；勾注 quickstart V1/V4（SC-005/SC-007）→ **✅ 通过（21 passed + 3 passed；证据已勾注）**

**Checkpoint**: US3 完成——检索语法与结果质量与既有渠道对齐

---

## Phase 6: Polish & Cross-Cutting Concerns

**Purpose**: 契约同步、文档、全量回归与一致性审查

- [X] T318 [P] 基础契约同步（宪法"契约变更必须同步"；contract §9）：`specs/001-sales-tool/contracts/provider-adapters.md`——通用错误表增 `invalid_request`；§2 检索类型清单 9→10，补 `deepseek`（端点/鉴权/错误映射/空结果纪律）；`specs/001-sales-tool/contracts/local-api.md`——检索渠道节注明类型集合由 registry 派生（含 007 的 `deepseek`），无新增端点；`specs/001-sales-tool/quickstart.md`——检索前置说明补 DeepSeek 搜索（官方 API，按成功请求计费）→ **完成；三处与 007 契约一致**
- [X] T319 [P] 用户手册更新：`docs/user-guide.md` §5.2.2 官方 API 行补"DeepSeek 搜索（新）"与计费要点（5 元/1,000 次成功请求；失败/无结果不收费；当前免费以官方公告为准）；补充"测试会消耗一次请求"提示；核对指引与当前 10 类型集合一致（FR-018/FR-019）→ **完成；官方 API 行、健康/用量分类与 DeepSeek 计费要点已同步**
- [X] T320 默认结果数调整为 50（红→绿，用户追加需求）：`backend/src/saler/core/leads/crawl_engine.py` `CrawlConfig.results_per_query` 默认 20 → **50**；`backend/tests/unit/test_crawl_engine.py` 增 `test_default_results_per_query_is_50`；各渠道适配器按自身上限截断（DeepSeek/Wikipedia/Baidu/Bing 50、Brave/Tavily 20、Serper 100），不改变计费口径（按请求次数）→ **1 项红→绿（5 passed）**
- [X] T321 回归与一致性：全量测试绿（`cd backend && uv run pytest -q && uv run ruff check src tests`；`cd frontend && pnpm test && pnpm lint && pnpm build`）；运行 `/speckit-analyze` 核对 FR/SC 覆盖；quickstart V1~V6 结论齐全；`checklists/requirements.md` 无未决项；确认零新增依赖、无迁移、密钥未入库 → **后端 514 passed + ruff clean；前端 243 passed + lint + build；analyze：0 CRITICAL、1 HIGH（T310 外部阻塞，缺真实密钥）、C2 已补测试关闭；quickstart V1~V6 结论齐全（V5 成功路径 BLOCKED）；checklists 16/16 无未决项；零新增依赖、无迁移、无真实密钥入库**

---

## Dependencies & Execution Order

### Phase Dependencies

- **Setup (Phase 1)**: 无依赖，可立即开始
- **Foundational (Phase 2)**: 依赖 Setup——**阻塞**全部用户故事（T304/T305 可并行；US1 适配器需要 T305，US2 诊断需要 T304）
- **User Stories (Phase 3+)**: 依赖 Foundational；单人按 US1 → US2 → US3 顺序推进
- **Polish**: 依赖全部故事完成

### User Story Dependencies

- **US1（P1）**: 依赖 T304/T305；不依赖 US2/US3——提供渠道接入与基本解析，构成 MVP
- **US2（P2）**: 依赖 T304/T305 + T307（适配器存在）；T311 后端与 T313 前端可分线并行；T312 预置测试依赖 T307
- **US3（P3）**: 依赖 T307；T315/T316 是适配器结果质量的增量；T317 验收依赖 T309/T311
- **跨故事共享触碰**（顺序执行，勿并行）：`backend/src/saler/providers/search/deepseek.py` 由 T307→T311→T316；`backend/tests/contract/test_search_deepseek.py` 由 T306→T311→T315；`frontend/src/views/settings/SearchProviders.vue` 由 T313 单独触碰；`frontend/tests/search-providers.test.ts` 由 T313 单独扩展

### Within Each User Story

- 测试任务先写并确认**失败**（标注"红→绿"）；行为锁定任务（T308/T309/T312）书写即绿，失败先修上游
- 适配器（T307）先于路由/集成/验收；结果质量（T316）在基本解析稳定后增量实现
- 每完成一个任务立即提交一次（任务与其测试同提交；提交信息含任务 ID 并说明"为什么"——宪法工作流质量门）

### Parallel Opportunities

- Foundational：T304/T305 并行（不同文件）
- US1：T308/T309 可在 T307 后并行（不同测试文件）；T310 验收在代码完成后
- US2：T311（后端错误矩阵）与 T313（前端标签/文案）可并行；T312 可与 T311 并行
- US3：T315 测试与 T316 实现顺序执行；T317 验收最后
- Polish：T318/T319 文档同步可并行

---

## Parallel Example: User Story 2

```bash
# T307 完成后，同一消息并行发起：
Task: "完整错误矩阵测试 + status_map 接线 in backend/tests/contract/test_search_deepseek.py / backend/src/saler/providers/search/deepseek.py"  # T311
Task: "前端失败标签与指引 in frontend/src/views/settings/SearchProviders.vue + frontend/tests/search-providers.test.ts"            # T313
Task: "预置计费/诊断契约测试 in backend/tests/contract/test_search_presets.py"                                                      # T312
```

---

## Implementation Strategy

### MVP First（US1）

1. Phase 1 Setup（T303）→ Phase 2 Foundational（T304–T305）
2. Phase 3 US1（T306–T310）
3. **停下验证**：quickstart V5 独立验收
4. 可演示：有 DeepSeek 密钥的用户可直接添加渠道、测试并用于获客检索

### Incremental Delivery

1. Setup + Foundational → 基座就绪
2. US1 → 验证 → **MVP**（渠道可用）
3. US2 → 验证（计费透明 + 失败可诊断）
4. US3 → 验证（检索语法与结果质量）
5. Polish → 契约同步 + 全量回归 + `/speckit-analyze`

### Parallel Team Strategy

单人线性 T303→T321 即可；如需并行：A 线后端（T304→T305→T306→T307→T311→T316）、B 线前端（T313 可在 T307 后独立开工）、C 线文档（T318/T319 在 US2/US3 落地后）；T310/T314/T317 验收合流。

---

## Notes

- `[P]` = 不同文件、无未完成依赖，可并行；`[USx]` 标签用于追溯（Setup/Foundational/Polish 不带标签）
- 测试一律先失败再实现（宪法第 I 条）；行为锁定任务失败即表明上游回归
- 每个任务完成即提交（提交信息含任务 ID；如 `T307: DeepSeek 搜索适配器——官方 API 接入与预置元数据（为什么：用户请求新增检索渠道）`）
- 真实运行验收（T310）需要用户提供密钥；密钥只进入运行时加密存储，禁止写入脚本、日志、截图或 git
- 计费文案以服务商官方公告为准，不承诺永久免费；测试会消耗一次真实请求（非免费期可能计费）
