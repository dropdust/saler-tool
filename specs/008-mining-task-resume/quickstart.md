# Quickstart: 挖掘任务断点续跑

**Feature**: `008-mining-task-resume` | **Date**: 2026-10-20

本文件是验证指南：如何运行本特性并逐条验证用户故事。数据形状见 [data-model.md](data-model.md)；接口约定见 [contracts/checkpoint-resume-contract.md](contracts/checkpoint-resume-contract.md)；通用环境与打包沿用 [001 quickstart §1–§3](../001-sales-tool/quickstart.md)。

## 1. 运行与测试

```bash
# 开发形态
cd backend && uv run uvicorn saler.api.dev:app --reload --port 8620
cd frontend && pnpm dev                                   # http://localhost:5173

# 验收形态（先构建前端；--server 服务 frontend/dist）
cd frontend && pnpm build
cd backend && SALER_DATA_DIR=/tmp/saler-accept-008 SALER_MASTER_PASSPHRASE=accept-pass \
  uv run python -m saler.desktop --server --port 8620
# 启动输出打印 ?token=...；后续 API 用 X-App-Token: <token>

# 后端自动化（离线：假检索/假抓取 + 临时 SQLite）
cd backend && uv run pytest \
  tests/unit/test_crawl_checkpoint.py \
  tests/unit/test_crawl_engine.py \
  tests/unit/test_jobs_catalog.py \
  tests/unit/test_jobs_reconcile.py \
  tests/contract/test_jobs_api.py \
  tests/integration/test_crawl_resume_flow.py

# 前端自动化
cd frontend && pnpm test -- job-center-store task-center crawl-jobs-resume
cd frontend && pnpm lint
```

> 说明：自动化测试不依赖外网。真机场景 V1 需要已配置检索渠道（Serper/DDG/DeepSeek 等任一）；V2~V6 可用回灌构造待抓取域名，不依赖检索渠道。

## 2. 准备较多工作量（便于制造中断窗口）

### 2.1 检索阶段（V1）

在「种子库」创建 ≥20 条已采纳、待执行种子（界面批量导入，或 API 循环创建）：

```bash
for i in $(seq 1 30); do
  curl -s -X POST -H "X-App-Token: $TOKEN" -H 'Content-Type: application/json' \
    -d "{\"query\":\"resume search test $i\",\"batch\":\"accept008\"}" \
    http://127.0.0.1:8620/api/v1/seeds
done
```

然后配置一个检索渠道并启动「挖掘任务 → 全部待执行」。检索请求有网络延迟，观察任务中心进度出现 `检索 x/y` 后执行 V1 的杀进程操作。若本机没有可用检索渠道，V1 的检索路径以自动化测试覆盖，V2 起用回灌构造抓取工作。

### 2.2 抓取阶段（V2，无需检索渠道）

先创建 1 条种子，再用回灌写入大量候选域名（种子会被标记 done，正好走"只抓取、不检索"的续跑路径）：

```bash
# 1) 创建种子（记下返回 id，如 SEED_ID）
curl -s -X POST -H "X-App-Token: $TOKEN" -H 'Content-Type: application/json' \
  -d '{"query":"resume fetch test 2026","batch":"accept008"}' \
  http://127.0.0.1:8620/api/v1/seeds

# 2) 生成命中 JSONL（域名可用不可达地址，抓取会失败但行为可验证）
python - <<'PY' > /tmp/harvest-008.jsonl
import json
urls = [{"url": f"https://site-{i:03d}-resume.example/", "title": f"Site {i}"} for i in range(60)]
print(json.dumps({"seed_query": "resume fetch test 2026", "results": urls}, ensure_ascii=False))
PY

# 3) 回灌（异步任务，等其 completed）
curl -s -X POST -H "X-App-Token: $TOKEN" -H 'Content-Type: application/json' \
  -d '{"path":"/tmp/harvest-008.jsonl"}' \
  http://127.0.0.1:8620/api/v1/seeds/ingest
```

随后启动挖掘，显式选择该种子（或全部待执行；该种子 `done`，检索阶段会被跳过），观察 `抓取 x/60` 后杀进程。

## 3. 自动化验证（必须全绿）

