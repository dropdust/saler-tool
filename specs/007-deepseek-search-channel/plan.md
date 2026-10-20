# Implementation Plan: 新增 DeepSeek 搜索检索渠道

**Branch**: `007-deepseek-search-channel` | **Date**: 2026-10-20 | **Spec**: [spec.md](spec.md)

**Input**: Feature specification from `/specs/007-deepseek-search-channel/spec.md`

## Summary

在既有可插拔检索渠道框架（001 FR-019；004 扩展至 9 类型）上新增第 10 个类型 **`deepseek`（DeepSeek 搜索，官方 API）**：

1. **适配器**：调用 DeepSeek 官方搜索接口 `POST https://api.deepseek.com/v1/tools/search`（Bearer 鉴权），把返回的 `results[]` 映射为既有 `SearchItem{title, url, snippet}`；短摘要缺失时以长摘要兜底；无链接条目丢弃；单次条数限制 1–50（任务默认请求 50 条）；默认不请求网页正文。
2. **错误分类**：新增 `ErrorKind.INVALID_REQUEST`（请求不合法），并为该渠道精确映射 400/404/413→`invalid_request`、408/504→`timeout`、401/403→`auth`、402→`quota`、429→`rate_limit`、5xx→`server`；既有渠道的映射行为保持不变。
3. **预置与呈现**：随 manifest 注册预置元数据（官方申请地址、计费口径、市场定位、风险提示）；前端检索渠道页无需新增表单逻辑（由注册表动态渲染），仅补充失败原因标签与指引文案；用户手册与契约同步。

**技术路线**：零新增第三方依赖（标准 HTTP JSON，复用 httpx + `request_json`）；无数据库迁移（`search_provider` 表已支持密钥、端点、优先级、健康与用量）；不改动 `SearchFailover`、记账代理与任务层。完整依据见 [research.md](research.md)，接口增量见 [contracts/deepseek-search-contract.md](contracts/deepseek-search-contract.md)。

## Technical Context

**Language/Version**: Python ≥ 3.12（后端）；TypeScript 5.x + Vue 3（前端）

**Primary Dependencies**: 既有栈——FastAPI、SQLAlchemy + Alembic、httpx、pywebview、Element Plus。本特性**零新增依赖**（DeepSeek 搜索为标准 JSON HTTP 接口，无需 SDK）。

**Storage**: SQLite；**无迁移**——复用 `search_provider` 既有列（`type_key`、`secret_encrypted`、`endpoint`、`priority`、`used_today`、`health`、`last_error_kind/at`）；`last_error_kind` 为 `String(20)`，新增值 `invalid_request`（15 字符）可容纳。

**Testing**: pytest + respx（适配器离线契约测试，覆盖请求形状/结果映射/错误矩阵/空结果/条数上限）；pytest 路由集成测试（类型注册、预置派生、记账）；vitest（前端失败原因标签与指引文案）；全部离线可跑，不依赖真实密钥与网络。

**Target Platform**: Windows / macOS / Linux 桌面（pywebview 壳 + 本地 FastAPI + SPA）

**Project Type**: desktop-app（三段式单仓：backend / frontend / packaging）

**Performance Goals**: 每个查询一次同步 HTTP 请求；服务商账号级限流约 100 QPS，远高于本产品单用户批量；沿用既有 30s 请求超时（连通测试 15s）；不新增客户端节流。

**Constraints**: 密钥零入库（加密存储、只写不读回、日志/导出脱敏）；默认不请求/不存储网页正文；查询原样透传（不改写检索语法）；空结果视为合法零结果；计费说明以服务商官方公告为准，不承诺长期免费。

**Scale/Scope**: 检索渠道类型 9 → 10（4 需密钥 + 6 免密钥）；单用户桌面、人工触发的小批量检索；单次查询最多返回 50 条。

## Constitution Check

*GATE: Must pass before Phase 0 research. Re-check after Phase 1 design.*

| 原则 | 要求摘要 | 本特性对照 | 结论 |
| --- | --- | --- | --- |
| I. 测试驱动开发 | 红→绿→重构；测试分层齐备 | 先落失败契约测试：请求形状/鉴权头/结果映射（含短摘要缺失兜底、无链接丢弃、条数上限）、错误矩阵（400/401/402/403/408/413/429/5xx/504/网络）、空结果合法；路由测试锁定预置派生与记账；前端测试锁定 `invalid_request` 标签与指引文案 | PASS（按计划） |
| II. 对象与封装 | 领域对象建模；providers 不依赖外部框架与 DB | 新增 `DeepSeekSearchProvider` 实现 `SearchProvider` Protocol 并注册 manifest；`providers/` 保持无 DB 依赖；不触碰 `SearchFailover` 与记账代理；前端仅依赖本地 API 契约 | PASS（按计划） |
| III. 约定大于配置 | 契约同步；零配置发现；默认开箱即用 | 新增渠道 = 实现接口 + 注册 manifest + 在 `providers/search/__init__.py` 登记一行；`/search/presets`、类型校验、表单渲染全部由 registry 派生；契约增量入本特性 `contracts/` 并同步 001 契约 | PASS（按计划） |
| IV. 技术栈限定 | Python/TS+Vue 既定栈；依赖审查 | 零新增第三方依赖（不引入 DeepSeek SDK） | PASS（按计划） |
| V. 密钥零入库 | 凭证只运行时提供、加密存储、脱敏 | 复用既有 `secret_encrypted` 加密列与只写不读回语义；测试使用占位密钥；预置申请地址为公开信息非凭证；不自动读取大模型配置中的密钥 | PASS（按计划） |

