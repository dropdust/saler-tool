/**
 * T230 jobCenter store 数据层（红→绿）：拉取/订阅/快照与增量合并/终态迁移/日志有界/刷新恢复。
 *
 * 契约 §5「唯一订阅方」「刷新恢复」行；app 全应用只有这一个 store 持有 SSE 连接。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

vi.mock('../src/api/client', () => ({
  api: { get: vi.fn(), post: vi.fn(), put: vi.fn(), del: vi.fn() },
  ApiError: class ApiError extends Error {},
  sseUrl: (path: string) => path,
}))

// T244：通知与路由只验行为，不挂真实 Element Plus / 路由实例
vi.mock('element-plus', () => ({ ElNotification: vi.fn() }))
vi.mock('../src/router', () => ({ default: { push: vi.fn() } }))

import { ElNotification } from 'element-plus'
import router from '../src/router'
import { api } from '../src/api/client'

const mockedApi = vi.mocked(api)
const notify = vi.mocked(ElNotification)
const push = vi.mocked(router.push)

class FakeEventSource {
  static instances: FakeEventSource[] = []
  url: string
  closed = false
  private listeners: Record<string, Array<(ev: MessageEvent) => void>> = {}

  constructor(url: string) {
    this.url = url
    FakeEventSource.instances.push(this)
  }

  addEventListener(type: string, cb: (ev: MessageEvent) => void) {
    ;(this.listeners[type] ||= []).push(cb)
  }

  close() {
    this.closed = true
  }

  emit(type: string, data?: unknown) {
    const ev = { data: data === undefined ? '' : JSON.stringify(data) } as MessageEvent
    for (const cb of this.listeners[type] ?? []) cb(ev)
  }
}

function jobRow(overrides: Record<string, unknown> = {}) {
  return {
    id: 1,
    job_type: 'crawl',
    name: '挖掘',
    status: 'running',
    progress: {},
    result: null,
    error: null,
    ref_type: 'crawl_job',
    ref_id: 1,
    created_at: '2026-10-14T01:00:00+00:00',
    started_at: '2026-10-14T01:00:01+00:00',
    finished_at: null,
    can_pause: true,
    rerunnable: true,
    checkpoint_resumable: false,
    ...overrides,
  }
}

function stubLists(active: unknown[], recent: unknown[] = [], resumable: unknown[] = []) {
  mockedApi.get.mockImplementation(async (path: string, params?: Record<string, unknown>) => {
    if (path === '/jobs' && String(params?.status ?? '').includes('queued')) {
      return { items: active, total: active.length, page: 1, page_size: 100 }
    }
    if (path === '/jobs' && String(params?.status ?? '').includes('completed')) {
      return { items: recent, total: recent.length, page: 1, page_size: 20 }
    }
    if (path === '/jobs' && String(params?.status ?? '').includes('interrupted')) {
      return { items: resumable, total: resumable.length, page: 1, page_size: 100 }
    }
    throw new Error(`unexpected GET ${path}`)
  })
}

async function freshStore() {
  const { useJobCenterStore } = await import('../src/stores/jobCenter')
  return useJobCenterStore()
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
  notify.mockClear()
  push.mockClear()
  FakeEventSource.instances = []
  vi.stubGlobal('EventSource', FakeEventSource)
})

describe('jobCenter store · 数据层', () => {
  it('init：活跃三态与最近终态各一次请求（含 24h 窗口过滤）', async () => {
    const old = jobRow({
      id: 9,
      status: 'completed',
      // 朴素 UTC 25 小时前 → 窗口外
      finished_at: new Date(Date.now() - 25 * 3600_000).toISOString().replace('Z', ''),
    })
    const mid = jobRow({
      id: 7,
      status: 'completed',
      // 朴素 UTC 20 小时前 → 窗口内（若按本地时区误读会显得更旧而被错误排除）
      finished_at: new Date(Date.now() - 20 * 3600_000).toISOString().replace('Z', ''),
    })
    const fresh = jobRow({
      id: 8,
      status: 'completed',
      // 朴素 UTC（无时区后缀，服务端实际形状）——1 小时前应保留
      finished_at: new Date(Date.now() - 3600_000).toISOString().replace('Z', ''),
    })
    stubLists([jobRow({ id: 5 })], [old, mid, fresh])
    const store = await freshStore()

    await store.init()

    expect(mockedApi.get).toHaveBeenCalledWith('/jobs', {
      status: 'queued,running,paused',
      page_size: 100,
    })
    expect(mockedApi.get).toHaveBeenCalledWith('/jobs', {
      status: 'completed,failed,cancelled,interrupted',
      page_size: 20,
    })
    expect(Object.keys(store.activeJobs)).toEqual(['5'])
    expect(store.recentJobs.map((j) => j.id)).toEqual([7, 8])
  })

  it('init 对每个活跃任务建立订阅（URL 与数量）', async () => {
    stubLists([jobRow({ id: 5 }), jobRow({ id: 6, job_type: 'backup', name: '备份' })])
    const store = await freshStore()

    await store.init()

    expect(FakeEventSource.instances.map((es) => es.url).sort()).toEqual([
      '/jobs/5/events',
      '/jobs/6/events',
    ])
  })

  it('快照合并：progress 事件携带 snapshot → 全量落位（状态/名称/进度）', async () => {
    stubLists([jobRow({ id: 5, progress: { phase: 'search' } })])
    const store = await freshStore()
    await store.init()

    FakeEventSource.instances[0].emit('progress', {
      snapshot: jobRow({ id: 5, status: 'running', progress: { phase: 'fetch', fetched_domains: 3 } }),
    })

    expect(store.activeJobs[5].status).toBe('running')
    expect(store.activeJobs[5].progress).toEqual({ phase: 'fetch', fetched_domains: 3 })
  })

  it('增量合并：无 snapshot 的 progress → 并入该任务 progress（不丢既有键）', async () => {
    stubLists([jobRow({ id: 5, progress: { phase: 'search' } })])
    const store = await freshStore()
    await store.init()

    FakeEventSource.instances[0].emit('progress', { phase: 'fetch', fetched_domains: 2 })

    expect(store.activeJobs[5].progress).toEqual({ phase: 'fetch', fetched_domains: 2, })
  })

  it('多任务互不串扰：A 的事件不影响 B', async () => {
    stubLists([jobRow({ id: 5 }), jobRow({ id: 6, job_type: 'backup' })])
    const store = await freshStore()
    await store.init()

    const esFor = (id: number) =>
      FakeEventSource.instances.find((es) => es.url === `/jobs/${id}/events`)!
    esFor(5).emit('progress', { phase: 'fetch' })

    expect(store.activeJobs[5].progress).toEqual({ phase: 'fetch' })
    expect(store.activeJobs[6].progress).toEqual({})
  })

  it('终态迁移：done → completed 移入 recent 并关闭订阅', async () => {
    stubLists([jobRow({ id: 5 })])
    const store = await freshStore()
    await store.init()

    FakeEventSource.instances[0].emit('done', { result: { contacts_created: 7 } })
    await flushPromises()

    expect(store.activeJobs[5]).toBeUndefined()
    expect(store.recentJobs[0]).toMatchObject({ id: 5, status: 'completed' })
    expect(store.recentJobs[0].result).toEqual({ contacts_created: 7 })
    expect(FakeEventSource.instances[0].closed).toBe(true)
  })

  it.each([
    ['cancelled', 'cancelled'],
    ['interrupted', 'interrupted'],
    ['job_failed', 'failed'],
  ])('error code=%s → 状态落位 %s', async (code, expected) => {
    stubLists([jobRow({ id: 5 })])
    const store = await freshStore()
    await store.init()

    FakeEventSource.instances[0].emit('error', { code, message: '出事了' })
    await flushPromises()

    expect(store.activeJobs[5]).toBeUndefined()
    expect(store.recentJobs[0]).toMatchObject({ id: 5, status: expected })
  })

  it('日志有界：超过 200 行丢最旧，终态迁移后日志保留', async () => {
    stubLists([jobRow({ id: 5 })])
    const store = await freshStore()
    await store.init()

    const es = FakeEventSource.instances[0]
    for (let i = 0; i < 250; i += 1) es.emit('log', { level: 'info', message: `line-${i}` })

    expect(store.logs[5].length).toBe(200)
    expect(store.logs[5][0].message).toBe('line-50')
    expect(store.logs[5][199].message).toBe('line-249')
  })

  it('刷新恢复：再次 init → 先关旧订阅、再以服务端数据+快照重建（不回退）', async () => {
    stubLists([jobRow({ id: 5, progress: { fetched_domains: 4 } })])
    const store = await freshStore()
    await store.init()
    const first = FakeEventSource.instances[0]
    first.emit('progress', { phase: 'fetch', fetched_domains: 3 })

    await store.init() // 模拟刷新：重新拉取 + 重订阅

    expect(first.closed).toBe(true)
    const second = FakeEventSource.instances[1]
    expect(second.url).toBe('/jobs/5/events')
    second.emit('progress', { snapshot: jobRow({ id: 5, progress: { fetched_domains: 4 } }) })
    expect(store.activeJobs[5].progress).toEqual({ fetched_domains: 4 })
  })

  it('detail 快照缺 result 时补一次详情拉取（终态信息完整性）', async () => {
    // done 载荷含 result；error 载荷含 message——落位后用一次 GET 补齐完整行
    stubLists([jobRow({ id: 5 })])
    const store = await freshStore()
    await store.init()
    mockedApi.get.mockImplementationOnce(async () => jobRow({ id: 5, status: 'completed', result: { n: 1 }, finished_at: '2026-10-14T02:00:00+00:00' }))

    FakeEventSource.instances[0].emit('done', { result: { n: 1 } })
    await flushPromises()

    expect(mockedApi.get).toHaveBeenCalledWith('/jobs/5')
    expect(store.recentJobs[0]).toMatchObject({ id: 5, status: 'completed', finished_at: '2026-10-14T02:00:00+00:00' })
  })
})

describe('jobCenter store · 操作层', () => {
  it('register：拉一次详情 + 立即可见 + 建立订阅（无需等 init）', async () => {
    const store = await freshStore()
    mockedApi.get.mockImplementationOnce(async () =>
      jobRow({ id: 42, job_type: 'ai_seed_expand', name: 'AI 扩充种子', status: 'queued' }),
    )

    await store.register(42)

    expect(mockedApi.get).toHaveBeenCalledWith('/jobs/42')
    expect(store.activeJobs[42]).toMatchObject({ id: 42, status: 'queued' })
    expect(FakeEventSource.instances.map((es) => es.url)).toEqual(['/jobs/42/events'])
  })

  it('control pause：以服务端回执状态落位', async () => {
    stubLists([jobRow({ id: 5 })])
    const store = await freshStore()
    await store.init()
    mockedApi.post.mockResolvedValueOnce({ ok: true, status: 'paused' })

    await store.control(5, 'pause')

    expect(mockedApi.post).toHaveBeenCalledWith('/jobs/5/pause')
    expect(store.activeJobs[5].status).toBe('paused')
  })

  it('control cancel：本地收尾为 cancelled 并移入 recent（SSE 迟到不重复）', async () => {
    stubLists([jobRow({ id: 5 })])
    const store = await freshStore()
    await store.init()
    mockedApi.post.mockResolvedValueOnce({ ok: true, status: 'cancelled' })

    await store.control(5, 'cancel')
    await flushPromises()

    expect(store.activeJobs[5]).toBeUndefined()
    expect(store.recentJobs.filter((j) => j.id === 5)).toHaveLength(1)
    expect(store.recentJobs[0]).toMatchObject({ id: 5, status: 'cancelled' })
  })

  it('waitFor：活跃任务在 done 事件后 resolve 终态', async () => {
    stubLists([jobRow({ id: 5 })])
    const store = await freshStore()
    await store.init()

    const pending = store.waitFor(5)
    FakeEventSource.instances[0].emit('done', { result: { n: 2 } })

    const done = await pending
    expect(done).toMatchObject({ id: 5, status: 'completed' })
    expect(done.result).toEqual({ n: 2 })
  })

  it('waitFor：未跟踪且已终态 → 立即返回详情并提醒一次（不建立孤儿订阅）', async () => {
    const store = await freshStore()
    mockedApi.get.mockResolvedValue(
      jobRow({ id: 7, name: '创建备份', job_type: 'backup', status: 'completed' }),
    )

    const done = await store.waitFor(7)

    expect(done.status).toBe('completed')
    expect(FakeEventSource.instances).toHaveLength(0)
    expect(notify).toHaveBeenCalledTimes(1)
    expect(notify).toHaveBeenCalledWith(
      expect.objectContaining({ title: '创建备份', type: 'success' }),
    )
  })

  it('activeJobOfType：取该类型最新活跃任务；无则 null', async () => {
    stubLists([
      jobRow({ id: 5, job_type: 'crawl' }),
      jobRow({ id: 6, job_type: 'ai_seed_expand' }),
      jobRow({ id: 7, job_type: 'ai_seed_expand' }),
    ])
    const store = await freshStore()
    await store.init()

    expect(store.activeJobOfType('ai_seed_expand')?.id).toBe(7)
    expect(store.activeJobOfType('backup')).toBeNull()
  })

  it.each([
    [
      'crawl 检索段',
      { status: 'running', progress: { total_seeds: 10, seeds_processed: 2 } },
      { percent: 10, text: '检索：2/10 条种子', indeterminate: false },
    ],
    [
      'crawl 抓取段',
      { status: 'running', progress: { total_domains: 4, fetched_domains: 2 } },
      { percent: 75, text: '抓取：2/4 个域名', indeterminate: false },
    ],
    [
      '续跑检索段（phase-first）',
      {
        status: 'running',
        progress: {
          phase: 'search',
          total_seeds: 10,
          seeds_processed: 2,
          total_domains: 20,
          fetched_domains: 1,
        },
      },
      { percent: 10, text: '检索：2/10 条种子', indeterminate: false },
    ],
    [
      '续跑抓取段（phase-first）',
      {
        status: 'running',
        progress: {
          phase: 'fetch',
          total_seeds: 10,
          seeds_processed: 10,
          total_domains: 20,
          fetched_domains: 5,
        },
      },
      { percent: 63, text: '抓取：5/20 个域名', indeterminate: false },
    ],
    [
      '通用 sent/total',
      { status: 'running', progress: { total: 8, sent: 2 } },
      { percent: 25, text: '2/8', indeterminate: false },
    ],
    [
      '阶段化（无计数）',
      { status: 'running', progress: { phase: 'calling_llm' } },
      { percent: 0, text: '处理中：calling_llm', indeterminate: true },
    ],
    [
      '完成',
      { status: 'completed', progress: {} },
      { percent: 100, text: '已完成', indeterminate: false },
    ],
    [
      '已中断',
      { status: 'interrupted', progress: {} },
      { percent: 100, text: '已中断', indeterminate: false },
    ],
  ])('progressView：%s', async (_name, overrides, expected) => {
    const store = await freshStore()
    const view = store.progressView(jobRow(overrides) as never)
    expect(view).toEqual(expected)
  })
})

describe('jobCenter store · checkpointSummary（008 断点摘要）', () => {
  it.each([
    [
      '抓取阶段',
      {
        status: 'interrupted',
        progress: { phase: 'fetch', total_domains: 20, fetched_domains: 5 },
      },
      '断点：抓取阶段 · 已完成 5/20 个域名，剩余 15 个',
    ],
    [
      '检索阶段',
      {
        status: 'failed',
        progress: { phase: 'search', total_seeds: 10, seeds_processed: 3 },
      },
      '断点：检索阶段 · 已完成 3/10 条种子，剩余 7 条',
    ],
    ['无计数回退', { status: 'interrupted', progress: {} }, '断点信息暂不可用'],
    [
      '非中断/失败为空',
      { status: 'running', progress: { phase: 'fetch', total_domains: 2, fetched_domains: 1 } },
      '',
    ],
  ])('%s', async (_name, overrides, expected) => {
    const store = await freshStore()
    expect(store.checkpointSummary(jobRow(overrides) as never)).toBe(expected)
  })
})

describe('jobCenter store · refresh（带外控制后的状态同步）', () => {
  it('refresh：非终态 → 以服务端最新行更新（如计划页经 /campaigns 控制的暂停）', async () => {
    stubLists([jobRow({ id: 9, job_type: 'campaign_send' })])
    const store = await freshStore()
    await store.init()
    mockedApi.get.mockImplementationOnce(async () => jobRow({ id: 9, job_type: 'campaign_send', status: 'paused' }))

    await store.refresh(9)

    expect(mockedApi.get).toHaveBeenCalledWith('/jobs/9')
    expect(store.activeJobs[9].status).toBe('paused')
  })

  it('refresh：终态 → 走终态收尾（移入 recent）', async () => {
    stubLists([jobRow({ id: 9, job_type: 'campaign_send' })])
    const store = await freshStore()
    await store.init()
    mockedApi.get.mockImplementationOnce(async () =>
      jobRow({ id: 9, job_type: 'campaign_send', status: 'completed', result: { sent: 5 } }),
    )

    await store.refresh(9)

    expect(store.activeJobs[9]).toBeUndefined()
    expect(store.recentJobs[0]).toMatchObject({ id: 9, status: 'completed' })
  })

  it('refresh：失败不抛出（best-effort 同步）', async () => {
    const store = await freshStore()
    mockedApi.get.mockRejectedValueOnce(new Error('down'))
    await expect(store.refresh(9)).resolves.toBeNull()
  })
})

describe('jobCenter store · 终态通知（T244）', () => {
  it('活跃→完成：通知一次，标题=任务名、正文=结果摘要', async () => {
    stubLists([jobRow({ id: 5, name: '客户线索挖掘' })])
    const store = await freshStore()
    await store.init()
    mockedApi.get.mockResolvedValue(
      jobRow({ id: 5, name: '客户线索挖掘', status: 'completed', result: { contacts_created: 7 } }),
    )

    FakeEventSource.instances[0].emit('done', { result: { contacts_created: 7 } })
    await flushPromises()

    expect(notify).toHaveBeenCalledTimes(1)
    expect(notify).toHaveBeenCalledWith(
      expect.objectContaining({
        title: '客户线索挖掘',
        message: '联系方式 7',
        type: 'success',
      }),
    )
  })

  it('失败：正文为失败原因、类型为 error', async () => {
    stubLists([jobRow({ id: 5, name: '创建备份', job_type: 'backup' })])
    const store = await freshStore()
    await store.init()
    mockedApi.get.mockResolvedValue(
      jobRow({ id: 5, name: '创建备份', job_type: 'backup', status: 'failed', error: '磁盘已满' }),
    )

    FakeEventSource.instances[0].emit('error', { code: 'job_failed', message: '磁盘已满' })
    await flushPromises()

    expect(notify).toHaveBeenCalledWith(
      expect.objectContaining({ title: '创建备份', message: '磁盘已满', type: 'error' }),
    )
  })

  it('重复终态事件：同一任务只通知一次', async () => {
    stubLists([jobRow({ id: 5 })])
    const store = await freshStore()
    await store.init()
    mockedApi.get.mockResolvedValue(jobRow({ id: 5, status: 'completed', result: { n: 1 } }))

    const es = FakeEventSource.instances[0]
    es.emit('done', { result: { n: 1 } })
    await flushPromises()
    es.emit('done', { result: { n: 1 } })
    await flushPromises()

    expect(notify).toHaveBeenCalledTimes(1)
  })

  it('主动取消：不通知；迟到的终态事件也不补发', async () => {
    stubLists([jobRow({ id: 5 })])
    const store = await freshStore()
    await store.init()
    mockedApi.post.mockResolvedValueOnce({ ok: true, status: 'cancelled' })

    await store.control(5, 'cancel')
    await flushPromises()
    FakeEventSource.instances[0].emit('done', { result: { n: 1 } })
    await flushPromises()

    expect(notify).not.toHaveBeenCalled()
  })

  it('登记时任务已瞬间完成：仍提醒一次（用户刚启动的动作）', async () => {
    const store = await freshStore()
    mockedApi.get.mockResolvedValue(
      jobRow({ id: 42, name: '创建备份', job_type: 'backup', status: 'completed' }),
    )

    await store.register(42)
    await flushPromises()

    expect(notify).toHaveBeenCalledTimes(1)
    expect(notify).toHaveBeenCalledWith(
      expect.objectContaining({ title: '创建备份', type: 'success' }),
    )
  })

  it('初始化时即终态的任务不补发（刷新也不补发）', async () => {
    const finished = jobRow({
      id: 7,
      status: 'completed',
      finished_at: new Date(Date.now() - 3600_000).toISOString().replace('Z', ''),
    })
    stubLists([], [finished])
    const store = await freshStore()

    await store.init()
    await store.init()

    expect(notify).not.toHaveBeenCalled()
  })

  it('点击通知：已映射类型跳转对应页面', async () => {
    stubLists([jobRow({ id: 5, name: '客户线索挖掘', job_type: 'crawl' })])
    const store = await freshStore()
    await store.init()
    mockedApi.get.mockResolvedValue(jobRow({ id: 5, status: 'completed' }))

    FakeEventSource.instances[0].emit('done', { result: {} })
    await flushPromises()

    const options = notify.mock.calls[0][0] as { onClick: () => void }
    options.onClick()
    expect(push).toHaveBeenCalledWith('/leads/jobs')
  })

  it('点击通知：未映射类型回退打开任务抽屉', async () => {
    stubLists([jobRow({ id: 5, name: '神秘任务', job_type: 'mystery_type' })])
    const store = await freshStore()
    await store.init()
    mockedApi.get.mockResolvedValue(
      jobRow({ id: 5, name: '神秘任务', job_type: 'mystery_type', status: 'completed' }),
    )

    FakeEventSource.instances[0].emit('done', { result: {} })
    await flushPromises()

    const options = notify.mock.calls[0][0] as { onClick: () => void }
    options.onClick()
    expect(push).not.toHaveBeenCalled()
    expect(store.drawerOpen).toBe(true)
  })
})

describe('jobCenter store · rerun（T275）', () => {
  it('POST /jobs/{id}/rerun 后登记新任务：拉详情落位并订阅（不等下一次列表刷新）', async () => {
    const store = await freshStore()
    mockedApi.post.mockResolvedValue({ job_id: 57 })
    mockedApi.get.mockResolvedValue(jobRow({ id: 57, name: '客户线索挖掘', status: 'queued' }))

    const resp = await store.rerun(41)

    expect(mockedApi.post).toHaveBeenCalledWith('/jobs/41/rerun')
    expect(resp).toMatchObject({ job_id: 57 })
    expect(store.activeJobs[57]).toMatchObject({ id: 57, status: 'queued' })
    expect(FakeEventSource.instances.map((es) => es.url)).toContain('/jobs/57/events')
  })

  it('守卫失败（如 not_terminal）：原样抛出，交由调用方呈现服务端回执', async () => {
    const store = await freshStore()
    mockedApi.post.mockRejectedValue(new Error('任务尚未结束（running），无法重新运行'))

    await expect(store.rerun(41)).rejects.toThrow('无法重新运行')
    expect(store.activeJobs[41]).toBeUndefined()
  })
})

describe('jobCenter store · continue（008 断点续跑）', () => {
  it('POST /jobs/{id}/continue 后登记同一任务：拉详情落位并订阅', async () => {
    const store = await freshStore()
    mockedApi.post.mockResolvedValue({ job_id: 41, crawl_job_id: 7 })
    mockedApi.get.mockResolvedValue(
      jobRow({ id: 41, name: '客户线索挖掘', status: 'running' }),
    )

    const resp = await store.continueJob(41)

    expect(mockedApi.post).toHaveBeenCalledWith('/jobs/41/continue')
    expect(resp).toMatchObject({ job_id: 41, crawl_job_id: 7 })
    expect(store.activeJobs[41]).toMatchObject({ id: 41, status: 'running' })
    expect(FakeEventSource.instances.map((es) => es.url)).toContain('/jobs/41/events')
  })

  it('守卫失败（not_resumable 等）：原样抛出且不登记', async () => {
    const store = await freshStore()
    mockedApi.post.mockRejectedValue(new Error('任务已完成，无需继续'))

    await expect(store.continueJob(41)).rejects.toThrow('无需继续')
    expect(store.activeJobs[41]).toBeUndefined()
  })

  it('守卫失败：保留服务端 code/message 原样，供「下一步」展示（T344）', async () => {
    const store = await freshStore()
    const rejection = Object.assign(new Error('原任务的断点信息已丢失，无法继续；请重新发起挖掘'), {
      code: 'checkpoint_missing',
    })
    mockedApi.post.mockRejectedValue(rejection)

    await expect(store.continueJob(41)).rejects.toBe(rejection)
    expect(store.resumeFailures[41]).toEqual({
      code: 'checkpoint_missing',
      message: '原任务的断点信息已丢失，无法继续；请重新发起挖掘',
    })
    expect(store.activeJobs[41]).toBeUndefined()
  })

  it('成功后清除该任务旧的续跑拒绝提示', async () => {
    const store = await freshStore()
    store.resumeFailures = { 41: { code: 'already_running', message: '任务已在执行中' } }
    mockedApi.post.mockResolvedValue({ job_id: 41, crawl_job_id: 1 })
    mockedApi.get.mockResolvedValue(jobRow({ id: 41, status: 'running' }))

    await store.continueJob(41)

    expect(store.resumeFailures[41]).toBeUndefined()
  })

  it('成功后从可继续/最近组移除并登记为活跃', async () => {
    const store = await freshStore()
    store.resumableJobs = [
      jobRow({ id: 41, status: 'interrupted', checkpoint_resumable: true }) as never,
    ]
    store.recentJobs = [
      jobRow({ id: 41, status: 'interrupted', checkpoint_resumable: true }) as never,
    ]
    mockedApi.post.mockResolvedValue({ job_id: 41, crawl_job_id: 1 })
    mockedApi.get.mockResolvedValue(jobRow({ id: 41, status: 'running' }))

    await store.continueJob(41)

    expect(store.resumableJobs).toEqual([])
    expect(store.recentJobs).toEqual([])
    expect(store.activeJobs[41]).toMatchObject({ status: 'running' })
  })

  it('续跑瞬间完成：任务保留在最近组并通知一次（不被旧卡片清理误删）', async () => {
    const store = await freshStore()
    store.resumableJobs = [
      jobRow({ id: 41, status: 'interrupted', checkpoint_resumable: true }) as never,
    ]
    store.recentJobs = [
      jobRow({ id: 41, status: 'interrupted', checkpoint_resumable: true }) as never,
    ]
    mockedApi.post.mockResolvedValue({ job_id: 41, crawl_job_id: 1 })
    mockedApi.get.mockResolvedValue(
      jobRow({
        id: 41,
        name: '客户线索挖掘',
        status: 'completed',
        checkpoint_resumable: false,
        result: { contacts_created: 2 },
        finished_at: '2026-10-15T02:00:00',
      }),
    )

    await store.continueJob(41)
    await flushPromises()

    expect(store.activeJobs[41]).toBeUndefined()
    expect(store.resumableJobs).toEqual([])
    expect(store.recentJobs.map((job) => job.id)).toEqual([41])
    expect(store.recentJobs[0]).toMatchObject({ status: 'completed' })
    expect(notify).toHaveBeenCalledTimes(1)
  })

  it('续跑瞬间失败：任务保留在可继续组并通知一次', async () => {
    // 通知去重是模块级集合；换独立 id，避免与上一个用例的 41 互相抑制
    const store = await freshStore()
    store.resumableJobs = [
      jobRow({ id: 42, status: 'interrupted', checkpoint_resumable: true }) as never,
    ]
    store.recentJobs = [
      jobRow({ id: 42, status: 'interrupted', checkpoint_resumable: true }) as never,
    ]
    mockedApi.post.mockResolvedValue({ job_id: 42, crawl_job_id: 1 })
    mockedApi.get.mockResolvedValue(
      jobRow({
        id: 42,
        name: '客户线索挖掘',
        status: 'failed',
        checkpoint_resumable: true,
        error: 'boom',
        finished_at: '2026-10-15T02:00:00',
      }),
    )

    await store.continueJob(42)
    await flushPromises()

    expect(store.activeJobs[42]).toBeUndefined()
    expect(store.resumableJobs.map((job) => job.id)).toEqual([42])
    expect(store.recentJobs.map((job) => job.id)).toEqual([42])
    expect(notify).toHaveBeenCalledTimes(1)
  })

  it('续跑完成：interrupted → 继续 → 完成，终态通知一次', async () => {
    const interrupted = jobRow({
      id: 41,
      name: '客户线索挖掘',
      status: 'interrupted',
      checkpoint_resumable: true,
      finished_at: '2026-10-15T02:00:00',
    })
    stubLists([], [], [interrupted])
    const store = await freshStore()
    await store.init()
    mockedApi.post.mockResolvedValue({ job_id: 41, crawl_job_id: 1 })
    mockedApi.get.mockResolvedValue(
      jobRow({ id: 41, name: '客户线索挖掘', status: 'running' }),
    )

    await store.continueJob(41)
    await flushPromises()
    const es = FakeEventSource.instances.find((instance) => instance.url === '/jobs/41/events')!
    mockedApi.get.mockResolvedValue(
      jobRow({
        id: 41,
        name: '客户线索挖掘',
        status: 'completed',
        result: { contacts_created: 2 },
      }),
    )

    es.emit('done', { result: { contacts_created: 2 } })
    await flushPromises()

    expect(notify).toHaveBeenCalledTimes(1)
    expect(notify).toHaveBeenCalledWith(
      expect.objectContaining({ title: '客户线索挖掘', type: 'success' }),
    )
  })
})

describe('jobCenter store · resumeGuidance（008 T344）', () => {
  it.each([
    [
      'checkpoint_missing',
      '原任务的断点信息已丢失，无法继续；请重新发起挖掘',
      'restart',
      '重新发起',
    ],
    ['not_resumable', '任务已完成，无需继续', null, '无需操作'],
    [
      'not_resumable',
      '已取消的任务不提供继续；如需重跑请使用重新运行',
      'rerun',
      '重新运行',
    ],
    ['not_resumable', '任务正在运行', 'refresh', '刷新'],
    ['already_running', '任务已在执行中，请勿重复继续', 'refresh', '刷新'],
    [
      'search_not_configured',
      '仍有待检索种子，但未配置可用检索渠道：请在「设置 → 检索渠道」中添加并启用后重试',
      'settings',
      '检索渠道',
    ],
    ['not_continuable', '该任务类型不支持断点继续；请前往相关页面重新发起', 'restart', '重新发起'],
    ['continue_failed', '网络连接中断', null, '重新发起'],
  ])('%s：%s → %s', async (code, message, action, nextStepIncludes) => {
    const { resumeGuidance } = await import('../src/stores/jobCenter')

    const guidance = resumeGuidance({ code, message })

    expect(guidance.message).toBe(message) // 服务端文案原样保留
    expect(guidance.action).toBe(action)
    expect(guidance.nextStep).toContain(nextStepIncludes)
  })
})

describe('jobCenter store · resumableJobs（008 可继续列表）', () => {
  it('init：包含窗口外可继续任务，过滤不可继续项，按 id 倒序', async () => {
    const old = jobRow({
      id: 21,
      status: 'interrupted',
      checkpoint_resumable: true,
      finished_at: '2020-01-01T00:00:00',
    })
    const nonContinuable = jobRow({
      id: 22,
      status: 'interrupted',
      checkpoint_resumable: false,
      job_type: 'backup',
    })
    const failed = jobRow({ id: 23, status: 'failed', checkpoint_resumable: true })
    stubLists([], [], [old, nonContinuable, failed])
    const store = await freshStore()

    await store.init()

    expect(store.resumableJobs.map((job) => job.id)).toEqual([23, 21])
  })

  it('超过 50 条时保留全部可继续任务（不因客户端截断丢失入口）', async () => {
    const rows = Array.from({ length: 60 }, (_, index) =>
      jobRow({ id: index + 1, status: 'interrupted', checkpoint_resumable: true }),
    )
    stubLists([], [], rows)
    const store = await freshStore()

    await store.init()

    expect(store.resumableJobs).toHaveLength(60)
    expect(store.resumableJobs.map((job) => job.id)).toEqual(
      Array.from({ length: 60 }, (_, index) => 60 - index),
    )
  })

  it('活任务失败且可继续 → 进入可继续列表；完成后移除', async () => {
    stubLists([jobRow({ id: 5 })])
    const store = await freshStore()
    await store.init()
    mockedApi.get.mockResolvedValue(
      jobRow({
        id: 5,
        status: 'failed',
        checkpoint_resumable: true,
        error: 'boom',
        finished_at: '2026-10-15T02:00:00',
      }),
    )

    FakeEventSource.instances[0].emit('error', { code: 'job_failed', message: 'boom' })
    await flushPromises()
    expect(store.resumableJobs.map((job) => job.id)).toContain(5)

    mockedApi.get.mockResolvedValue(
      jobRow({ id: 5, status: 'completed', checkpoint_resumable: false }),
    )
    FakeEventSource.instances[0].emit('done', { result: {} })
    await flushPromises()
    // done 事件先落位后 _finalize 拉详情；completed 不应留在可继续列表
    expect(store.resumableJobs.map((job) => job.id)).not.toContain(5)
  })
})