| 测试 | 覆盖 | 关键断言 |
| --- | --- | --- |
| `test_crawl_checkpoint.py` | 断点 store / 工作集 / 累计统计 | 范围分块与并集正确；单元事务同时更新状态与 stats；重复单元不重复计数 |
| `test_crawl_engine.py` | 引擎范围化与续跑 | 显式范围不再重搜 `done` 种子；抓取只处理工作集；断点后重入跳过已完成；统计累计 |
| `test_jobs_reconcile.py` | 启动自愈 | `running` 种子复位；明细终态镜像台账；中断摘要正确；幂等 |
| `test_jobs_catalog.py` | 能力目录 | `continuable` 白名单；声明与 resumer 注册双向一致；`checkpoint_resumable` 派生 |
| `test_jobs_api.py` | 契约 | continue 成功返回同一 job/crawl id；全部 409 守卫；字段增量；并发只成功一次 |
| `test_crawl_resume_flow.py` | 集成 | 中断 → 对账 → 继续 → 完成；重复检索/抓取 0；统计与不中断运行一致；任务/明细唯一 |
| 前端三组测试 | UI/Store | 继续按钮渲染与点击；抓取阶段进度文案；断点摘要；重复点击只发一次请求 |

## 4. 真机验收场景

### V1 检索阶段中断 → 继续同一任务（US1 / FR-001~008 / SC-001/002/004）

1. 准备 ≥20 条待执行种子并配置检索渠道；启动挖掘（全部待执行）。
2. 任务中心出现 `检索 x/y` 且 x 在增长后，**直接杀进程**（`kill -9 <pid>` 或关闭应用），确认服务停止。
3. 用同一 `SALER_DATA_DIR` 重启应用；打开任务中心：
   - 该任务显示 **已中断**，不再显示"运行中"；卡片有 **继续** 按钮；
   - 断点摘要显示阶段（检索）与 `x/y`。
4. 记录继续前 `seed` 表中 `done` 种子的 `last_run_at` 与 `search_provider.used_today`。
5. 点击 **继续**；核对 ≤5s 进入运行中，进度从 `x/y` 延续而不是 0。
6. 等待完成；核对：
   - 任务与挖掘明细仍是原 ID（`job.id` / `crawl_job.id` 未变化，无新记录）；
   - 已完成种子的 `last_run_at` 未变化（未重复检索）；
   - `search_provider.used_today` 只增加剩余种子对应的次数（允许中断瞬间 1 次重复）；
   - `job.status=completed`、`crawl_job.status=completed`、`crawl_job.stats` 为累计值。

**预期**：SC-001/002/004；重复检索 0（除最多 1 条中断种子）。

### V2 抓取阶段中断 → 继续不重抓（US1/2 / FR-003/004 / SC-002/004）

1. 按 §2.2 构造 60 个待抓域名；启动挖掘（该种子已完成检索）。
2. 任务中心出现 `抓取 x/60` 后杀进程；重启同一数据目录。
3. 记录继续前 `domain` 表中 `done/no_contact/failed` 的 `id` 与 `last_crawled_at`。
4. 点击 **继续**，等待完成。
5. 核对：
   - 已完成域名的 `last_crawled_at`/`attempts` 未变化（未重抓）；
   - `crawl_job.stats` 的 `domains_done/no_contact/failed/contacts_created` 连续累计；
   - 任务与明细仍为原 ID；
   - 没有出现重复的 company/contact 记录。

**预期**：重复抓取 0（最多中断瞬间 1 个域名）；统计与不中断运行一致（固定数据场景）。

### V3 连续多次中断（US1/2 / FR-006/010 / SC-003）

1. 对同一任务重复 V1/V2 的"杀进程 → 重启 → 继续"共 5 次（可在检索与抓取阶段交替）。
2. 每次重启后核对：任务中心无"运行中"的幽灵任务；中断任务可继续；没有种子永久停在"处理中"。
3. 最后一次继续后等待完成；核对任务记录始终唯一、统计无丢失/翻倍。

**预期**：SC-003；永久卡住/跳过的单元 0。

### V4 任务中心/挖掘页入口与终态通知（US3 / FR-015~018 / SC-008/010）

