# Phase 0 Research: 新增 DeepSeek 搜索检索渠道

**Feature**: `007-deepseek-search-channel` | **Date**: 2026-10-20 | 上游：[spec.md](spec.md) / [plan.md](plan.md)

本文件记录接入 DeepSeek 官方搜索接口的事实依据与关键决策。接口事实以官方文档为准（读取日期 2026-10-20）：<https://api-docs.deepseek.com/zh-cn/guides/search>。

---

## R1. DeepSeek 搜索 API 事实

| 项 | 事实 |
| --- | --- |
| 端点 | `POST https://api.deepseek.com/v1/tools/search`（Base URL：`https://api.deepseek.com`） |
| 鉴权 | `Authorization: Bearer <DeepSeek API Key>`；`Content-Type: application/json` |
| 请求字段 | `query`（必填，1–128 个 Unicode 字符，不可全空白）；`count`（可选，1–50，默认 10）；`ori_question`（可选，1–128 字符）；`localization`（可选，传入 IP 以优先本地化结果）；`need_content`（可选，默认 false；true 时返回网页正文） |
| 检索语法 | `site:`、`-site:`、`-关键词`、`-"短语"`、`"精确短语"`、`lang:zh,en`、`after:2025`/`after:2025-01-01`、`before:2026`/`before:2026-06-01`，可组合 |
| 响应 | 顶层 `results[]`；条目含 `rerank_score`（0–3）、`title`、`url`、`snippet`（约 100–200 字符）、`summary`（约 600–800 字符）、`content`、`site_name`（可 null）、`site_icon`（可 null）、`date`（UTC RFC 3339，可 null）、`authority`（0–4，-1 未知） |
| 计费 | 5 元 / 1,000 次**成功请求**；仅 HTTP 200 且 `results` 非空的请求计费；失败、无结果、超时不收费；`count` 不改变单次价格 |
| 限流 | Search 每账号约 100 QPS（与 API Key 数量无关）；超限返回 429 |
| 流式 | 文档未声明支持流式；与 `/chat/completions` 独立，仅共用 Base URL 与 Bearer 鉴权 |
| 错误码 | 400 请求不合法、401 密钥缺失/无效、402 余额不足、403（Fetch 安全策略）、404（Fetch 无内容）、408 读取请求体超时、413 请求体过大、429 超 QPS、500 服务端错误、504 下游超时；错误体为 OpenAI 兼容 `{error:{message,type,param,code}}` |

**结论**：这是一个标准同步 JSON HTTP 接口，复用现有 httpx 适配器模式即可；无 SDK、无流式、无分页/游标。

---

## R2. 适配器落地方式

**决策**：新增 `backend/src/saler/providers/search/deepseek.py`，实现 `SearchProvider` Protocol，并在 `providers/search/__init__.py` 增加一行导入完成注册。

- `type_key = "deepseek"`；`DEFAULT_BASE = "https://api.deepseek.com"`；请求 URL 为 `{base}/v1/tools/search`（若用户自定义端点已以 `/v1/tools/search` 结尾则不重复拼接）。
- 复用 `_common.build_client`（`trust_env=False`、显式代理）与 `request_json`（异常/状态码统一映射）；零新增依赖。
- 请求体：`{"query": query, "count": max(1, min(count, 50)), "need_content": False}`；不传 `ori_question`（本产品是关键词检索，不是问答）与 `localization`（桌面端无稳定公网 IP 语义）。
- 结果映射：`SearchItem(title=item.get("title", ""), url=item.get("url", ""), snippet=item.get("snippet") or item.get("summary") or "")`；`url` 为空的条目丢弃；保持返回顺序。
- 扩展字段（`date`、`site_name`、`authority`、`rerank_score`、`content`）本迭代不落库——与既有候选数据模型保持一致（FR-011）。
- `lang`：若调用方单独传入且查询中不含 `lang:`，追加 `lang:<code>`；当前任务层只传 `query`/`count`，此为防御性兼容。`country` 无文档支持，忽略且不报错。
- `params` 渠道级参数暂不读取（与 Serper/Tavily 同构）；未来如需暴露 `need_content` 或 `ori_question` 再扩展。

**备选方案**：
- 引入 DeepSeek SDK：否决——本接口是普通 HTTP，SDK 会新增依赖且无收益。
- 走 `/chat/completions` 工具调用：否决——官方已将 Search 列为独立端点；用聊天模型包装会引入模型费用与不确定性。
- 网页解析 DeepSeek 搜索页：否决——官方 API 已提供结构化结果，网页解析只会增加风控与维护成本。

---

## R3. 错误分类与 `invalid_request`

**决策**：新增 `ErrorKind.INVALID_REQUEST = "invalid_request"`，并在公共 `map_http_error` / `request_json` 增加**可选** `status_map` 覆盖参数；DeepSeek 适配器传入：

```text
400, 404, 413 → invalid_request
408, 504       → timeout
401, 403       → auth（默认映射）
402            → quota（默认映射）
429            → rate_limit（默认映射）
其余 5xx        → server（默认映射）
连接/读超时异常 → network / timeout（默认映射）
```

