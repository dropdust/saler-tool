# Phase 1 Data Model: 新增 DeepSeek 搜索检索渠道

**Feature**: `007-deepseek-search-channel` | **Date**: 2026-10-20 | 上游：[spec.md](spec.md) / [research.md](research.md)

本特性**不新增实体、不新增数据库表、不新增列、无 Alembic 迁移**。新增的是一个检索渠道类型及其预置元数据、一个错误类别值，以及既有无状态数据结构上的映射规则。

---

## 1. 检索渠道行（既有 `search_provider` 表，复用）

| 字段 | 类型 | 本特性取值/约束 |
| --- | --- | --- |
| `id` | int PK | 不变 |
| `type_key` | string(30) | 新值 `deepseek`（第 10 个渠道类型） |
| `name` | string(100) | 用户命名，默认可为"DeepSeek 搜索（官方 API）" |
| `secret_encrypted` | EncryptedText \| null | 存储 DeepSeek 平台 API 密钥；加密、只写不读回；编辑留空保留原值 |
| `endpoint` | text \| null | 留空 = `https://api.deepseek.com`；可覆盖为代理网关/镜像 |
| `priority` | int | 沿用既有语义：数字小者先调用 |
| `enabled` | bool | 沿用 |
| `params` | JSON | 本适配器暂不读取（与 Serper/Tavily 一致） |
| `used_today` / `used_today_date` | int / string(10) | 沿用按日重置的尝试计数（成功、失败、手动测试均 +1） |
| `health` | string(20) | `unknown` / `healthy` / `failing`，沿用状态机 |
| `last_test_at` / `last_test_result` | datetime / text | 沿用；手动测试写入 |
| `last_error_kind` | string(20) \| null | 新增取值 `invalid_request`（15 字符，列宽足够） |
| `last_error_at` | datetime \| null | 沿用 UTC 时间 |

**关系**：一个渠道行对应一个运行时适配器实例；候选域名（既有 `domain` 实体）通过 `source` 字段记录渠道标识、通过命中记录关联查询词。本特性不改关系。

**迁移结论**：无 schema 变更，不需要 Alembic 版本文件。

---

## 2. 预置元数据（随 manifest 注册，不落库）

来源：`providers/search/deepseek.py` 的 `ProviderManifest.preset`；`GET /api/v1/search/presets` 由 registry 派生。

| 字段 | 值 | 约束 |
| --- | --- | --- |
| `display` | `DeepSeek 搜索（官方 API）` | 取自 `manifest.display_name` |
| `endpoint` | `https://api.deepseek.com` | 非空 |
| `needs_key` | `true` | 派生自 `secret_fields`，不手写 |
| `note` | `5 元/1,000 次成功请求（失败/无结果/超时不收费）；当前免费政策以官方公告为准；搜索限流约 100 次/秒` | 非空；不承诺长期免费 |
| `apply_url` | `https://platform.deepseek.com/api_keys` | 需密钥类型必须非空 |
| `access_mode` | `official_api` | 枚举值 |
| `market` | `全球（自研索引；中文与多语言检索）` | 非空 |
| `risk` | `按成功请求计费，余额不足将报 402；免费期可能结束，请以官方计费公告为准；密钥与大模型服务通用，请勿泄露` | 非空 |

**config_schema**：`{"type":"object","properties":{"api_key":{"type":"string","title":"API 密钥","format":"password"}},"required":["api_key"]}`；`secret_fields=("api_key",)`。

---

## 3. 错误类别值域（`ErrorKind` 枚举）

新增值：

| 值 | 含义 | 可重试 | UI 标签 |
| --- | --- | --- | --- |
| `invalid_request` | 请求不合法（查询为空/超长、字段非法、请求体过大等） | 否 | 请求不合法 |

既有值在本特性中的映射（不改变其他渠道行为）：