1. 制造一个已中断任务并重启。
2. 任务中心：核对"可继续"分组/标记，点击"继续"；挖掘任务页对应行也有"继续"，两处状态一致。
3. 续跑完成：核对终态通知只出现一次，摘要包含累计结果；点击通知到达对应页面。
4. 暂不继续时：核对任务保持"已中断"，稍后仍可继续；无自动运行。

**预期**：SC-008/010；两处入口 100% 覆盖；通知重复 0。

### V5 安全边界（US3/4 / FR-019~021 / SC-005~007）

1. **不自动续跑**：重启应用后不点击继续，等待 30s；核对 `search_provider.used_today` 与域名 `attempts` 均未变化（外部调用 0）。
2. **并发/重复点击**：对同一任务快速双击"继续"或两个窗口同时点击；核对只启动一次（第二次 409 `already_running`），统计不翻倍。
3. **范围隔离**：另建一个任务/回灌留下若干 pending 域名，与本任务无种子关联；续跑本任务后核对这些域名状态未变。
4. **同类任务提示**：已有挖掘运行时点击继续，核对出现确认提示（沿用同型任务守卫）。

**预期**：SC-005/006/007。

### V6 失败与异常路径（US4 / FR-007/022~025 / SC-009）

1. **失败任务继续**：让一次挖掘在运行中抛错（如临时断开抓取依赖或注入异常），任务 `failed`；核对有"继续"；继续后只处理未完成项。
2. **检索渠道不可用（仅剩余检索）**：中断后删除/停用全部检索渠道再点继续；核对 409 `search_not_configured`，任务不进入运行中，给出修复指引。
3. **检索渠道不可用（仅剩余抓取）**：所有种子已 done、仅剩 pending 域名时删除渠道；继续应成功（不要求检索渠道）。
4. **种子被删除/非法**：续跑前删除范围内的一条种子或置 invalid；核对安全跳过并说明，其余项完成。
5. **明细丢失**：切换数据目录或删除 `crawl_job` 后继续；核对 409 `checkpoint_missing` 与重新发起指引。
6. **续跑再次中断**：继续过程中再次杀进程；重启后仍可继续，已完成进度不丢。

**预期**：SC-009；所有不可继续路径都有明确原因与出路。

## 5. 取证命令

```bash
DB="$SALER_DATA_DIR/saler.db"

# 任务与明细状态、统计
sqlite3 "$DB" "SELECT id,job_type,status,started_at,finished_at FROM job ORDER BY id DESC LIMIT 5;"
sqlite3 "$DB" "SELECT id,status,scope,stats,started_at,finished_at FROM crawl_job ORDER BY id DESC LIMIT 5;"

# 种子断点（运行中应为 0；done 的 last_run_at 不应被续跑改写）
sqlite3 "$DB" "SELECT status,count(*) FROM seed GROUP BY status;"
sqlite3 "$DB" "SELECT id,status,last_run_at FROM seed WHERE id IN (1,2,3);"

# 域名断点（终态不应被重抓）
sqlite3 "$DB" "SELECT status,count(*) FROM domain GROUP BY status;"
sqlite3 "$DB" "SELECT id,domain,status,attempts,last_crawled_at FROM domain ORDER BY id LIMIT 20;"

# 检索用量（继续前后对比；允许中断瞬间 1 次重复）
sqlite3 "$DB" "SELECT id,name,used_today FROM search_provider;"

# API
curl -s -H "X-App-Token: $TOKEN" http://127.0.0.1:8620/api/v1/jobs/<JOB_ID> | jq
curl -s -X POST -H "X-App-Token: $TOKEN" http://127.0.0.1:8620/api/v1/jobs/<JOB_ID>/continue | jq
curl -s -H "X-App-Token: $TOKEN" http://127.0.0.1:8620/api/v1/crawl/jobs/<CRAWL_JOB_ID> | jq
```

前端真机取证沿用 005 配方：headless Chrome + CDP，hash 路由写作
`http://127.0.0.1:8620/?token=<TOKEN>#/leads/jobs`；改动前端后必须重新 `pnpm build` 再验收。

## 6. 验收记录（实现阶段回填）