**Phase 1 设计后复核**：research.md / data-model.md / contracts 未引入新违反项——关键复核点：① 新增 `ErrorKind.INVALID_REQUEST` 仅为枚举值与 UI 标签，不改数据库结构；② 适配器不读写 DB、不做重试编排，运行时记账仍由 `core/leads` 代理完成；③ 零新依赖决议贯穿适配器与测试；④ 契约测试矩阵覆盖 spec 的 FR-006~FR-016。**复核结论：PASS**。

## Complexity Tracking

> 无违宪项。本节不适用（若实现期出现必须的例外，按宪法 Governance 记录于此）。

## Project Structure

### Documentation (this feature)

```text
specs/007-deepseek-search-channel/
├── plan.md                    # 本文件（/speckit-plan 输出）
├── research.md                # Phase 0 输出：API 事实、适配器/错误/预置决策与依据
├── data-model.md              # Phase 1 输出：无新表；预置、错误值域与映射规则
├── quickstart.md              # Phase 1 输出：验证指南（V1~V6）
├── contracts/
│   └── deepseek-search-contract.md   # 本特性契约增量（请求/响应/错误/预置/测试锁定点）
├── checklists/
│   └── requirements.md        # /speckit-specify 产出（已通过）
└── tasks.md                   # Phase 2 输出（/speckit-tasks 生成，不在本阶段）
```

### Source Code (repository root)

```text
backend/
├── src/saler/
│   ├── providers/
│   │   ├── errors.py                    # +ErrorKind.INVALID_REQUEST（请求不合法）
│   │   └── search/
│   │       ├── __init__.py              # +import saler.providers.search.deepseek
│   │       ├── _common.py               # map_http_error/request_json +可选 status_map 覆盖
│   │       └── deepseek.py              # 新增：DeepSeek 搜索适配器 + manifest + preset
│   └── ...                              # 不触碰 core/leads、api/routes（除测试/文档外）
└── tests/
    ├── contract/
    │   ├── test_search_deepseek.py      # 新增：请求/响应/错误矩阵/空结果/条数上限
    │   └── test_search_presets.py       # 动态遍历（无需改；新增类型自动纳入）
    └── unit/
        └── test_provider_errors.py      # +INVALID_REQUEST 语义/非重试断言（增量）

frontend/
├── src/
│   ├── views/settings/SearchProviders.vue  # +invalid_request 中文标签；指引文案补 DeepSeek
│   └── ...                                  # 表单与列表由 presets 动态渲染，无需新增逻辑
└── tests/
    └── search-providers.test.ts          # +失败原因标签（请求不合法）与指引文案断言

docs/
└── user-guide.md                         # §5.2.2 官方 API 渠道补 DeepSeek 搜索与计费要点

specs/001-sales-tool/contracts/
├── provider-adapters.md                  # §通用约定 +invalid_request；§2 检索 +deepseek 类型
└── local-api.md                          # 检索渠道节注明类型集合由 registry 派生（含 007）
```

**Structure Decision**: 沿用 001 三段式布局，纯增量：适配器落在 `providers/search/deepseek.py`，与既有 Brave/Serper/Tavily 同构；预置元数据与适配器共置；错误枚举扩展在 `providers/errors.py`；前端与文档仅做呈现/说明同步。无数据库迁移、无任务层改动、无新依赖。

## Phase 0 / Phase 1 关键决策摘要

（完整决策与依据见 [research.md](research.md)；数据形状见 [data-model.md](data-model.md)；接口增量见 [contracts/deepseek-search-contract.md](contracts/deepseek-search-contract.md)）

- **接口事实**：`POST https://api.deepseek.com/v1/tools/search`，`Authorization: Bearer <key>`；请求字段 `query`（1–128 字符）、`count`（1–50，默认 10）、`need_content`（默认 false）等；响应 `results[]` 含 `title/url/snippet/summary/date/site_name/authority/rerank_score/content`；计费 5 元/1,000 次成功请求，仅成功且有结果的请求计费；账号级搜索限流约 100 QPS。
- **结果映射**：`snippet = item.snippet or item.summary or ""`；`url` 缺失的条目丢弃；保持服务商返回顺序；`count = max(1, min(count, 50))`；`need_content=False`；不落库扩展字段。
- **查询透传**：查询原样发送，系统不改写 `site:`、`-site:`、`"短语"`、`lang:`、`after:`/`before:` 等语法；若调用方单独传入 `lang` 且查询未含 `lang:`，追加 `lang:<code>`（当前任务层不传，属防御性兼容）；`country` 无文档支持，忽略。
- **错误分类**：新增 `invalid_request`（400/404/413 等未归类 4xx）；408/504→`timeout`；401/403→`auth`；402→`quota`；429→`rate_limit`；5xx→`server`；连接异常→`network`。实现方式为给公共 `map_http_error/request_json` 增加**可选** `status_map` 覆盖参数，既有渠道默认行为不变。
- **空结果纪律**：官方 API 返回空数组 = 合法零结果（不切换、不报错、不写数据）；响应无法解析才判失败。
- **连通测试**：发起一次真实查询（`query="DeepSeek"`，`count=1`），成功时在明细中展示首条结果的标题与链接样例；测试与任务同口径计入 `used_today`；界面提示测试会消耗一次请求。
- **预置元数据**：申请地址 `https://platform.deepseek.com/api_keys`；计费/限流/余额风险文案；市场定位"全球（自研索引；中文与多语言检索）"；接入方式 `official_api`。
- **前端与文档**：失败原因标签补 `invalid_request → 请求不合法`；检索渠道页指引与用户手册列出 DeepSeek；不新增表单字段（密钥字段由 `needs_key` 动态渲染）。
- **测试锁定**：适配器离线契约（respx）覆盖请求形状、结果映射、错误矩阵、空结果、条数上限；路由测试锁定预置派生与记账；前端测试锁定标签/文案；无真实网络与真实密钥依赖。
