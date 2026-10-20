/**
 * 008 T339 挖掘任务页：关联任务摘要、范围快照文案与行内「继续」。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import ElementPlus from 'element-plus'
import { createPinia, setActivePinia } from 'pinia'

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
  store: ReturnType<typeof useJobCenterStore>
}> {
  const wrapper = mount(CrawlJobs, {
    global: { plugins: [ElementPlus, i18n] },
    attachTo: document.body,
  })
  await flushPromises()
  return { wrapper, store: useJobCenterStore() }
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
