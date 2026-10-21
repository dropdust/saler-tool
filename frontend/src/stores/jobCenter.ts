/**
 * 全局任务中心 store（005）——全应用唯一 SSE 订阅方与任务状态单一事实源。
 *
 * - `init()` 拉取活跃（queued/running/paused）与最近终态（24h 窗口，≤20 条），
 *   对每个活跃任务订阅既有 `/jobs/{id}/events`（快照先行、终态即断）；刷新/重进
 *   应用即自动恢复展示，无需手动"监控"（契约 §5「刷新恢复」）。
 * - 事件合并：progress 快照全量落位 / 增量并入 progress；log 有界缓冲（≤200 行）；
 *   done/error 落位终态并迁移 active→recent，随后 best-effort 拉一次详情补齐
 *   finished_at/result（事件载荷已足够展示，详情失败不阻断）。
 * - EventSource 与订阅表置于模块级（非响应式），组件与页内监控一律读本 store——
 *   同一任务全应用一份连接、一处状态（FR-008 同源一致的实现基础）。
 */

import { ElNotification } from 'element-plus'
import { defineStore } from 'pinia'

import { api, sseUrl } from '../api/client'
import { TERMINAL_STATUSES } from '../api/jobs'
import type { JobPayload } from '../api/types'
import { jobRoute } from '../constants'
import router from '../router'

export const ACTIVE_STATUSES = ['queued', 'running', 'paused']
const RECENT_STATUSES = ['completed', 'failed', 'cancelled', 'interrupted']
const RECENT_WINDOW_MS = 24 * 60 * 60 * 1000
const RECENT_LIMIT = 20
const LOG_LIMIT = 200

// 结果摘要的中文标签（已知键；未知键忽略，避免把内部字段名直接示人）
const RESULT_LABELS: Record<string, string> = {
  contacts_created: '联系方式',
  domains_found: '域名',
  domains_done: '完成域名',
  seeds_processed: '种子',
  nodes_created: '节点',
  edges_created: '关系',
  seeds_created: '种子',
  created: '新增',
  sent: '已发送',
  processed: '已处理',
}

export interface JobLogLine {
  level: string
  message: string
}

/** 续跑被服务端拒绝时保留的原始回执（008 FR-022/024：原因与下一步对用户可见）。 */
export interface ResumeFailure {
  code: string
  message: string
}

export type ResumeAction = 'restart' | 'rerun' | 'settings' | 'refresh'

export interface ResumeGuidance {
  /** 服务端原始 message（原样展示，不改写）。 */
  message: string
  /** 针对该拒绝原因的可操作下一步。 */
  nextStep: string
  /** 页面可提供的动作；null 表示只需说明、无需操作。 */
  action: ResumeAction | null
}

/**
 * 把 continue 的 409 回执翻译成"原因 + 下一步"。
 *
 * message 始终原样保留；nextStep/action 只补充出路，不替代服务端文案。
 * `not_resumable` 的具体状态从服务端 message 识别（completed/cancelled/running）。
 */
export function resumeGuidance(failure: ResumeFailure): ResumeGuidance {
  const message = failure.message
  switch (failure.code) {
    case 'checkpoint_missing':
      return { message, nextStep: '下一步：重新发起挖掘任务', action: 'restart' }
    case 'not_continuable':
      return { message, nextStep: '下一步：前往相关页面重新发起', action: 'restart' }
    case 'not_resumable':
      if (message.includes('已完成')) {
        return { message, nextStep: '无需操作', action: null }
      }
      if (message.includes('已取消')) {
        return { message, nextStep: '下一步：使用「重新运行」创建新任务', action: 'rerun' }
      }
      if (message.includes('正在运行')) {
        return { message, nextStep: '下一步：稍候刷新查看最新状态', action: 'refresh' }
      }
      return { message, nextStep: '下一步：刷新状态后重试', action: 'refresh' }
    case 'already_running':
      return { message, nextStep: '下一步：稍候刷新查看最新状态', action: 'refresh' }
    case 'search_not_configured':
      return {
        message,
        nextStep: '下一步：在「设置 → 检索渠道」中添加并启用后再次继续',
        action: 'settings',
      }
    default:
      return { message, nextStep: '下一步：稍后重试，或重新发起任务', action: null }
  }
}

