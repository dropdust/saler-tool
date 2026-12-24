# Implementation Plan: 检索渠道每日调用上限

**Branch**: `011-search-provider-daily-limit` | **Spec**: [spec.md](./spec.md)

## 方案
在 `backend/src/saler/core/leads/search_setup.py` 的 `resolve_search_chain` 中，读取每个启用渠道的 `params.daily_limit`；若 `used_today_date` 为今天且 `used_today >= daily_limit`，跳过该渠道。`used_today` 由现有记账逻辑（每次调用尝试累加、按日重置）维护，限额按尝试次数保守控制。

## 验证
- 新增 `backend/tests/integration/test_search_daily_limit.py`：超限跳过并回退、未超限正常调用、昨日用量不限制。
- 运行 pytest 全量单元/相关集成测试。
