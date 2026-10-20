# Quickstart: 新增 DeepSeek 搜索检索渠道

**Feature**: `007-deepseek-search-channel` | **Date**: 2026-10-20

本文件是**验证指南**：如何运行本特性并按用户故事逐条验证。数据形状见 [data-model.md](data-model.md)；接口约定见 [contracts/deepseek-search-contract.md](contracts/deepseek-search-contract.md)；通用环境前提与打包流程沿用 [001 quickstart §1–§3](../001-sales-tool/quickstart.md)。

## 1. 运行与测试

```bash
# 开发形态（后端 + 前端 dev；壳形态：pnpm build 后 python -m saler.desktop）
cd backend && uv run uvicorn saler.api.main:app --reload --port 8620
cd frontend && pnpm dev                                   # http://localhost:5173

# 自动化测试（离线可跑，无真实外网/真实密钥依赖）
cd backend && uv run pytest tests/contract/test_search_deepseek.py tests/contract/test_search_providers_api.py tests/contract/test_search_presets.py tests/unit/test_search_common.py tests/unit/test_provider_errors.py -q
cd frontend && pnpm test && pnpm lint

# 全量回归（合并门前）
cd backend && uv run pytest -q && uv run ruff check src tests
cd frontend && pnpm test && pnpm lint
```

> **网络与凭证声明**：V1~V4、V6 全部离线；V5 为真实运行验收，需要用户自备 DeepSeek 平台密钥且网络可达 `api.deepseek.com`。**任何密钥不得写入仓库、测试夹具或截图**；V5 使用临时数据目录，验收后删除。

## 2. 验证场景

### V1 适配器请求/响应契约（US1、US3 / FR-006~FR-011 / SC-004、SC-007）

方式：`backend/tests/contract/test_search_deepseek.py`（respx 离线）。

断言：

1. 请求 `POST https://api.deepseek.com/v1/tools/search`，带 `Authorization: Bearer <key>` 与 `Content-Type: application/json`；
2. 请求体 `query` 原样（含 `site:`/`lang:`/`after:` 等语法不被改写）、`count` 超过 50 时截断为 50、`need_content=false`；
3. 结果映射：`title`/`url`/`snippet` 正确；短摘要为空时使用 `summary`；无 `url` 的条目被丢弃；顺序与响应一致；
4. `results: []` 返回 `[]`（合法零结果）；
5. 响应缺少 `results` 数组/非 JSON → 判失败。

预期：全部通过；无真实网络请求。

**验收结论（T317，2026-10-20）**：✅ 通过。`test_search_deepseek.py` **21 passed**：请求形状/鉴权头、query 语法原样、请求体字段（query/count/need_content）、结果映射、无 url 丢弃、顺序保持、空结果 `[]`、连通测试样例/空结果/失败前缀均符合契约。

---

### V2 错误矩阵与可诊断性（US2 / FR-014 / SC-002）

方式：`backend/tests/contract/test_search_deepseek.py` + `backend/tests/unit/test_search_common.py`。

断言：

| 注入 | 期望类别 |
| --- | --- |
| 400 / 404 / 413 | `invalid_request`（请求不合法） |
| 401 / 403 | `auth`（密钥） |
| 402 | `quota`（额度） |
| 408 / 504 | `timeout`（超时） |
| 429 | `rate_limit`（限流） |
| 500 | `server`（服务端） |
| 连接异常 | `network`（网络） |

并断言：`status_map` 缺省时既有渠道映射不变；`INVALID_REQUEST` 不在 `RETRYABLE_KINDS`。

预期：100% 归类正确；不把额度/超时/请求不合法误报为密钥问题。

**验收结论（T314，2026-10-20）**：✅ 通过（离线契约 + 真实运行交叉验证）。`test_search_deepseek.py` 19 passed（10 状态码 + 网络/读超时）；真实 `--server` 环境以占位密钥测试 → `[auth] HTTP 401（deepseek）`，行 `health=failing`、`used_today=1`、`last_error_kind=auth`——真实链路与离线矩阵一致。

---

### V3 预置元数据与注册发现（US1、US2 / FR-001~FR-005 / SC-001、SC-006）

方式：`GET /api/v1/search/presets` + `POST /api/v1/search/providers`（路由测试，离线）。

步骤：

1. 调用 `/search/presets`，核对 `deepseek` 条目包含：`display`、`endpoint`、`needs_key=true`、`note`（5 元/1,000 次成功请求、失败/无结果不收费、当前免费以官方公告为准）、`apply_url=https://platform.deepseek.com/api_keys`、`access_mode=official_api`、`market`、`risk`；
2. `POST /search/providers` 以 `type_key=deepseek`、占位密钥创建渠道，返回 201 且不读回密钥；
3. 编辑时密钥留空，原密钥保留（API 行为）；
4. `GET /search/providers` 按优先级排序，健康/用量字段正常。

预期：预置完整；类型值域由 registry 派生（无需改路由）。

**验收结论（T314，2026-10-20）**：✅ 通过（API 真实运行）。`--server` + 临时数据目录下：`GET /api/v1/search/presets` 返回 `display=DeepSeek 搜索（官方 API）`、`endpoint=https://api.deepseek.com`、`needs_key=true`、`apply_url=https://platform.deepseek.com/api_keys`、`access_mode=official_api`、计费/限流 note 与 402 风险 risk；`POST /search/providers` 创建返回 201 且不读回密钥；`test_search_presets.py` 8 passed。