// 订阅表模块级化：EventSource 不进 Pinia 响应式状态
const subscriptions = new Map<number, EventSource>()
// waitFor 的待决收尾表（终态在 _finalize 统一 resolve）
const waiters = new Map<number, (job: JobPayload) => void>()
// 终态通知去重 / 主动取消抑制（T244）——同一任务只提醒一次，取消不提醒
const notified = new Set<number>()
const suppressed = new Set<number>()

function closeAllSubscriptions() {
  for (const source of subscriptions.values()) source.close()
  subscriptions.clear()
}

function isTerminal(status: string | null | undefined): boolean {
  return !!status && TERMINAL_STATUSES.includes(status)
}

/**
 * 服务端时间戳解析：SQLite 朴素 UTC 的 ISO 串可能无时区后缀
 * （如 `2026-10-14T05:45:34.740728`）——JS `Date.parse` 默认按本地时区解释，
 * 会造成耗时显示与 24h 窗口整体偏移一个时区差；无后缀一律按 UTC 解析。
 */
export function parseServerTime(value: string | null | undefined): number | null {
  if (!value) return null
  const hasZone = /([zZ]|[+-]\d{2}:\d{2})$/.test(value)
  const timestamp = Date.parse(hasZone ? value : `${value}Z`)
  return Number.isNaN(timestamp) ? null : timestamp
}

/** ApiError（或任意异常）→ 可展示的续跑拒绝回执；缺失字段给保守兜底。 */
function toResumeFailure(error: unknown): ResumeFailure {
  const candidate = error as { code?: unknown; message?: unknown } | null
  return {
    code: typeof candidate?.code === 'string' && candidate.code ? candidate.code : 'continue_failed',
    message:
      typeof candidate?.message === 'string' && candidate.message
        ? candidate.message
        : '继续任务失败',
  }
}

