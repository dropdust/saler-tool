# Quickstart: 统一任务中心与任务后台化

**Feature**: `005-task-center` | **Date**: 2026-10-14

本文件是**验证指南**：如何运行本特性并按用户故事逐条验证。数据形状见 [data-model.md](data-model.md)；接口约定见 [contracts/task-center-contract.md](contracts/task-center-contract.md)；通用环境前提与打包流程沿用 [001 quickstart §1–§3](../001-sales-tool/quickstart.md)。

## 1. 运行与测试

```bash
# 开发形态（后端 + 前端 dev）
cd backend && uv run uvicorn saler.api.dev:app --reload --port 8620
cd frontend && pnpm dev                                   # http://localhost:5173

# 验收形态（构建产物 + 无窗服务 + headless Chrome CDP，沿用本机验收配方）
cd frontend && pnpm build
cd backend && SALER_DATA_DIR=/tmp/saler-accept-005 uv run python -m saler.desktop --server --port 8620

# 自动化测试（离线可跑，无真实外网依赖）
cd backend && uv run pytest tests/unit/test_jobs_reconcile.py tests/unit/test_jobs_catalog.py \
    tests/contract/test_jobs_api.py tests/integration/test_us2_crawl_flow.py tests/integration/test_sse_flow.py
cd frontend && pnpm test && pnpm lint                     # job-center-store / task-center / dialog-background + 全量
```

> **前提声明**：V1~V4 的挖掘/扩充等真实任务需要已配置检索渠道与（或）大模型服务；不可达时用假 Provider/离线样本走自动化层验证（§2 各场景注明）。任务在服务进程内执行——**退出即中断**是设计边界（spec Assumptions），V4 正是验证该边界下的状态真实性。

## 2. 验证场景

### V1 全局任务中心：随处可看、可离开页面（US1 / FR-001~008 / SC-001/002）

前置：配置检索渠道；种子库有 ≥1 条已采纳待执行种子。步骤：① 在「客户线索挖掘」页启动一次挖掘（小参数：并发 2、单站间隔 1s）；② **立即切到其它页面**（种子列表、设置等），核对顶栏徽标计数出现；③ 展开任务抽屉：核对名称/类型/状态/阶段/进度/已耗时持续更新；④ 执行暂停 → 核对抽屉与挖掘页监控卡片两处一致 → 恢复（进度不回退）；⑤ 点击条目跳转核对到达挖掘任务页并自动处于监控态；⑥ **刷新页面**（F5）→ 核对抽屉与页面自动恢复展示该任务，未做任何"监控"操作；⑦ 断开重连验证（可选：kill -HUP 服务或断网恢复）核对进度以快照补齐、不回退。

预期：SC-001（≤5s 徽标可见、零手动监控）、SC-002（刷新后 0 操作恢复）；两处状态无矛盾（FR-008）；暂停/恢复与既有页内控制同口径（FR-003）。

**验收结论（T237，2026-10-14）**：✅ 通过（headless Chrome CDP 真实点击流——构建产物 + `--server` + 临时数据目录 + 真实 DDG 渠道/24 条种子；多次运行合并取证，全部为真 UI 断言）：
- 顶栏入口与徽标计数（badge=1→2）、切到种子库后运行状态仍可见、抽屉内名称/状态/进度（检索 a/b 条种子）/耗时（时区修复后 0 秒/7 秒/28 秒/38 秒均为真实值）、「查看」跳转 `#/leads/jobs`（FR-001/002/004、SC-001）；
- 抽屉暂停 → 页内监控卡片同源「已暂停」→ 页内恢复且进度不回退（FR-003/008）；
- 刷新页面自动恢复：运行中 → 徽标计数恢复 + 挖掘页自动恢复监控；已完成 → 「最近完成」组回看；全程 0 手动操作（FR-006、SC-002）；
- 同类活跃任务提示（弹窗内「已有进行中的挖掘任务（#N）」）；多任务并行徽标 ≥2 与取消后计数回落、操作无错误提示（V5①/②、FR-011 页面侧）；
- 页面无 JS 异常、无 console.error。
- **验收发现并修复一处真实缺陷**：服务端时间戳为 SQLite 朴素 UTC（无时区后缀，如 `2026-10-14T05:45:34.74`），JS `Date.parse` 按本地时区解释——耗时显示 +8 小时、24h 窗口过滤偏移；`parseServerTime` 统一无后缀按 UTC 解析（TDD 红→绿 2 项，全量 121 passed）。
- **环境注记（非应用缺陷，供复验者参考）**：headless Chrome 连续多轮验收会累积三类环境压力——僵尸标签页长连 SSE 占满同源 6 连接、大量历史任务令本地服务连接池出现等待（写端点 3~30s）、`Page.captureScreenshot` 偶发冻结渲染主线程数十秒；三者都会让页面请求间歇性迟滞。最小化探针证实应用传输层正常（同一环境下一次 POST 全程 20ms）。桌面单窗口常态（≤3 活跃任务）不受影响。验收流程以「全新 Chrome 实例 + 先清理遗留任务 + 流程内不截图」规避，脚本：`/tmp/saler-accept-005/run-accept.sh`（含说明）。

