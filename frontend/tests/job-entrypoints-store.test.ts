/**
 * T236 页面级启动点收敛（红→绿）：watchJob 轮询 → store.register + store.waitFor（SSE 驱动）。
 * 代表用例：备份页创建备份 / 种子导入页回灌——启动即登记（任务中心可见、建立订阅），
 * done 事件驱动既有完成逻辑（成功提示与列表/报告刷新）。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import ElementPlus, { ElMessageBox } from 'element-plus'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'

import { api } from '../src/api/client'
import { useJobCenterStore } from '../src/stores/jobCenter'
import Backup from '../src/views/settings/Backup.vue'
import SeedsImportExport from '../src/views/seeds/ImportExport.vue'
import LeadsImportExport from '../src/views/leads/ImportExport.vue'
import RecordTable from '../src/views/campaigns/RecordTable.vue'
import CrawlJobs from '../src/views/leads/CrawlJobs.vue'
import { i18n } from '../src/i18n'

vi.mock('../src/api/client', () => ({
  api: { get: vi.fn(), post: vi.fn(), put: vi.fn(), del: vi.fn() },
  ApiError: class ApiError extends Error {},
  sseUrl: (path: string) => path,
}))

const mockedApi = vi.mocked(api)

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
    id: 9,
    job_type: 'backup',
    name: '创建备份',
    status: 'running',
    progress: { phase: 'copying' },
    result: null,
    error: null,
    ref_type: null,
    ref_id: null,
    created_at: '2026-10-14T01:00:00+00:00',
    started_at: '2026-10-14T01:00:01+00:00',
    finished_at: null,
    can_pause: false,
    rerunnable: false,
    checkpoint_resumable: false,
    ...overrides,
  }
}

async function mountView(component: unknown, route = '/'): Promise<VueWrapper> {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/', component: { template: '<div />' } }],
  })
  await router.push(route)
  await router.isReady()
  const wrapper = mount(component as never, {
    global: { plugins: [createPinia(), ElementPlus, router, i18n] },
    attachTo: document.body,
  })
  await flushPromises()
  return wrapper
}

beforeEach(() => {
  vi.restoreAllMocks()
  setActivePinia(createPinia())
  vi.clearAllMocks()
  FakeEventSource.instances = []
  vi.stubGlobal('EventSource', FakeEventSource)
  document.body.innerHTML = ''
})

describe('页面级启动点 · 任务中心收敛', () => {
  it('备份页创建备份：登记进任务中心（建立订阅），done 驱动完成逻辑', async () => {
    let detailCalls = 0
    mockedApi.get.mockImplementation(async (path: string) => {
      if (path === '/backups') return { items: [], total: 0, page: 1, page_size: 20 }
      if (path === '/jobs/9') {
        detailCalls += 1
        return jobRow({
          status: detailCalls === 1 ? 'running' : 'completed',
          result: { path: '/tmp/saler-backup.db' },
        })
      }
      return {}
    })
    mockedApi.post.mockResolvedValueOnce({ job_id: 9 })

    const wrapper = await mountView(Backup)
    const button = wrapper.findAll('button').find((b) => b.text().includes('创建备份'))
    await button!.trigger('click')
    await flushPromises()

    expect(mockedApi.post).toHaveBeenCalledWith('/backups', {})
    expect(FakeEventSource.instances.map((es) => es.url)).toContain('/jobs/9/events')

    const listBefore = mockedApi.get.mock.calls.filter(([p]) => p === '/backups').length
    const es = FakeEventSource.instances.find((item) => item.url === '/jobs/9/events')!
    es.emit('done', { result: { path: '/tmp/saler-backup.db' } })
    await flushPromises()

    const listAfter = mockedApi.get.mock.calls.filter(([p]) => p === '/backups').length
    expect(listAfter).toBeGreaterThan(listBefore) // 完成后刷新备份列表
  })

  it('种子导入页回灌：登记进任务中心，done 后报告落位', async () => {
    let detailCalls = 0
    mockedApi.get.mockImplementation(async (path: string) => {
      if (path === '/graph/nodes') return { items: [], total: 0, page: 1, page_size: 500 }
      if (path === '/jobs/9') {
        detailCalls += 1
        return jobRow({
          job_type: 'ingest_harvest',
          name: '回灌收割结果',
          rerunnable: true,
          status: detailCalls === 1 ? 'running' : 'completed',
          result: { matched: 3, new_domains: 2, dup_domains: 1, unmatched_queries: [] },
        })
      }
      return {}
    })
    mockedApi.post.mockResolvedValueOnce({ job_id: 9 })

    const wrapper = await mountView(SeedsImportExport)
    const pathInput = wrapper
      .findAll('input')
      .find((input) => (input.element as HTMLInputElement).placeholder.includes('绝对路径'))
    await pathInput!.setValue('/tmp/harvest.jsonl')
    const button = wrapper.findAll('button').find((b) => b.text().trim() === '回灌')
    await button!.trigger('click')
    await flushPromises()

    expect(mockedApi.post).toHaveBeenCalledWith('/seeds/ingest', {
      path: '/tmp/harvest.jsonl',
      content: null,
    })
    expect(FakeEventSource.instances.map((es) => es.url)).toContain('/jobs/9/events')

    const es = FakeEventSource.instances.find((item) => item.url === '/jobs/9/events')!
    es.emit('done', { result: { matched: 3, new_domains: 2, dup_domains: 1, unmatched_queries: [] } })
    await flushPromises()

    expect(wrapper.text()).toContain('匹配查询 3')
  })
})

describe('页面级启动点 · 同型活跃提示（T242）', () => {
  /** 挂载后写入一个同类型活跃任务（组件与测试共享同一 pinia 实例）。 */
  function seedActiveJob(jobType: string, id = 42) {
    const store = useJobCenterStore()
    store.activeJobs[id] = jobRow({
      id,
      job_type: jobType,
      name: '进行中的同类任务',
      status: 'running',
    }) as never
    return store
  }

  function fillIngest(wrapper: VueWrapper) {
    const pathInput = wrapper
      .findAll('input')
      .find((input) => (input.element as HTMLInputElement).placeholder.includes('绝对路径'))
    return pathInput!.setValue('/tmp/harvest.jsonl')
  }

  it('回灌：同型活跃 → 确认提示；取消转入任务中心，不启动', async () => {
    const confirm = vi.spyOn(ElMessageBox, 'confirm').mockRejectedValue('cancel')
    mockedApi.get.mockResolvedValue({ items: [], total: 0, page: 1, page_size: 500 })
    const wrapper = await mountView(SeedsImportExport)
    const store = seedActiveJob('ingest_harvest')
    await fillIngest(wrapper)

    const button = wrapper.findAll('button').find((b) => b.text().trim() === '回灌')!
    await button.trigger('click')
    await flushPromises()

    expect(confirm).toHaveBeenCalledTimes(1)
    expect(mockedApi.post).not.toHaveBeenCalled()
    expect(store.drawerOpen).toBe(true)
  })

  it('回灌：确认后仍可启动（不硬性阻止）', async () => {
    vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm' as never)
    mockedApi.get.mockImplementation(async (path: string) =>
      path === '/jobs/9'
        ? jobRow({ id: 9, job_type: 'ingest_harvest', status: 'running' })
        : { items: [], total: 0, page: 1, page_size: 500 },
    )
    mockedApi.post.mockResolvedValueOnce({ job_id: 9 })
    const wrapper = await mountView(SeedsImportExport)
    seedActiveJob('ingest_harvest')
    await fillIngest(wrapper)

    const button = wrapper.findAll('button').find((b) => b.text().trim() === '回灌')!
    await button.trigger('click')
    await flushPromises()

    expect(mockedApi.post).toHaveBeenCalledWith('/seeds/ingest', {
      path: '/tmp/harvest.jsonl',
      content: null,
    })
  })

  it('检索扩充：同型活跃 → 取消后不启动并打开任务中心', async () => {
    vi.spyOn(ElMessageBox, 'confirm').mockRejectedValue('cancel')
    mockedApi.get.mockResolvedValue({ items: [], total: 0, page: 1, page_size: 500 })
    const wrapper = await mountView(SeedsImportExport)
    const store = seedActiveJob('seed_discover')

    const textarea = wrapper
      .findAll('textarea')
      .find((el) => (el.element as HTMLTextAreaElement).placeholder.includes('每行一个检索关键词'))
    await textarea!.setValue('power fittings distributor kenya')
    const button = wrapper.findAll('button').find((b) => b.text().trim() === '开始扩充')!
    await button.trigger('click')
    await flushPromises()

    expect(mockedApi.post).not.toHaveBeenCalled()
    expect(store.drawerOpen).toBe(true)
  })

  it('名单导入：同型活跃 → 确认后仍可启动', async () => {
    vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm' as never)
    mockedApi.get.mockResolvedValue(jobRow({ id: 9, job_type: 'company_import', status: 'running' }))
    mockedApi.post.mockResolvedValueOnce({ job_id: 9 })
    const wrapper = await mountView(LeadsImportExport)
    seedActiveJob('company_import')

    const input = wrapper
      .findAll('input')
      .find((el) => (el.element as HTMLInputElement).placeholder.includes('绝对路径'))
    await input!.setValue('/tmp/companies.csv')
    const button = wrapper.findAll('button').find((b) => b.text().trim() === '开始导入')!
    await button.trigger('click')
    await flushPromises()

    expect(mockedApi.post).toHaveBeenCalledWith('/companies/import', {
      path: '/tmp/companies.csv',
      content: null,
    })
  })

  it('重试发送：同型活跃 → 确认后才提交', async () => {
    const confirm = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm' as never)
    const failedRow = {
      id: 31,
      round_no: 1,
      company_name: 'Acme',
      contact_value: 'sales@acme.test',
      channel_name: 'SMTP',
      lang_used: 'en',
      fallback_used: false,
      status: 'failed',
      skip_reason: null,
      error: 'timeout',
    }
    mockedApi.get.mockResolvedValue({ items: [failedRow], total: 1, page: 1, page_size: 50 })
    mockedApi.post.mockResolvedValueOnce({ reset: 1, job_id: null })

    const pinia = createPinia()
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: '/campaigns/:id/records', component: { template: '<div />' } }],
    })
    await router.push('/campaigns/3/records')
    await router.isReady()
    const wrapper = mount(RecordTable, {
      global: { plugins: [pinia, ElementPlus, router, i18n] },
      attachTo: document.body,
    })
    await flushPromises()
    seedActiveJob('campaign_send')

    const table = wrapper.findComponent({ name: 'ElTable' })
    table.vm.$emit('selection-change', [failedRow])
    await flushPromises()
    const button = wrapper.findAll('button').find((b) => b.text().includes('重试失败项'))!
    await button.trigger('click')
    await flushPromises()

    expect(confirm).toHaveBeenCalledTimes(1)
    expect(mockedApi.post).toHaveBeenCalledWith('/campaigns/3/records/retry', {
      record_ids: [31],
    })
  })

  it('启动挖掘：同型活跃 → 确认后才提交', async () => {
    const confirm = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm' as never)
    mockedApi.get.mockImplementation(async (path: string) => {
      if (path === '/crawl/jobs') return { items: [], total: 0, page: 1, page_size: 50 }
      if (path === '/seeds') return { items: [], total: 0, page: 1, page_size: 200 }
      if (path === '/jobs/9')
        return jobRow({ id: 9, job_type: 'crawl', status: 'running', ref_type: 'crawl_job', ref_id: 1 })
      return {}
    })
    mockedApi.post.mockResolvedValueOnce({ job_id: 9, crawl_job_id: 1 })
    const wrapper = await mountView(CrawlJobs)
    seedActiveJob('crawl')

    const startBtn = wrapper.findAll('button').find((b) => b.text().includes('启动挖掘'))!
    await startBtn.trigger('click')
    await flushPromises()
    const submit = wrapper.findAll('button').find((b) => b.text().trim() === '启动')!
    await submit.trigger('click')
    await flushPromises()

    expect(confirm).toHaveBeenCalledTimes(1)
    expect(mockedApi.post).toHaveBeenCalledWith('/crawl/jobs', {
      seed_ids: null,
      config: expect.any(Object),
    })
  })
})