---

### V4 故障转移、记账与空结果（US1、US2、US3 / FR-010、FR-013~FR-017 / SC-003、SC-005、SC-006）

方式：respx 驱动路由测试 + 既有 `SearchFailover` 单元测试。

步骤：

1. 构造"DeepSeek（失败）+ 备用渠道（成功）"链，调用任务层检索；断言不中断、备用渠道返回结果；
2. 制造 402/429/超时，检查渠道行：`health=failing`、`last_error_kind` 正确、`last_error_at` 非空、`used_today` +1；
3. 恢复成功一次：`health=healthy`、最近失败清空；
4. 空结果：`results: []` → 返回 `[]`，不触发切换、不写候选数据、任务继续。

预期：单渠道失败 0 中断；记账与既有渠道同口径。

**验收结论（T317，2026-10-20）**：✅ 通过。`test_search_failover_stats.py` **3 passed**：DeepSeek 429 → DDG 备用接管、两行按尝试记账；DeepSeek 空结果返回 `[]` 且备用渠道 `used_today=0`（未被调用）。结果质量契约（count 截断 50、summary 兜底、lang 追加）同批 21 passed。

---

### V5 真实运行验收（US1、US2 / FR-001~FR-005、FR-016 / SC-001、SC-006）

> 仅在用户提供真实 DeepSeek 密钥且网络可达时执行；不得把密钥写入脚本/日志/截图。

按本机验收配方启动：

```bash
# 终端 A：构建前端并启动本地服务
cd frontend && pnpm build
cd backend && SALER_DATA_DIR=/tmp/saler-accept-007/data SALER_MASTER_PASSPHRASE=test-pass \
  uv run python -m saler.desktop --server --port 8637
# 从输出抓取 ?token=...

# 终端 B（可选 UI 驱动）：headless Chrome + CDP
google-chrome --headless=new --remote-debugging-port=9333 --no-sandbox
# 深链：http://127.0.0.1:8637/?token=...#/settings/search
```

步骤：

1. 「设置 → 检索渠道 → 添加渠道」选择"DeepSeek 搜索"，核对信息卡（官方 API、申请地址、计费/限流/风险、密钥输入框）；
2. 粘贴用户密钥 → 保存 → 点击"测试"：显示真实结果样例（首条标题 + 链接）与"正常"，`used_today` +1；
3. 停用其他渠道，仅保留 DeepSeek，执行一次小批量种子发现任务：候选域名入库，来源/命中查询可追溯；
4. 检查渠道列表健康/用量；核对指引中的测试计费提示与 DeepSeek 条目；
5. 清理：停止服务、删除临时目录与截图中的敏感信息。

预期：添加到测试成功 ≤ 2 分钟；真实结果样例可见；候选来源正确；计费说明与测试提示可见。

**验收结论（T310，2026-10-20）**：⏸ **待用户提供真实 DeepSeek 密钥**。已完成可离线/无需密钥的部分：`--server` + 临时数据目录启动、`deepseek` 渠道创建、`/search/providers/{id}/test` 真实调用官方端点 → 返回 `[auth] HTTP 401（deepseek）` 并正确记账（401 = 密钥无效，证明域名/端点可达且分类正确）。**成功检索路径（真实结果样例、候选入库与来源追溯）尚未执行**，需用户提供密钥后按本节补完；不以占位密钥伪造成功。

**验收记录**：填写方式（手动/CDP）、时间、出口网络、截图路径（放 `/tmp/saler-accept-007/`）、测试输出摘要；若因网络/余额失败，如实记录类别，不判产品缺陷。

---

### V6 前端呈现与文档一致性（US2、US3 / FR-018、FR-019 / SC-006）

方式：vitest + 人工核对。

断言：

1. `SearchProviders.vue` 对 `last_error_kind=invalid_request` 显示"请求不合法"；其余标签不变；
2. 检索渠道页底部指引列出 DeepSeek 搜索（官方 API，按成功请求计费），与当前 10 类型集合一致；
3. 用户手册 §5.2.2 官方 API 行包含 DeepSeek 搜索与计费要点；
4. 添加/编辑 `deepseek` 时密钥字段可见，"无需密钥"分支不出现。

预期：文案与支持渠道集合一致；无过时结论。

**验收结论（T314，2026-10-20）**：✅ 通过（组件测试 + lint）。`frontend/tests/search-providers.test.ts` 覆盖 `invalid_request → 请求不合法`、指引含 DeepSeek/按成功请求计费/测试计费提示；前端 **243 passed + lint clean**。用户手册与 001 契约的文案同步已由 T318/T319 完成，T321 复核一致。

---

## 3. 验收记录方式

- 每场景在实现阶段完成后填写"**验收结论**"：方式（手动 / 契约测试 / CDP 自动驱动）、证据（测试输出摘要、截图路径）、遗留说明；
- V5 必须注明出口网络与密钥来源（用户提供、未入库），失败如实记录类别；
- 全场景通过后更新 [checklists/requirements.md](checklists/requirements.md) 无未决项，方可进入 `/speckit-analyze` 与合并门。