| HTTP/异常 | 归类 |
| --- | --- |
| 400 / 404 / 413 | `invalid_request` |
| 401 / 403 | `auth` |
| 402 | `quota` |
| 408 / 504 | `timeout` |
| 429 | `rate_limit` |
| 500 / 502 / 503 等 5xx | `server` |
| 连接失败/拒绝 | `network` |
| 读超时 | `timeout` |

实现约束：通过 `map_http_error(..., status_map=...)` / `request_json(..., status_map=...)` 的可选覆盖参数实现；缺省 `None` 时保持既有映射。

---

## 4. 检索结果条目（瞬态，不新增表）

字段映射（来源：DeepSeek `results[]` → 既有 `SearchItem`）：

| `SearchItem` 字段 | 来源 | 规则 |
| --- | --- | --- |
| `title` | `item.title` | 缺失时为空字符串 |
| `url` | `item.url` | 空/缺失 → 丢弃该条；必须为直达链接 |
| `snippet` | `item.snippet`，缺失时 `item.summary` | 两者都缺失 → 空字符串 |

**不落库字段**：`rerank_score`、`authority`、`date`、`site_name`、`site_icon`、`content`、`summary`（仅作为 snippet 兜底来源）。结果顺序保持服务商返回顺序。

**验证规则**：

- `query`：1–128 个 Unicode 字符且非全空白；超出时由服务商返回 400 → `invalid_request`，系统给出可读提示，不写入数据。
- `count`：请求值限制在 1–50；任务层默认 20；超出上限截断且不报错。
- `need_content`：固定 `false`，不请求正文。
- 空 `results[]`：合法零结果（`[]`），不判失败、不触发故障转移、不写数据。
- 响应非 JSON / 缺少 `results` 数组：判失败（`server`/解析异常），不当作零结果。

---

## 5. 运行时状态机（沿用既有语义）

```text
渠道调用尝试（任务或手动测试）
 ├─ 成功（含空结果） ──▶ health=healthy；last_error_kind/at 清空；used_today +1
 └─ 失败（ProviderError） ──▶ health=failing；last_error_kind=kind；last_error_at=UTC now；used_today +1
```

- 空结果属于"成功"，但服务商不计费；`used_today` 仍按本地尝试口径 +1（预置 note 已说明差异）。
- 故障转移由 `SearchFailover` 在渠道链上执行；本特性不改动其逻辑。
- 手动测试与任务执行同口径记账（既有路由/代理已实现）。

---

## 6. 实体关系（文字）

```text
SearchProvider 1 ──< 运行时适配器实例（按 priority 组成 SearchFailover 链）
SearchProvider 1 ──< 候选域名（domain.source = 渠道 type_key / 名称）
候选域名 1 ──< 检索命中记录（query 词 + 任务 + 首次命中时间；既有）
SearchItem（瞬态） ──▶ 候选域名（title/snippet/url）
```

本特性只新增 `SearchProvider.type_key = "deepseek"` 这一数据取值与 `ErrorKind.INVALID_REQUEST` 值；其余结构不变。

---

## 7. 测试数据形状（respx 合成）

```jsonc
// POST https://api.deepseek.com/v1/tools/search → 200
{
  "results": [
    {
      "rerank_score": 2.1,
      "title": "示例结果",
      "url": "https://example.com/page",
      "snippet": "短摘要",
      "summary": "长摘要……",
      "content": "",
      "site_name": "Example",
      "site_icon": null,
      "date": "2026-10-01T00:00:00Z",
      "authority": 3
    },
    {
      "title": "无摘要结果",
      "url": "https://example.org/x",
      "snippet": "",
      "summary": "长摘要兜底",
      "content": ""
    }
  ]
}
```

- 空结果样本：`{"results": []}`。
- 错误样本：`{"error": {"message": "Insufficient Balance", "type": "insufficient_balance", "param": null, "code": "402"}}`（状态码 402）。
- 所有测试使用占位密钥（如 `sk-placeholder`），不含真实凭证。