> 最终复跑（2026-10-20，T349）：`pnpm build` 后重新采集 UI 证据；后端续跑 6 个测试文件 81 passed；V2（200 域名）与 V6（六场景）真机脚本均 PASS。

| 场景 | 结论 | 证据 |
| --- | --- | --- |
| V1 检索中断继续 | ✅ 通过（自动化） | `pytest tests/unit/test_crawl_checkpoint.py tests/unit/test_crawl_engine.py tests/unit/test_jobs_catalog.py tests/unit/test_jobs_reconcile.py tests/contract/test_jobs_api.py tests/integration/test_crawl_resume_flow.py` 81 passed：done 种子不重搜、running 种子可拾取、范围外不处理、统计累计；本机无检索渠道，真实检索强杀路径由 V2 的进程边界与上述确定性用例共同覆盖 |
| V2 抓取中断继续 | ✅ 通过（真机，最终复跑） | `/tmp/saler-accept-008/acceptance.json`：抓取 6/200 时强杀 → 重启显示 `interrupted` 且 `checkpoint_resumable=true`（progress 含 `seeds_processed/total_seeds`）→ `continue` 复用同一 job/crawl id → 200/200 done、已完成域名重抓 0、pending 0、crawl job/detail 各 1 条；日志 `server1.log` / `server2.log` |
| V3 连续 5 次中断 | ✅ 通过（自动化 5 轮 + V2 真机进程边界） | `test_multiple_interruptions_converge_without_duplicates`：5 轮「处理 2 个域名后模拟崩溃→interrupted→继续」后健康续跑，12 个域名/公司/联系方式各 1 条、pending 0、每轮终态域名 0 重抓、stats 与不中断运行一致；真实进程强杀/重启/继续由 V2 的 `--server` 证据覆盖（`/tmp/saler-accept-008/acceptance.json`） |
| V4 入口与通知 | ✅ 通过（组件级真实渲染 + 后端契约） | `task-center.test.ts` 35 项：置顶「可继续」分组、与最近组去重、断点摘要、继续/重跑/无按钮矩阵、连点防抖、同类确认；`crawl-jobs-resume.test.ts` 8 项：挖掘页范围/配置快照、断点摘要、行内继续、失败下一步；`job-center-store.test.ts` 59 项：窗口外可继续仍可见、续跑完成通知一次、成功后迁移活跃；后端 continue 成功/守卫与 V2 真机证据 |
| V5 安全边界 | ✅ 通过（自动化 + 设计约束） | 启动不自动续跑：`test_create_app_runs_reconcile` 断言对账后 `job_manager.is_active=False`；连点只一次：`task-center.test.ts`「继续连点两次只发一次请求」+ 服务端 `already_running` 守卫；范围隔离：`test_fetch_scope_uses_work_set_and_skips_terminal` / 多轮中断集成；同类确认：`task-center.test.ts`「同类活跃任务：继续前确认」；应用启动只做对账，无检索/抓取调用 |
| V6 失败/异常路径 | ✅ 通过（真机 API + 真机 UI，最终复跑） | `/tmp/saler-accept-008/acceptance-v6.json`（verdict=PASS）：注入抓取依赖异常后任务 `failed` 且 `checkpoint_resumable=true` → 继续复用同一 job/crawl id，只处理未完成项并完成，已完成域名重抓 0；仅剩余检索且无渠道 → `409 search_not_configured`、任务保持 failed、stats 不变；种子恢复 done 后无渠道继续成功（仅抓取）；范围内种子置 invalid/删除后继续完成，`total_seeds=1` 且分母随当前范围更新（本次验收发现并修复：续跑起点未发布范围摘要时 `progress.total_seeds` 会沿用中断前旧分母）；删除 crawl_job 后 `409 checkpoint_missing`、任务保持 interrupted；续跑中再次强杀 → 重启仍可继续、统计不回退，第二次继续至 40/40。UI 证据：`/tmp/saler-accept-008/guidance-v6.json` + `v6-guidance.png` / `v6-config.png`（headless Chrome，最终 build）——任务中心可继续卡片原样展示服务端原因并提供「重新发起」，挖掘页同时展示范围与配置快照 |