- `INVALID_REQUEST` 不加入 `RETRYABLE_KINDS`（请求不合法不应原样重试）。
- `status_map` 缺省为 `None`，既有渠道的 401/402/403/429/5xx 映射与测试行为完全不变。
- `last_error_kind` 列为 `String(20)`，`invalid_request`（15 字符）可存储，无需迁移。
- 前端 `ERROR_KIND_LABELS` 增加 `invalid_request: '请求不合法'`；未知类别仍按原样显示（兜底不变）。

**理由**：spec FR-014 要求把"请求不合法"与"密钥无效"区分开；现有通用映射把 400/408 归入 `auth`，会误导用户排查密钥。

**备选方案**：把 400 继续归为 `auth` 并在 detail 中说明——否决，界面标签仍显示"密钥"，违反 FR-014。新增独立错误类别是最小且语义正确的改动。

---

## R4. 预置元数据（manifest.preset）

**决策**：随适配器 manifest 注册以下预置（`/search/presets` 自动派生，前端零改动即可见）：

| 字段 | 值 |
| --- | --- |
| `display` | `DeepSeek 搜索（官方 API）` |
| `endpoint` | `https://api.deepseek.com` |
| `needs_key` | 派生为 `true`（`secret_fields=("api_key",)`） |
| `note` | `5 元/1,000 次成功请求（失败/无结果/超时不收费）；当前免费政策以官方公告为准；搜索限流约 100 次/秒` |
| `apply_url` | `https://platform.deepseek.com/api_keys` |
| `access_mode` | `official_api` |
| `market` | `全球（自研索引；中文与多语言检索）` |
| `risk` | `按成功请求计费，余额不足将报 402；免费期可能结束，请以官方计费公告为准；密钥与大模型服务通用，请勿泄露` |

**申请地址依据**：DeepSeek 官方文档未单列密钥管理页，社区/第三方接入指南一致指向 `https://platform.deepseek.com/api_keys`（创建后仅显示一次，需立即保存）。该地址为公开信息，非凭证。

**文案原则**：用户所述"目前免费"按推广期/免费额度理解；预置文案写明"以官方公告为准"，不承诺长期免费（FR-019）。

**备选方案**：预置里不写价格，只给申请链接——否决，用户明确关心"1000 次 5 元"的计费口径，决策要点应一屏可见（004 已建立该呈现模式）。

---

## R5. 连通测试

**决策**：`test_connection()` 发起一次真实检索：`query="DeepSeek"`、`count=1`、`timeout_s=15`。

- 成功且有结果：`TestResult(ok=True, detail="连接成功：<title> — <url>")`，满足 spec P1"返回真实结果样例"。
- 成功但零结果：`TestResult(ok=True, detail="连接成功（未返回结果）")`——官方 API 的空结果不是失败。
- 失败：沿用既有 `[{kind}] {message}` 格式。
- 测试与任务同口径计入 `used_today`；路由层已实现，无需改动；界面提示"测试会发起一次真实请求"（前端指引文案）。

**理由**：官方 API 的"连接成功"若只返回空列表，用户无法判断是网络通了还是查询无结果；展示首条样例更有说服力，且不改变接口形状。

---

## R6. 前端与文档

**决策**：

- `SearchProviders.vue`：仅在 `ERROR_KIND_LABELS` 增加 `invalid_request: '请求不合法'`；页面底部指引补 DeepSeek 搜索（官方 API，按成功请求计费）。表单、列表、预置信息卡全部由 `/search/presets` 动态渲染，无需新增分支。
- `docs/user-guide.md` §5.2.2：官方 API 行补"DeepSeek 搜索（新）"，并补一句计费要点（5 元/1,000 次成功请求；失败/无结果不收费；以官方公告为准）。
- `crawl.py` 409 文案已为"官方 API 或免密钥网页渠道均可"，无需改动；检查不出现与 10 类型矛盾的断言。

**理由**：宪法"约定大于配置"——新增渠道不要求前端改表单；只改用户可见的说明与错误标签。

---

## R7. 测试策略（TDD 载体）

**新增/更新测试**：

| 测试 | 断言 |
| --- | --- |
| `backend/tests/contract/test_search_deepseek.py`（新增） | ① 请求 URL/方法/`Authorization: Bearer`/`Content-Type`；② 请求体 `query` 原样、`count` 上限截断到 50、`need_content=False`；③ 结果映射（title/url/snippet，短摘要缺失用 summary 兜底，无 url 丢弃，顺序保持）；④ 空 `results` 返回 `[]`；⑤ 错误矩阵 400/404/413→`invalid_request`、408/504→`timeout`、401/403→`auth`、402→`quota`、429→`rate_limit`、500→`server`；⑥ 连接异常→`network`；⑦ `test_connection` 成功明细含首条样例 |
| `backend/tests/contract/test_search_providers_api.py`（增量） | `GET /search/presets` 含 `deepseek` 且完整字段；`POST /search/providers` 接受 `deepseek`；`POST /search/providers/{id}/test` 记账（成功/失败） |
| `backend/tests/unit/test_search_common.py`（增量） | `status_map` 覆盖生效；缺省时既有映射不变 |
| `frontend/tests/search-providers.test.ts`（增量） | `last_error_kind=invalid_request` 渲染"请求不合法"；指引文案含 DeepSeek |
| `backend/tests/contract/test_search_presets.py` | 动态遍历，无需修改；新增类型自动纳入完整性断言 |

