# Phase 1 Contract: DeepSeek 搜索检索渠道

**Feature**: `007-deepseek-search-channel` | **Date**: 2026-10-20 | 关联：[provider-adapters.md](../../001-sales-tool/contracts/provider-adapters.md) §2（检索适配器）、[local-api.md](../../001-sales-tool/contracts/local-api.md)（检索渠道节）、[004 契约](../../004-search-channel-expansion/contracts/search-channel-expansion-contract.md)（预置元数据/记账基线）。

本文件定义本特性的契约增量：渠道注册、请求/响应映射、错误矩阵、连通测试、预置元数据与前端呈现。**全部向后兼容**：既有渠道、端点形状、数据库结构与记账语义不变。

---

## 1. 渠道类型注册

| 项 | 约定 |
| --- | --- |
| `type_key` | `deepseek` |
| `kind` | `search` |
| `display_name` | `DeepSeek 搜索（官方 API）` |
| `secret_fields` | `("api_key",)`——需密钥；`needs_key` 由该字段派生 |
| `config_schema` | `api_key` 必填、`format=password` |
| 默认端点 | `https://api.deepseek.com`；渠道行 `endpoint` 为空时使用 |
| 注册方式 | 适配器模块内 `registry.register(MANIFEST)`；`providers/search/__init__.py` 增加导入一行 |
| 类型值域 | 随 `registry.by_kind("search")` 自动扩展；`POST /search/providers` 无需改代码 |

**自定义端点**：渠道行 `endpoint` 视为 Base URL；适配器拼接 `/v1/tools/search`（若端点已以该路径结尾则不重复拼接）。用于代理网关/镜像。

---

## 2. 请求契约

```http
POST {base}/v1/tools/search
Authorization: Bearer <api_key>
Content-Type: application/json
```

```jsonc
{
  "query": "<原始查询词；原样发送，不改写>",
  "count": 50,            // 任务默认 50；max(1, min(count, 50))
  "need_content": false   // 固定 false；不请求网页正文
}
```

| 约束 | 约定 |
| --- | --- |
| `query` | 原样传递；`site:`、`-site:`、`-关键词`、`-"短语"`、`"精确短语"`、`lang:`、`after:`/`before:` 等语法不得改写或拆分 |
| `count` | 入参 1–50；超出上限截断为 50；任务层默认 20；条数不影响计费 |
| `need_content` | 固定 `false`；本迭代不读取 `params` 覆盖 |
| `ori_question` | 不发送（本产品为关键词检索） |
| `localization` | 不发送（桌面端无稳定公网 IP 语义） |
| `lang` | 若调用方传入且查询不含 `lang:`，追加 `lang:<code>`；当前任务层不传，属防御性兼容 |
| `country` | 无文档支持；忽略且不报错 |

**超时**：任务检索沿用 30s；连通测试 15s。

---

## 3. 响应映射契约

成功响应（HTTP 200）：

```jsonc
{
  "results": [
    {
      "rerank_score": 2.1,
      "title": "标题",
      "url": "https://example.com/page",
      "snippet": "短摘要",
      "summary": "长摘要",
      "content": "",
      "site_name": "Example",
      "site_icon": null,
      "date": "2026-10-01T00:00:00Z",
      "authority": 3
    }
  ]
}
```

| 目标 | 规则 |
| --- | --- |
| `SearchItem.title` | `item.title`；缺失 → `""` |
| `SearchItem.url` | `item.url`；空/缺失 → **丢弃该条** |
| `SearchItem.snippet` | `item.snippet` 非空则用之；否则 `item.summary`；否则 `""` |
| 顺序 | 保持 `results[]` 返回顺序，不重排 |
| 扩展字段 | `rerank_score`/`authority`/`date`/`site_name`/`site_icon`/`content`/`summary` **不落库**（`summary` 仅作 snippet 兜底） |
| 空数组 | `results: []` → 返回 `[]`；合法零结果，不判失败、不切换渠道、不写数据 |
| 结构异常 | 非 JSON 或缺少 `results` 数组 → 判失败，不当作零结果 |

---

## 4. 错误矩阵

| HTTP/异常 | `ErrorKind` | 界面标签 | 处置 |
| --- | --- | --- | --- |
| 400 | `invalid_request` | 请求不合法 | 立即失败；不原样重试；检查查询长度/字段 |
| 404 / 413 | `invalid_request` | 请求不合法 | 同上（404 仅 Fetch 场景；413 请求体过大） |
| 401 / 403 | `auth` | 密钥 | 提示检查密钥；切换渠道 |
| 402 | `quota` | 额度 | 提示充值；切换渠道 |
| 408 / 504 | `timeout` | 超时 | 按既有可重试语义退避/切换 |
| 429 | `rate_limit` | 限流 | 按既有退避/切换；不无限重试 |
| 500 / 502 / 503 等 5xx | `server` | 服务端 | 退避/切换 |
| 连接失败/拒绝 | `network` | 网络 | 提示检查网络/代理；切换 |
| 读超时 | `timeout` | 超时 | 同上 |

**实现约定**：

