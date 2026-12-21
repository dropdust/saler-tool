# Tasks: 修复联系方式抽取正则灾难性回溯导致挖掘任务卡死

**Branch**: `009-fix-email-regex-redos` | **Spec**: [spec.md](./spec.md) | **Plan**: [plan.md](./plan.md)

## Phase 1: 测试先行

- [X] T358 [US1] 新增对抗性性能测试（红）：在 `backend/tests/unit/test_extractor.py` 增加 1.5MB 级输入（连续字母、`a.` 重复、超长 local+`@`+域名、连续空白）调用 `extract_contacts`，断言耗时 ≤ 2s；用 `time.perf_counter()` 计时，断言正常邮箱仍可抽取 per FR-001/002/004 / SC-001
- [X] T359 [US2] 新增行为回归断言：句末句号邮箱、反混淆 `info (at) acme (dot) de`、无效 `bad@domain`/`x@y.12`/`user@domain..com`、大写邮箱规范化 per FR-003 / SC-002

## Phase 2: 修复实现

- [X] T360 [US1] 修复 `EMAIL_RE`：改为 `(?<![A-Za-z0-9._%+\-])[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}` per FR-001
- [X] T361 [US1] 修复 `OBS_AT` / `OBS_DOT`：使用 `(?<!\s)\s*+...\s*+` 占有量词 + 后行边界 per FR-002

## Phase 3: 验证与收口

- [X] T362 运行 `pytest backend/tests/unit/test_extractor.py` 与全量单测，确认全绿 per SC-002
- [ ] T363 重启 saler-tool 服务并 `jobs continue 15`，观察 15 分钟以上无卡死、进度继续推进 per SC-003