export const useJobCenterStore = defineStore('jobCenter', {
  state: () => ({
    activeJobs: {} as Record<number, JobPayload>,
    recentJobs: [] as JobPayload[],
    // 008：可继续的中断/失败任务（独立于最近终态 24h/20 条窗口）
    resumableJobs: [] as JobPayload[],
    // 008 T344：continue 被拒绝时该任务的原始回执（code/message 原样保留）
    resumeFailures: {} as Record<number, ResumeFailure>,
    logs: {} as Record<number, JobLogLine[]>,
    // 任务抽屉开合（T244 回退入口 / T242「查看任务中心」共用）
    drawerOpen: false,
  }),

  getters: {
    /** 活跃任务（含排队与暂停），新→旧。 */
    activeList(state): JobPayload[] {
      return Object.values(state.activeJobs).sort((a, b) => b.id - a.id)
    },
    /** 顶栏徽标计数：全部未结束任务。 */
    activeCount(state): number {
      return Object.keys(state.activeJobs).length
    },
  },

  actions: {
    /** 应用启动/刷新入口：重建全部状态与订阅（幂等，先关旧订阅）。 */
    async init() {
      closeAllSubscriptions()
      notified.clear()
      suppressed.clear()
      this.activeJobs = {}
      this.logs = {}
      this.resumableJobs = []
      this.resumeFailures = {}
      const [active, recent, resumable] = await Promise.all([
        api.get<{ items: JobPayload[] }>('/jobs', {
          status: ACTIVE_STATUSES.join(','),
          page_size: 100,
        }),
        api.get<{ items: JobPayload[] }>('/jobs', {
          status: RECENT_STATUSES.join(','),
          page_size: RECENT_LIMIT,
        }),
        // 008：可继续任务不受 24h/20 条窗口限制（服务端目录过滤由 checkpoint_resumable 二次确认）
        api.get<{ items: JobPayload[] }>('/jobs', {
          status: 'interrupted,failed',
          page_size: 100,
        }),
      ])
      for (const job of active.items) {
        this.activeJobs[job.id] = job
        this.ensureSubscribed(job.id)
      }
      const cutoff = Date.now() - RECENT_WINDOW_MS
      this.recentJobs = recent.items
        .filter((job) => {
          const finished = parseServerTime(job.finished_at)
          return finished === null || finished >= cutoff
        })
        .slice(0, RECENT_LIMIT)
      // 与拉取页大小一致（100）：不要用更小的客户端上限隐藏可继续任务入口（T355/SC-008）
      this.resumableJobs = resumable.items
        .filter((job) => job.checkpoint_resumable)
        .sort((a, b) => b.id - a.id)
        .slice(0, 100)
    },

    /** 为任务建立 SSE 订阅（已订阅则幂等跳过）；EventSource 原生断线自动重连。 */
    ensureSubscribed(jobId: number) {
      if (subscriptions.has(jobId)) return
      const source = new EventSource(sseUrl(`/jobs/${jobId}/events`))
      subscriptions.set(jobId, source)
      const dispatch = (type: string) => (ev: MessageEvent) => this._handleEvent(jobId, type, ev)
      source.addEventListener('progress', dispatch('progress'))
      source.addEventListener('log', dispatch('log'))
      source.addEventListener('done', dispatch('done'))
      source.addEventListener('error', dispatch('error'))
    },

    _handleEvent(jobId: number, type: string, ev: MessageEvent) {
      // 原生连接错误事件无 data，忽略（EventSource 自动重连）
      if (!ev.data) return
      let data: Record<string, unknown>
      try {
        data = JSON.parse(ev.data)
      } catch {
        return
      }
      const job = this.activeJobs[jobId]

      if (type === 'progress') {
        if (data.snapshot) {
          const snapshot = data.snapshot as JobPayload
          if (isTerminal(snapshot.status)) {
            void this._finalize(snapshot)
            return
          }
          this.activeJobs[jobId] = { ...(job as JobPayload), ...snapshot }
        } else if (job) {
          this.activeJobs[jobId] = { ...job, progress: { ...job.progress, ...data } }
        }
        return
      }

      if (type === 'log') {
        const lines = this.logs[jobId] ?? []
        lines.push({ level: String(data.level ?? 'info'), message: String(data.message ?? '') })
        this.logs[jobId] = lines.slice(-LOG_LIMIT)
        return
      }

      if (type === 'done') {
        // 运行时 done 载荷={result}；终态订阅（快照路径）载荷=完整 JobPayload
        const merged = { ...(job as JobPayload), ...data, id: jobId } as JobPayload
        if (!merged.status || !isTerminal(merged.status)) merged.status = 'completed'
        void this._finalize(merged)
        return
      }

      if (type === 'error') {
        const code = String(data.code ?? 'job_failed')
        const status = code === 'cancelled' ? 'cancelled' : code === 'interrupted' ? 'interrupted' : 'failed'
        void this._finalize({
          ...(job as JobPayload),
          id: jobId,
          status,
          error: String(data.message ?? (job?.error ?? '')),
        })
      }
    },

    /**
     * 终态收尾：关闭订阅、active→recent 迁移、best-effort 补齐详情、终态通知。
     * `notify` 用于"用户刚启动、登记时已完成"的瞬间任务（register 传入）——这也算
     * 本会话的用户动作，应当提醒；初始化加载出来的历史终态任务不会走到这里。
     */
    async _finalize(job: JobPayload, notify = false) {
      const shouldNotify = notify || job.id in this.activeJobs
      subscriptions.get(job.id)?.close()
      subscriptions.delete(job.id)
      delete this.activeJobs[job.id]

      let final: JobPayload = {
        ...job,
        finished_at: job.finished_at ?? new Date().toISOString(),
      }
      try {
        final = { ...final, ...(await api.get<JobPayload>(`/jobs/${job.id}`)) }
      } catch {
        /* 详情补齐失败：保留事件载荷（展示已足够） */
      }

      this.recentJobs = [final, ...this.recentJobs.filter((row) => row.id !== final.id)].slice(
        0,
        RECENT_LIMIT,
      )
      const otherResumable = this.resumableJobs.filter((row) => row.id !== final.id)
      this.resumableJobs = (
        final.checkpoint_resumable ? [final, ...otherResumable] : otherResumable
      ).slice(0, 100)
      if (shouldNotify) this._onTerminal(final)
      waiters.get(final.id)?.(final)
      waiters.delete(final.id)
    },

    /** 终态通知（T244）：完成/失败各提醒一次；取消抑制；点击跳转结果页（未映射回退抽屉）。 */
    _onTerminal(job: JobPayload) {
      if (suppressed.delete(job.id)) return
      if (notified.has(job.id)) return
      if (job.status !== 'completed' && job.status !== 'failed') return
      notified.add(job.id)
      const failed = job.status === 'failed'
      ElNotification({
        title: job.name ?? `任务 #${job.id}`,
        message: failed ? job.error || '任务失败' : this.resultSummary(job) || '任务已完成',
        type: failed ? 'error' : 'success',
        duration: 6000,
        onClick: () => this.openJob(job),
      })
    },

    /** 通知/摘要点击的统一去向：有结果页则跳转，否则打开任务抽屉定位。 */
    openJob(job: JobPayload) {
      const route = jobRoute(job.job_type)
      if (route) void router.push(route)
      else this.openDrawer()
    },

    /** 打开任务抽屉（T242「查看任务中心」与通知回退共用）。 */
    openDrawer() {
      this.drawerOpen = true
    },

    /** 页面启动任务后立即登记：拉一次详情落位并订阅（不等下一次列表刷新）。 */
    async register(jobId: number) {
      try {
        const detail = await api.get<JobPayload>(`/jobs/${jobId}`)
        if (isTerminal(detail.status)) {
          // 启动后瞬间完成：登记时已终态，仍按用户动作提醒一次
          await this._finalize(detail, true)
          return
        }
        this.activeJobs[jobId] = detail
      } catch {
        /* 详情拉取失败：仍建订阅，由快照补齐 */
      }
      this.ensureSubscribed(jobId)
    },

    /**
     * 重新运行（FR-018/T275）：POST 后立即登记新任务（拉详情 + 订阅，不等下一次列表刷新）。
     * 守卫失败（not_rerunnable/not_terminal/already_completed）原样抛出——
     * 服务端回执文案由 api 客户端统一提示，调用方只需兜住 Promise。
     */
    async rerun(jobId: number): Promise<{ job_id: number } & Record<string, unknown>> {
      const resp = await api.post<{ job_id: number } & Record<string, unknown>>(
        `/jobs/${jobId}/rerun`,
      )
      await this.register(resp.job_id)
      return resp
    },

    /**
     * 从断点继续（008）：复用原任务记录，POST 后重新登记同一 job id（拉详情 + 订阅）。
     * 守卫失败（not_resumable/checkpoint_missing/search_not_configured/already_running）
     * 原样抛出——服务端回执文案由 api 客户端统一提示；同时把 code/message 留在
     * `resumeFailures` 供任务中心/挖掘页展示下一步（FR-022/024）。
     */
    async continueJob(
      jobId: number,
    ): Promise<{ job_id: number; crawl_job_id?: number } & Record<string, unknown>> {
      try {
        const resp = await api.post<
          { job_id: number; crawl_job_id?: number } & Record<string, unknown>
        >(`/jobs/${jobId}/continue`)
        // 先清理续跑前的旧卡片，再登记：register 可能因任务瞬间完成/失败而写入
        // recentJobs/resumableJobs；若登记后再按 id 过滤，会把刚收口的终态记录误删（T352）。
        this.resumableJobs = this.resumableJobs.filter((row) => row.id !== jobId)
        this.recentJobs = this.recentJobs.filter((row) => row.id !== jobId)
        delete this.resumeFailures[jobId]
        await this.register(resp.job_id)
        return resp
      } catch (error) {
        this.resumeFailures[jobId] = toResumeFailure(error)
        throw error
      }
    },

    /** 刷新/重试成功后清掉旧的续跑拒绝提示。 */
    clearResumeFailure(jobId: number) {
      delete this.resumeFailures[jobId]
    },

    /** 任务控制：pause/resume 以服务端回执状态落位；cancel 本地收尾（SSE 迟到经去重不重复）。 */
    async control(jobId: number, action: 'pause' | 'resume' | 'cancel') {
      const resp = await api.post<{ ok: boolean; status: JobPayload['status'] }>(
        `/jobs/${jobId}/${action}`,
      )
      const job = this.activeJobs[jobId]
      if (action === 'cancel') {
        this._suppressNotification(jobId)
        await this._finalize({ ...(job as JobPayload), id: jobId, status: 'cancelled' })
        return resp
      }
      if (job && resp?.status) this.activeJobs[jobId] = { ...job, status: resp.status }
      return resp
    },

    /** 等待任务到达终态（取代 watchJob 的 await 语义；终态在 _finalize 统一 resolve）。 */
    async waitFor(jobId: number): Promise<JobPayload> {
      const existing =
        this.activeJobs[jobId] ?? this.recentJobs.find((row) => row.id === jobId) ?? null
      if (existing && isTerminal(existing.status)) return existing
      if (!existing) {
        const detail = await api.get<JobPayload>(`/jobs/${jobId}`)
        if (isTerminal(detail.status)) {
          // 启动后瞬间完成：waitFor 首次看到的就是终态，按用户动作提醒并落位最近组
          await this._finalize(detail, true)
          return this.recentJobs.find((row) => row.id === jobId) ?? detail
        }
        this.activeJobs[jobId] = detail
        this.ensureSubscribed(jobId)
      } else {
        this.ensureSubscribed(jobId)
      }
      return new Promise((resolve) => {
        waiters.set(jobId, resolve)
      })
    },

    /** 带外控制后的状态同步：拉取最新行落位（终态走收尾）。best-effort，失败返回 null。 */
    async refresh(jobId: number): Promise<JobPayload | null> {
      try {
        const detail = await api.get<JobPayload>(`/jobs/${jobId}`)
        if (isTerminal(detail.status)) {
          await this._finalize(detail)
        } else {
          this.activeJobs[jobId] = detail
          this.ensureSubscribed(jobId)
        }
        return detail
      } catch {
        return null
      }
    },

    /** 该类型的最新活跃任务（对话框重开判定，T239~T241；无则 null）。 */
    activeJobOfType(jobType: string): JobPayload | null {
      const matches = this.activeList.filter((job) => job.job_type === jobType)
      return matches[0] ?? null
    },

    /** 抽屉/页内监控共用的进度视图：百分比或阶段化文案（R8，口径沿用 CrawlJobs）。 */
    progressView(job: JobPayload): { percent: number; text: string; indeterminate: boolean } {
      const p = job.progress ?? {}
      const num = (value: unknown) => (typeof value === 'number' ? value : 0)
      if (job.status === 'completed') return { percent: 100, text: '已完成', indeterminate: false }
      if (job.status === 'failed') return { percent: 100, text: '失败', indeterminate: false }
      if (job.status === 'cancelled') return { percent: 100, text: '已取消', indeterminate: false }
      if (job.status === 'interrupted') return { percent: 100, text: '已中断', indeterminate: false }
      // 008 phase-first：续跑可能从抓取阶段开始，不能因残留 total_seeds 误示检索进度
      const phase = typeof p.phase === 'string' ? p.phase : ''
      if (phase === 'fetch' && num(p.total_domains)) {
        return {
          percent: Math.min(99, 50 + Math.round((num(p.fetched_domains) / num(p.total_domains)) * 50)),
          text: `抓取：${num(p.fetched_domains)}/${num(p.total_domains)} 个域名`,
          indeterminate: false,
        }
      }
      if (num(p.total_seeds)) {
        return {
          percent: Math.min(99, Math.round((num(p.seeds_processed) / num(p.total_seeds)) * 50)),
          text: `检索：${num(p.seeds_processed)}/${num(p.total_seeds)} 条种子`,
          indeterminate: false,
        }
      }
      if (num(p.total_domains)) {
        return {
          percent: Math.min(99, 50 + Math.round((num(p.fetched_domains) / num(p.total_domains)) * 50)),
          text: `抓取：${num(p.fetched_domains)}/${num(p.total_domains)} 个域名`,
          indeterminate: false,
        }
      }
      if (num(p.total) && (typeof p.sent === 'number' || typeof p.done === 'number')) {
        const done = num(p.sent) + num(p.done)
        return {
          percent: Math.min(99, Math.round((done / num(p.total)) * 100)),
          text: `${done}/${num(p.total)}`,
          indeterminate: false,
        }
      }
      if (typeof p.phase === 'string' && p.phase) {
        return { percent: 0, text: `处理中：${p.phase}`, indeterminate: true }
      }
      return {
        percent: job.status === 'running' ? 5 : 0,
        text: '准备中…',
        indeterminate: job.status !== 'running',
      }
    },

    /** 中断/失败任务的断点摘要（阶段 + 已完成/剩余；008 FR-011）。 */
    checkpointSummary(job: { status: string; progress: Record<string, unknown> }): string {
      if (job.status !== 'interrupted' && job.status !== 'failed') return ''
      const p = job.progress ?? {}
      const num = (value: unknown) => (typeof value === 'number' ? value : 0)
      const phase = typeof p.phase === 'string' ? p.phase : ''
      const seedTotal = num(p.total_seeds)
      const seedDone = num(p.seeds_processed)
      const domainTotal = num(p.total_domains)
      const domainDone = num(p.fetched_domains)
      if (phase === 'fetch' && domainTotal) {
        const remaining = Math.max(0, domainTotal - domainDone)
        return `断点：抓取阶段 · 已完成 ${domainDone}/${domainTotal} 个域名，剩余 ${remaining} 个`
      }
      if (seedTotal) {
        const remaining = Math.max(0, seedTotal - seedDone)
        return `断点：检索阶段 · 已完成 ${seedDone}/${seedTotal} 条种子，剩余 ${remaining} 条`
      }
      if (domainTotal) {
        const remaining = Math.max(0, domainTotal - domainDone)
        return `断点：抓取阶段 · 已完成 ${domainDone}/${domainTotal} 个域名，剩余 ${remaining} 个`
      }
      if (phase === 'done') return '断点：全部工作已完成'
      return '断点信息暂不可用'
    },

    /** 终态结果摘要（抽屉"最近完成"与通知共用）：失败取错误信息，否则取已知结果键。 */
    resultSummary(job: JobPayload): string {
      if (job.status === 'failed') return job.error || '任务失败'
      if (job.status === 'cancelled') return job.error || '已取消'
      if (job.status === 'interrupted') return '应用退出导致中断'
      const result = job.result ?? {}
      const parts: string[] = []
      for (const [key, label] of Object.entries(RESULT_LABELS)) {
        const value = result[key]
        if (typeof value === 'number' && value > 0) parts.push(`${label} ${value}`)
        if (parts.length >= 4) break
      }
      return parts.join(' · ')
    },

    /** 用户主动取消：登记抑制，终态收尾时不发通知。 */
    _suppressNotification(jobId: number) {
      suppressed.add(jobId)
    },
  },
})
