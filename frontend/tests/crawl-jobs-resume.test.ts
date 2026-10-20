/**
 * 008 T339 挖掘任务页：关联任务摘要、范围快照文案与行内「继续」。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import ElementPlus from 'element-plus'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter, type Router } from 'vue-router'

vi.mock('../src/api/client', () => ({
  api: { get: vi.fn(), post: vi.fn(), put: vi.fn(), del: vi.fn() },
  ApiError: class ApiError extends Error {},
  sseUrl: (path: string) => path,
}))

vi.mock('../src/composables/useSameTypeGuard', () => ({
  confirmSameTypeLaunch: vi.fn().mockResolvedValue(true),
}))

import { api } from '../src/api/client'
import CrawlJobs from '../src/views/leads/CrawlJobs.vue'
import { i18n } from '../src/i18n'
import { useJobCenterStore } from '../src/stores/jobCenter'

const mockedApi = vi.mocked(api)

function crawlRow(overrides: Record<string, unknown> = {}) {
  return {
    id: 7,
    name: '客户线索挖掘',
    scope: { mode: 'all_pending', seed_ids: [1, 2], requested_seed_ids: null },
    config: {},
    status: 'interrupted',
    stats: { domains_done: 5 },
    started_at: null,
    finished_at: null,
    created_at: '2026-10-14T01:00:00+00:00',
    job: {
      id: 9,
      status: 'interrupted',
      checkpoint_resumable: true,
      progress: { phase: 'fetch', total_domains: 20, fetched_domains: 5 },
    },
    ...overrides,
  }
}

function activeJob(overrides: Record<string, unknown> = {}) {
  return {
    id: 9,
    job_type: 'crawl',
    name: '客户线索挖掘',
    status: 'running',
    progress: {},
    result: null,
    error: null,
    ref_type: 'crawl_job',
    ref_id: 7,
    created_at: null,
    started_at: null,
    finished_at: null,
    can_pause: true,
    rerunnable: true,
    checkpoint_resumable: false,
    ...overrides,
  }
}

function stubApi(row: unknown = crawlRow()) {
  mockedApi.get.mockImplementation(async (path: string) => {
    if (path === '/crawl/jobs') {
      return { items: [row], total: 1, page: 1, page_size: 50 }
    }
    if (path === '/seeds') return { items: [], total: 0, page: 1, page_size: 200 }
    return {}
  })
}

async function mountPage(): Promise<{
  wrapper: VueWrapper
  router: Router
  store: ReturnType<typeof useJobCenterStore>
}> {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', component: { template: '<div />' } },
      { path: '/leads/jobs', component: { template: '<div />' } },
      { path: '/settings/search', component: { template: '<div />' } },
    ],
  })
  await router.push('/leads/jobs')
  const wrapper = mount(CrawlJobs, {
    global: { plugins: [ElementPlus, i18n, router] },
    attachTo: document.body,
  })
  await flushPromises()
  return { wrapper, router, store: useJobCenterStore() }
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
  document.body.innerHTML = ''
  stubApi()
})

describe('CrawlJobs · 断点续跑（008）', () => {
  it('行内展示范围快照、断点摘要与继续按钮', async () => {
    const { wrapper } = await mountPage()

    expect(wrapper.text()).toContain('全部待执行种子（快照 2 条）')
    const checkpoint = wrapper.find('[data-test="crawl-checkpoint"]')
    expect(checkpoint.text()).toContain('抓取阶段')
    expect(checkpoint.text()).toContain('5/20')
    expect(wrapper.find('[data-test="crawl-continue"]').exists()).toBe(true)
  })

  it('行内展示配置快照，续跑沿用的参数可见（FR-008）', async () => {
    stubApi(
      crawlRow({
        config: {
          concurrency: 3,
          per_host_delay_s: 1.5,
          max_pages_per_site: 6,
          respect_robots: false,
        },
      }),
    )

    const { wrapper } = await mountPage()

    expect(wrapper.text()).toContain('并发 3')
    expect(wrapper.text()).toContain('间隔 1.5s')
    expect(wrapper.text()).toContain('单站 6 页')
  })

  it('不可继续/已完成行不显示继续按钮；显式范围文案正确', async () => {
    stubApi(
      crawlRow({
        status: 'completed',
        scope: { mode: 'explicit', seed_ids: [1] },
        job: {
          id: 9,
          status: 'completed',
          checkpoint_resumable: false,
          progress: {},
        },
      }),
    )

    const { wrapper } = await mountPage()

    expect(wrapper.text()).toContain('指定种子 1 条')
    expect(wrapper.find('[data-test="crawl-continue"]').exists()).toBe(false)
  })

  it('点击继续 → store.continueJob(job id) 并选中该明细', async () => {
    const { wrapper, store } = await mountPage()
    store.activeJobs = { 9: activeJob() as never }
    const resume = vi
      .spyOn(store, 'continueJob')
      .mockResolvedValue({ job_id: 9, crawl_job_id: 7 } as never)

    await wrapper.find('[data-test="crawl-continue"]').trigger('click')
    await flushPromises()

    expect(resume).toHaveBeenCalledWith(9)
    expect(wrapper.find('[data-test="monitor-card"]').text()).toContain('任务 #9')
  })
})

describe('CrawlJobs · 续跑失败下一步（008 T344）', () => {
  it('checkpoint_missing：原因原样展示，「重新发起」打开启动挖掘对话框', async () => {
    const { wrapper, store } = await mountPage()
    const message = '原任务的断点信息已丢失，无法继续；请重新发起挖掘'
    store.resumeFailures = { 9: { code: 'checkpoint_missing', message } }
    await flushPromises()

    const guidance = wrapper.find('[data-test="resume-guidance"]')
    expect(guidance.text()).toContain(message)
    expect(guidance.text()).toContain('重新发起')

    await wrapper.find('[data-test="resume-restart"]').trigger('click')
    await flushPromises()

    expect(mockedApi.get).toHaveBeenCalledWith('/seeds', {
      review_status: 'approved',
      status: 'pending',
      page_size: 200,
      sort: 'priority',
    })
  })

  it('not_resumable（已取消）：「重新运行」创建新任务', async () => {
    const { wrapper, store } = await mountPage()
    store.resumeFailures = {
      9: { code: 'not_resumable', message: '已取消的任务不提供继续；如需重跑请使用重新运行' },
    }
    const rerun = vi.spyOn(store, 'rerun').mockResolvedValue({ job_id: 57 } as never)
    await flushPromises()

    const guidance = wrapper.find('[data-test="resume-guidance"]')
    expect(guidance.text()).toContain('已取消的任务不提供继续')
    await wrapper.find('[data-test="resume-rerun"]').trigger('click')
    await flushPromises()

    expect(rerun).toHaveBeenCalledWith(9)
    expect(store.resumeFailures[9]).toBeUndefined()
  })

  it('search_not_configured：原因原样展示并跳转检索渠道设置', async () => {
    const { wrapper, router, store } = await mountPage()
    const message =
      '仍有待检索种子，但未配置可用检索渠道：请在「设置 → 检索渠道」中添加并启用后重试'
    store.resumeFailures = { 9: { code: 'search_not_configured', message } }
    await flushPromises()

    expect(wrapper.find('[data-test="resume-guidance"]').text()).toContain(message)
    await wrapper.find('[data-test="resume-settings"]').trigger('click')
    await flushPromises()

    expect(router.currentRoute.value.path).toBe('/settings/search')
  })

  it('没有续跑失败时「下一步」列为空占位', async () => {
    const { wrapper } = await mountPage()

    expect(wrapper.find('[data-test="resume-guidance"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('下一步')
    expect(wrapper.text()).toContain('—')
  })
})
