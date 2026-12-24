/**
 * T373 前端测试（010-email-inline-images）：
 * - VariantEditor 展示正文引用素材的缩略图与大小提示；
 * - 预览区使用后端返回的 html 经 v-html 渲染并展示 warnings；
 * - 选择图片后以 multipart 调用 POST /content/assets，并在正文插入 ![文件名](asset:ID)。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import ElementPlus from 'element-plus'
import { createMemoryHistory, createRouter } from 'vue-router'

vi.mock('../src/api/client', () => ({
  api: { get: vi.fn(), post: vi.fn(), put: vi.fn(), del: vi.fn(), upload: vi.fn() },
  ApiError: class ApiError extends Error {},
  sseUrl: (path: string) => path,
}))

import { api } from '../src/api/client'
import type { ContentAssetRow, ContentVariantRow } from '../src/api/types'
import VariantEditor from '../src/views/content/VariantEditor.vue'

const mockedApi = vi.mocked(api)

// jsdom 无 ResizeObserver（Element Plus 部分组件依赖）
const g = globalThis as unknown as Record<string, unknown>
if (!g.ResizeObserver) {
  g.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  }
}

const asset: ContentAssetRow = {
  id: 7,
  filename: '样品图.png',
  mime: 'image/png',
  size_bytes: 240 * 1024,
  sha256: 'abc',
  url: '/api/v1/content/assets/7/raw',
  markdown: '![样品图.png](asset:7)',
  created_at: null,
}

const variant: ContentVariantRow = {
  id: 1,
  theme_id: 1,
  lang: 'zh',
  status: 'draft',
  source: 'manual',
  parent_variant_id: null,
  current: {
    id: 1,
    variant_id: 1,
    version_no: 1,
    subject: 'Hi {{company_name}}',
    body_md: 'Hello {{company_name}}\n![样品图](asset:7)',
    variables: ['company_name'],
    change_note: null,
    created_by: 'user',
    created_at: null,
  },
  created_at: null,
  updated_at: null,
}

async function mountEditor() {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/content', component: { template: '<div />' } },
      { path: '/content/variants/:id', component: VariantEditor },
      { path: '/content/variants/:id/versions', component: { template: '<div />' } },
    ],
  })
  await router.push('/content/variants/1')
  await router.isReady()
  const wrapper = mount(VariantEditor, {
    global: { plugins: [ElementPlus, router] },
  })
  await flushPromises()
  return wrapper
}

beforeEach(() => {
  vi.clearAllMocks()
  document.body.innerHTML = ''
  mockedApi.get.mockImplementation(async (path: string) => {
    if (path === '/content/variants/1') return variant
    if (path === '/content/themes/1') {
      return {
        id: 1,
        name: '图片主题',
        content_type: 'email',
        master_lang: 'zh',
        description: null,
        variants_count: 1,
        created_at: null,
        updated_at: null,
      }
    }
    if (path === '/content/assets') return [asset]
    if (path === '/companies') return { items: [], total: 0, page: 1, page_size: 200 }
    throw new Error(`unexpected GET ${path}`)
  })
  mockedApi.post.mockResolvedValue({
    subject: 'Hi ACME',
    body: 'Hello ACME\n[图片: 样品图]',
    html: '<p>Hello ACME<br/><img src="/api/v1/content/assets/7/raw" alt="样品图"></p>',
    warnings: ['图片素材 #9 不存在或已删除，已保留文字说明：[图片: 缺失]'],
  })
  mockedApi.upload.mockResolvedValue({
    id: 8,
    filename: '新品.png',
    mime: 'image/png',
    size_bytes: 320 * 1024,
    sha256: 'def',
    url: '/api/v1/content/assets/8/raw',
    markdown: '![新品.png](asset:8)',
    created_at: null,
  })
})

describe('VariantEditor · 图片素材与 HTML 预览', () => {
  it('展示引用图片缩略图与大小，并用后端 html 渲染预览与告警', async () => {
    const wrapper = await mountEditor()

    const strip = wrapper.find('[data-test="variant-assets"]')
    expect(strip.exists()).toBe(true)
    expect(strip.text()).toContain('样品图.png')
    expect(strip.text()).toContain('240 KB')
    const thumb = strip.find('img')
    expect(thumb.exists()).toBe(true)
    expect(thumb.attributes('src')).toContain('/api/v1/content/assets/7/raw')

    const preview = wrapper.find('[data-test="preview-html"]')
    expect(preview.exists()).toBe(true)
    expect(preview.html()).toContain('Hello ACME')
    expect(preview.find('img').attributes('alt')).toBe('样品图')
    expect(preview.find('img').attributes('src')).toContain('/api/v1/content/assets/7/raw')
    expect(wrapper.text()).toContain('图片素材 #9 不存在或已删除')
  })

  it('选择图片后调用 multipart 上传接口并在正文插入 Markdown 引用', async () => {
    const wrapper = await mountEditor()
    const input = wrapper.find('[data-test="image-file-input"]')
    expect(input.exists()).toBe(true)

    const file = new File([new Uint8Array([1, 2, 3])], '新品.png', { type: 'image/png' })
    Object.defineProperty(input.element, 'files', { value: [file], configurable: true })
    await input.trigger('change')
    await flushPromises()

    expect(mockedApi.upload).toHaveBeenCalledTimes(1)
    const [path, form] = mockedApi.upload.mock.calls[0]
    expect(path).toBe('/content/assets')
    expect(form).toBeInstanceOf(FormData)
    expect((form as FormData).get('file')).toBe(file)

    const textarea = wrapper.find('textarea').element as HTMLTextAreaElement
    expect(textarea.value).toContain('![新品.png](asset:8)')
  })
})