### V2 对话框任务「转入后台」（US2 / FR-009~013 / SC-003/004）

前置：配置大模型服务（不可达时以假 Provider 走 `dialog-background.test.ts` 等价验证）。步骤：对 4 个对话框动作逐一执行——AI 扩充、种子翻译、内容起草、主题级多语言：① 启动任务 → ② **关闭对话框**（含 ESC/遮罩路径抽查）→ 核对任务继续（任务中心可见进度、无中断提示）→ ③ **重开同一对话框** → 核对呈现「进行中」视图（状态/进度/阶段/日志尾/取消），**不出现可再次提交的表单** → ④ 等待完成 → 核对通知到达、点击跳转结果位置、任务中心可见结果摘要；⑤ 抽查一个入口留在框内等待：进度与结果汇总照常呈现（FR-013）。另对页面级入口（回灌、名单导入、备份）抽查：启动后离开页面 → 任务继续、任务中心可见终态。

预期：SC-003（4 对话框动作关框续跑 + 页面级入口离页续跑，结果 100% 可查）、SC-004（重开 100% 进行中态、重复任务 0）；关闭不中断、不丢参数（FR-012）。

### V3 终态提醒：离开页面也不错过（US3 / FR-014~016 / SC-007）

步骤：① 在「种子列表」页停留，后台跑一次挖掘直至完成 → 核对出现含结果摘要的通知、不阻塞操作、点击到达挖掘任务页；② 制造一次失败（如检索渠道全部禁用后启动挖掘 → 任务失败或启动被拒；或断开代理制造抓取全失败）→ 核对失败通知含原因、点击跳转；③ 启动一个长任务后**主动取消** → 核对无"已取消"通知；④ 完成通知出现后刷新页面 → 核对不重复通知。

预期：SC-007（任意页面 100% 可见、重复 0、≤1 次操作到达结果）；主动取消/已中断不通知（FR-016）。

**验收结论（T245，2026-10-20）**：✅ 通过（`--server` + 临时数据目录 + headless Chrome CDP；截图 `/tmp/saler-accept-t245/notification.png`、`notification-failure.png`）：
- **V3① 完成通知**：备份任务完成后出现「创建备份 · 任务已完成」通知，不阻塞页面；点击通知从 `#/` 跳回 `#/settings/backup`（FR-014/015）；
- **V3② 失败通知**：名单导入指向不存在文件 → 「导入客户名单 · ValidationFailed: 文件不存在…」错误通知，含失败原因（FR-014）；
- **V3④ 刷新不补发**：通知出现后重载页面，2.5s 内 `.el-notification` 数为 0，任务中心「最近完成」仍可回看（FR-016）；
- **V3③ 主动取消不通知**：由 `job-center-store.test.ts`「主动取消：不通知；迟到的终态事件也不补发」锁定（真机长任务取消需外部检索/AI 前置，本机未配）；
- **验收中发现并修复**：① 备份页等仅用 `waitFor` 的入口，任务在登记前已终态时既不落位最近组也不通知——`waitFor` 首次发现终态改走 `_finalize(notify=true)`；② 桌面/`--server` 入口 `_build_app` 漏传 `data_dir`，备份/恢复/导出/回灌按 cwd 找不到 `saler.db`——已补接线与单测。

