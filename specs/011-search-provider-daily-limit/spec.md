# Feature Specification: 检索渠道每日调用上限

**Feature Branch**: `011-search-provider-daily-limit`  
**Created**: 2026-12-24

## 背景
DeepSeek 搜索为按次计费（5 元/1000 次成功请求）。接入 API key 后需要控制每日调用量，超限自动回退到免费渠道（百度网页解析等），避免成本失控。

## User Story 1 - 按日限额保护付费渠道 (P1)
渠道配置 ``params.daily_limit`` 为正整数时，当日尝试次数达到上限后，该渠道不再进入检索链；任务自动使用后续渠道。未配置或 0 表示不限制。

**验收**
1. 渠道当日已用次数 ≥ daily_limit → resolve_search_chain 跳过该渠道。
2. 渠道当日已用次数 < daily_limit 或日期为昨日 → 正常进入检索链。
3. 未配置 daily_limit → 行为与现状一致。
4. 跳过限额渠道不报错，若后续渠道可用则检索正常返回。

## Functional Requirements
- **FR-001**: 检索链构建时按 `params.daily_limit` 跳过当日已达上限的渠道。
- **FR-002**: 限额仅影响 resolve_search_chain 构建的运行时链；手动“测试连接”仍可直接测试渠道。
- **FR-003**: 无 daily_limit 配置时行为不变。

## Success Criteria
- 新增单测覆盖超限跳过、未超限命中、跨日重置三种情况，全部通过；现有测试不回归。
