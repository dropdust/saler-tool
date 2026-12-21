# Feature Specification: 修复联系方式抽取正则灾难性回溯导致挖掘任务卡死

**Feature Branch**: `009-fix-email-regex-redos`

**Created**: 2026-12-21

**Status**: Draft

**Input**: 2026-12-21 续跑任务 #15 两次在 fetch 阶段卡死：本地 API 无响应、单线程 CPU 100%，任务被启动对账收口为 interrupted。SIGUSR1 堆栈显示阻塞点位于 `extractor.py:182`（`EMAIL_RE.finditer(corpus)`）；排查发现 `OBS_AT` / `OBS_DOT` 的 `\s*` 前缀同样存在二次方回溯风险。

## User Scenarios & Testing *(mandatory)*

### User Story 1 - 挖掘任务遇到异常长文本页面不再卡死 (Priority: P1)

续跑或新建挖掘任务在 fetch 阶段处理任意页面时，即使页面正文包含超长连续字符、大量点号或空白，联系方式抽取也应在有界时间内完成，不再出现本地 API 无响应、CPU 打满、任务被对账收口为 interrupted 的情况。

**Why this priority**: 任务卡死会直接中断整次挖掘，并导致 API 不可用，是本次故障的直接原因。

**Independent Test**: 构造 1.5MB 级别的对抗性文本喂给 `extract_contacts`，断言在 2 秒内返回；正常页面抽取结果不变。

**Acceptance Scenarios**:

1. **Given** 一段 1.5MB 的连续字母文本（无 @），**When** 执行联系方式抽取，**Then** 在 2 秒内完成且不产生邮箱。
2. **Given** 一段 1.5MB 的 "a." 重复文本或超长 local 部分 + @ + 域名文本，**When** 执行抽取，**Then** 在 2 秒内完成。
3. **Given** 一段 1.5MB 的连续空白文本（含大量空格/换行），**When** 执行反混淆替换与抽取，**Then** 在 2 秒内完成。
4. **Given** 一次正在运行的任务遇到上述页面，**When** 该页面处理完成，**Then** 任务继续处理后续域名，不出现卡死/中断。

---

### User Story 2 - 邮箱与反混淆匹配行为保持兼容 (Priority: P2)

修复不能改变正常页面的联系方式抽取结果：`user@example.com`、`a.b+tag@sub.domain.co.uk`、句末带句号的 `sales@example.com.`、`info (at) acme (dot) de` 等仍按原逻辑抽取。

**Why this priority**: 抽取结果是挖掘的核心产出，修复不得引入漏采或错采。

**Independent Test**: 现有 `test_extractor.py` 全部通过，并补充句末标点、反混淆、无效域名等回归断言。

**Acceptance Scenarios**:

1. **Given** 文本 `Contact us at sales@example.com.`，**When** 抽取，**Then** 得到 `sales@example.com`（不含句号）。
2. **Given** 文本 `info (at) acme (dot) de`，**When** 反混淆并抽取，**Then** 得到 `info@acme.de`。
3. **Given** `bad@domain`、`x@y.12`、`user@domain..com`，**When** 抽取，**Then** 不产生邮箱。
4. **Given** 正常邮箱 `USER@EXAMPLE.COM`，**When** 抽取，**Then** 规范化得到 `user@example.com`。

### Edge Cases

- 文本开头/换行后紧邻 `(at)` 的反混淆仍应生效。
- 超长 local 部分（数十万字符）后紧跟 `@` 时不得反复扫描。
- 大量连续空白（空格/制表/换行）不触发 `OBS_AT` / `OBS_DOT` 回溯。
- 域名含双点（`user@domain..com`）视为无效邮箱（允许与旧实现有差异）。 

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: 联系方式抽取使用的邮箱正则 MUST 在长文本/对抗性输入上保持线性或有界耗时，不得出现灾难性回溯。
- **FR-002**: 反混淆正则 `OBS_AT` / `OBS_DOT` MUST 在大量空白输入上有界耗时。
- **FR-003**: 修复后 `extract_contacts` 对正常邮箱与反混淆结果的抽取行为 MUST 与修复前一致（句末句号、大小写、子域名、带 +tag 邮箱等）。
- **FR-004**: 必须新增覆盖对抗性输入的单元测试，断言在合理时限（≤2s / 1.5MB 文本）内返回。
- **FR-005**: 不得改动任务断点与续跑状态机；修复仅涉及抽取层正则。

### Key Entities

- **EMAIL_RE**: 邮箱文本匹配正则（`backend/src/saler/core/leads/extractor.py`）。
- **OBS_AT / OBS_DOT**: 反混淆替换正则（同上）。

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: 1.5MB 对抗性文本（连续字母、重复 "a."、超长 local、连续空白）抽取耗时均 ≤ 2 秒（修复前表现为 CPU 100% 卡死数分钟以上）。
- **SC-002**: `backend/tests/unit/test_extractor.py` 及现有单元测试全部通过。
- **SC-003**: 任务 #15 续跑可越过此前卡死位置继续推进，无新增卡死/中断。

## Assumptions

- 项目使用 Python 3.13，支持后行断言与占有量词。
- 页面正文最大 1.5MB（`FetchResult.text[:max_bytes]`），以该规模作为性能验证上界。
- 不改变抽取接口签名与调用方遍历方式。