### V4 中断对账与重新运行（US4 / FR-017~020 / SC-005/006/008）

前置：SQLite 直查可用（`sqlite3 <数据目录>/saler.db`）。步骤：① 启动挖掘任务（待执行域较多，确保运行中）→ 在运行中**直接关闭应用**（Ctrl+C 或杀进程）；② 重启应用（同一数据目录）→ 打开任务中心：核对遗留任务显示「已中断」（不是「运行中」），`SELECT status FROM job WHERE status NOT IN (...)` 无幽灵 running；③ 对该已中断任务点「重新运行」→ 核对创建新任务并从断点继续（已完成域不重复抓取：比对重跑前后 `domain` 表 done 计数增量与 fetched 增量）；④ 明细一致性：`SELECT status FROM crawl_job` 与对应 `job.status` 逐条一致（含构造 failed/cancelled 场景）；⑤ 对不可重跑类型（如 backup）的已中断任务核对按钮缺省、指引文案呈现。

预期：SC-005（运行中遗留 0、100% 有后续入口）、SC-006（重跑重复抓取 0）、SC-008（无幽灵任务）；`not_rerunnable/not_terminal/already_completed` 守卫 409 回执正确（契约 §3）。

**验收结论（T250，2026-10-15）**：✅ 通过（真实 dev server + 临时数据目录 + `curl`/`sqlite3` 直查取证；无外部依赖——本机未配检索渠道，故"断点续跑"的抓取增量一项以回灌型任务等价验证，挖掘路径由自动化测试覆盖）：
- **V4② 重启对账**：直写遗留 `running` 任务（job#2 + 联动 crawl_job#1）→ 杀进程重启 → 任务显示 `interrupted`（`rerunnable=true`）、`crawl_job.status='interrupted'` 且 `finished_at` 写入、`job` 表非终态遗留 **0**（无幽灵 running，FR-017/SC-005/SC-008）；
- **V4③ 重新运行**：修好缺失文件后对失败的回灌任务 `POST /jobs/1/rerun` → `202 {job_id:3}` → 新任务 `completed`；**原任务记录不变**（仍 `failed` + 原始错误文案），不复制旧 progress/result/error（FR-018）；
- **V4④ 守卫**：对已完成的 job#3 重跑 → `409 already_completed`；对已中断的挖掘任务重跑 → `409 search_not_configured`（本机未配检索渠道，属环境前置而非缺陷——重跑走的是与原发完全相同的装配路径，故该守卫同样生效）；
- **V4⑤ 不可重跑类型**：已中断的 `backup` 任务重跑 → `409 not_rerunnable` 且附指引文案「请前往相关页面检查后重新发起」（按钮缺省由 `frontend/tests/task-center.test.ts` 锁定，契约 §4/§5）；
- **明细一致性**：`crawl_job` 与 `job` 逐条状态一致（含 interrupted），`finished_at` 与状态同刻写入（FR-019）。
- **环境注记**：并发/断点续跑的抓取增量（SC-006）在有检索渠道的环境下复验；自动化层已由 `integration/test_us2_crawl_flow.py` 的三路径 + 重跑用例覆盖。

### V5 边界与一致性抽查（横切）

步骤：① 任务运行中**重复点击**抽屉与页内暂停 → 核对以服务端状态为准（幂等，无异常）；② 同时跑 ≤3 个任务（挖掘 + AI 扩充 + 备份）→ 徽标计数正确、单任务操作互不影响；③ 终态任务订阅（对 completed 与 cancelled 分别开抽屉观察）→ 核对不误示为"完成"（cancelled/interrupted 呈"已取消/已中断"，契约 §2 修正验证）；④ 关闭-重开对话框恰逢任务刚完成 → 核对呈现终态结果汇总而非空白表单（spec 边界情形）。

预期：FR-002/003/008 与契约 §5 全部成立；无任何"运行中"与真实执行不符的呈现（FR-020）。

## 3. 验收记录（实现阶段回填）

各场景验收结论（含证据与截图路径）在实现阶段按 001/004 惯例回填至本文件各场景末尾。