**测试数据**：respx 合成响应，不包含真实密钥；示例密钥为 `sk-placeholder`；所有测试离线可跑。

---

## R8. 运行时记账与计费口径

**决策**：不改记账语义。`used_today` 继续按**每次渠道调用尝试**计数（含失败与手动测试），与 004 契约一致；DeepSeek 的计费口径（仅成功且有结果的请求计费）在预置 `note` 中说明，不改变既有统计。

**理由**：
- 改统计语义会影响所有渠道，超出本特性范围（宪法"最小改动/约定优先"）。
- 用户需要的是"知道用量与计费规则"，而非让本地计数精确复刻服务商账单；预置文案已明确两者差异。
- 若未来需要账单级统计，应作为独立特性设计（按成功/失败分列），不在本次偷偷改变口径。

---

## R9. 空结果与计费

**决策**：`results=[]` 返回 `[]`，视为合法零结果；不抛错、不触发故障转移、不写候选数据。服务商对空结果不收费（官方文档），与本地 `used_today` +1 的差异由预置文案说明。

**理由**：官方 API 明确区分"无结果"与"失败"；把空结果当失败会导致任务误暂停与不必要的渠道切换。

---

## R10. 备选方案与放弃理由（汇总）

| 备选 | 结论 | 理由 |
| --- | --- | --- |
| 自动复用 DeepSeek LLM 配置中的密钥 | 放弃 | 跨模块读取凭证扩大攻击面；用户只需粘贴一次，界面已说明可复用同一把密钥 |
| 把 DeepSeek 接入为 LLM 的"联网搜索"参数 | 放弃 | 官方提供独立 Search 端点；聊天模型包装会引入模型费用与不可控输出 |
| 请求 `need_content=true` 并存储正文 | 放弃 | 本产品只需标题/链接/摘要；正文体积大、含隐私风险，且不影响计费（按请求计费），无收益 |
| 对结果按 `rerank_score`/`authority` 二次过滤 | 放弃 | 服务商已排序；额外阈值可能误删有效结果，且既有候选模型无分数字段 |
| 为 DeepSeek 单独建表/加列 | 放弃 | `search_provider` 已具备全部字段；新增类型是纯数据 |
| 新增 `invalid_request` 之外的错误类别 | 放弃 | 现有类别已覆盖其余情形；只补缺失的一类，避免值域膨胀 |

---

## R11. 风险与缓解

| 风险 | 影响 | 缓解 |
| --- | --- | --- |
| 免费政策/价格调整 | 预置文案过时 | 文案写明"以官方公告为准"；申请/计费页可一键打开；不承诺长期免费 |
| 余额不足（402） | 检索失败 | 归类 `quota` 并自动切换；全部失败时任务暂停提示充值 |
| 密钥与大模型共用 | 泄露风险扩散 | 复用既有加密存储与脱敏；界面提示勿泄露；不自动读取 LLM 密钥 |
| 查询超过 128 字符 | 400 请求不合法 | 归为 `invalid_request` 并给出可读提示；不误报密钥问题 |
| 100 QPS 账号级限流 | 高频任务被 429 | 本产品单用户低并发，远低于上限；429 归为 `rate_limit` 并切换 |
| 状态码映射回归 | 既有渠道错误类别变化 | `status_map` 为可选参数，缺省行为不变；新增单元测试锁定 |
| 结果字段缺失/结构异常 | 解析失败或空结果 | 无 url 条目丢弃；整体不可解析按失败处理，不写入脏数据 |

---

## R12. 契约与文档同步清单

| 目标 | 变更 |
| --- | --- |
| `specs/007-deepseek-search-channel/contracts/deepseek-search-contract.md` | 新增：请求/响应映射、错误矩阵、预置元数据、测试行为、测试锁定点 |
| `specs/001-sales-tool/contracts/provider-adapters.md` | §通用约定 +`invalid_request`；§2 检索：类型清单 9→10，补 `deepseek` 接入方式与错误映射 |
| `specs/001-sales-tool/contracts/local-api.md` | 检索渠道节注明类型集合由 registry 派生（含 007 的 `deepseek`）；无需新增端点 |
| `specs/001-sales-tool/quickstart.md` | 检索前置说明补 DeepSeek 搜索（官方 API，按成功请求计费） |
| `docs/user-guide.md` | §5.2.2 官方 API 行补 DeepSeek 搜索与计费要点 |
| `specs/007-deepseek-search-channel/quickstart.md` | 新增验证指南 V1~V6 |