- `ErrorKind` 新增 `INVALID_REQUEST = "invalid_request"`；**不**加入 `RETRYABLE_KINDS`。
- 公共 `map_http_error` / `request_json` 增加可选 `status_map: dict[int, ErrorKind] | None`；DeepSeek 传入 `{400,404,413→invalid_request, 408,504→timeout}`。缺省 `None` 时既有渠道行为不变。
- 错误响应体（OpenAI 兼容 `{error:{message,type,param,code}}`）不直接展示给用户；可截取 `error.message` 作为诊断明细，但不得包含密钥。

---

## 5. 连通测试契约

| 项 | 约定 |
| --- | --- |
| 请求 | `query="DeepSeek"`、`count=1`、`timeout_s=15` |
| 成功且有结果 | `{ok: true, detail: "连接成功：<title> — <url>"}`（样例截断至合理长度） |
| 成功但空结果 | `{ok: true, detail: "连接成功（未返回结果）"}` |
| 失败 | `{ok: false, detail: "[<kind>] <message>"}`，`kind` 同步到行级 `last_test_result`/`last_error_kind` |
| 记账 | 与任务执行同口径：`used_today` +1；成功 `healthy` 并清空最近失败；失败 `failing` + 记录类别/时间 |
| 计费提示 | 前端指引须提示：测试会发起一次真实检索请求，非免费期可能计费 |

---

## 6. 预置元数据契约（`GET /api/v1/search/presets`）

`deepseek` 条目必须包含以下字段（由 manifest 派生）：

```jsonc
{
  "display": "DeepSeek 搜索（官方 API）",
  "endpoint": "https://api.deepseek.com",
  "needs_key": true,
  "note": "5 元/1,000 次成功请求（失败/无结果/超时不收费）；当前免费政策以官方公告为准；搜索限流约 100 次/秒",
  "apply_url": "https://platform.deepseek.com/api_keys",
  "access_mode": "official_api",
  "market": "全球（自研索引；中文与多语言检索）",
  "risk": "按成功请求计费，余额不足将报 402；免费期可能结束，请以官方计费公告为准；密钥与大模型服务通用，请勿泄露"
}
```

- `needs_key` 必须等于 `bool(secret_fields)`，不得在 preset 中手写。
- 需密钥类型 `apply_url` 必须非空（既有契约测试动态断言）。
- `note`/`risk` 不得承诺长期免费或固定价格。

---

## 7. 前端呈现契约

| 项 | 约定 |
| --- | --- |
| 类型列表/信息卡 | 由 `presets` 动态渲染，无需新增分支；选择 `deepseek` 时显示"官方 API"标签、申请地址、note、market、risk 与密钥输入框 |
| 失败原因标签 | `ERROR_KIND_LABELS` 增加 `invalid_request → 请求不合法`；其余映射不变 |
| 指引文案 | 检索渠道页底部说明须列出 DeepSeek 搜索（官方 API，按成功请求计费）；不得出现与当前 10 类型集合矛盾的断言 |
| 测试提示 | 说明"测试会发起一次真实检索请求（非免费期可能计费）" |
| 密钥字段 | 按 `needs_key=true` 呈现；编辑留空保留原密钥（既有行为） |

---

## 8. 契约测试锁定点（TDD 载体）

| 测试 | 断言 |
| --- | --- |
| `backend/tests/contract/test_search_deepseek.py`（新增） | 请求 URL/方法/`Authorization`/`Content-Type`；请求体 `query` 原样、`count` 上限 50、`need_content=false`；结果映射（短摘要缺失用 summary、无 url 丢弃、顺序保持）；空结果 `[]`；错误矩阵 400/404/413/408/504/401/403/402/429/5xx/网络；`test_connection` 样例与空结果分支 |
| `backend/tests/contract/test_search_providers_api.py`（增量） | preset 含 `deepseek` 且字段完整；创建/测试端点接受该类型；测试成功/失败记账 |
| `backend/tests/unit/test_search_common.py`（增量） | `status_map` 覆盖生效；缺省映射不变 |
| `backend/tests/unit/test_provider_errors.py`（增量） | `INVALID_REQUEST` 非可重试；值稳定 |
| `frontend/tests/search-providers.test.ts`（增量） | `last_error_kind=invalid_request` 渲染"请求不合法"；指引含 DeepSeek |
| `backend/tests/contract/test_search_presets.py` | 动态遍历，无需修改；新增类型自动纳入完整性断言 |

---

## 9. 001 契约同步要求（宪法"契约变更必须同步"）

| 目标 | 变更 |
| --- | --- |
| `specs/001-sales-tool/contracts/provider-adapters.md` | 通用错误表增 `invalid_request`；§2 检索类型清单 9→10，补 `deepseek` 端点/鉴权/错误映射/空结果纪律 |
| `specs/001-sales-tool/contracts/local-api.md` | 检索渠道节注明类型集合由 registry 派生（含 007 的 `deepseek`）；无新增端点 |
| `specs/001-sales-tool/quickstart.md` | 检索前置说明补 DeepSeek 搜索（官方 API，按成功请求计费） |
| `docs/user-guide.md` | §5.2.2 官方 API 行补 DeepSeek 搜索与计费要点 |
