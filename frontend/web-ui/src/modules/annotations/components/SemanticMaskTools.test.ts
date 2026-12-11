import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { i18n } from '@/platform/i18n'
import SemanticMaskTools from './SemanticMaskTools.vue'
import { getImage, getSemanticMask, type AnnotationSample, type Draft } from '../services/annotation.service'
import { decodeMask, encodeMaskEdit, IGNORE } from '../services/semantic-mask'

vi.mock('../services/annotation.service', () => ({ getImage: vi.fn(), getSemanticMask: vi.fn() }))
vi.mock('../services/semantic-mask', async importOriginal => ({
  ...await importOriginal<typeof import('../services/semantic-mask')>(),
  decodeMask: vi.fn(), encodeMaskEdit: vi.fn(),
}))

const draft: Draft = {
  objects: [], disposition: 'normal', reason: '', is_anomalous: null,
  semantic_mask: { sha256: 'saved', encoding: 'uint16le-gzip-v1', width: 5, height: 3, category_ids: [7], valid_pixels: 15 },
}
const sample: AnnotationSample = { id: 'sample', ordinal: 0, file_name: 'photo.png', width: 5, height: 3, image_digest: 'image', revision: 3, status: 'annotated', annotation_source: 'manual', draft }
const categories = [{ id: 7, name: 'part', color: '#9977cc', enabled: true, description: '' }]
const pixels = () => Uint16Array.of(0, 0, 0, 0, 0, 0, 8, 8, 0, 0, 0, 0, 0, 0, 0)
let wrapper: ReturnType<typeof mount<typeof SemanticMaskTools>> | undefined

beforeEach(() => {
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} })
  vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:semantic-test')
  vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, 5, 3))
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({
    createImageData: (width: number, height: number) => ({ data: new Uint8ClampedArray(width * height * 4) }),
    putImageData: vi.fn(),
  } as unknown as CanvasRenderingContext2D)
  vi.mocked(getImage).mockResolvedValue(new Blob())
  vi.mocked(getSemanticMask).mockResolvedValue(new Blob())
  vi.mocked(decodeMask).mockResolvedValue(pixels())
  vi.mocked(encodeMaskEdit).mockResolvedValue('encoded-mask')
})

afterEach(() => {
  wrapper?.unmount()
  wrapper = undefined
  vi.resetAllMocks()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

async function open(readonly = false) {
  const page = mount(SemanticMaskTools, {
    props: { job: 'job', sample, draft, categories, readonly, saving: false },
    global: { plugins: [i18n] },
  })
  wrapper = page
  await flushPromises()
  await page.get('img').trigger('load')
  return page
}

it('loads the referred mask and paints Ignore around a locked class', async () => {
  const page = await open()
  expect(getSemanticMask).toHaveBeenCalledWith('job', 'sample', 'saved', expect.any(AbortSignal))
  expect(page.emitted('ready')?.at(-1)).toEqual([true])
  await page.get('input[aria-label="画笔直径"]').setValue('1')
  await page.get('button[aria-label="锁定 part"]').trigger('click')
  await page.findAll('button').find(button => /忽略|Ignore/.test(button.text()))!.trigger('click')
  const viewport = page.get('.semantic-viewport')
  Object.defineProperty(viewport.element, 'setPointerCapture', { value: () => {} })
  viewport.element.dispatchEvent(new PointerEvent('pointerdown', { button: 0, clientX: 0, clientY: 1, pointerId: 1, bubbles: true }))
  viewport.element.dispatchEvent(new PointerEvent('pointerup', { button: 0, clientX: 4, clientY: 1, pointerId: 1, bubbles: true }))
  await flushPromises()
  expect(encodeMaskEdit).toHaveBeenCalledWith(Uint16Array.of(0, 0, 0, 0, 0, IGNORE, 8, 8, IGNORE, IGNORE, 0, 0, 0, 0, 0))
  expect(page.emitted('change')?.[0]?.[0]).toEqual({ objects: [], disposition: 'normal', reason: '', is_anomalous: null, semantic_mask_edit: 'encoded-mask' })
})

it('renders the saved mask in read-only review without editing controls', async () => {
  const page = await open(true)
  expect(getSemanticMask).toHaveBeenCalled()
  expect(page.emitted('ready')?.at(-1)).toEqual([true])
  expect(page.find('button[aria-label="画笔"]').exists()).toBe(false)
  expect(page.find('button[aria-label="锁定 part"]').exists()).toBe(false)
  expect(page.emitted('change')).toBeUndefined()
})

it('hides a layer without editing its pixels and erases to background independently of the brush class', async () => {
  const page = await open()
  const context = vi.mocked(HTMLCanvasElement.prototype.getContext).mock.results[0]?.value as CanvasRenderingContext2D
  const imageData = () => vi.mocked(context.putImageData).mock.lastCall?.[0].data
  expect(imageData()?.[6 * 4 + 3]).toBe(255)
  await page.get('button[aria-label="隐藏 part"]').trigger('click')
  expect(imageData()?.[6 * 4 + 3]).toBe(0)
  expect(page.emitted('change')).toBeUndefined()
  await page.get('button[aria-label="显示 part"]').trigger('click')
  expect(imageData()?.[6 * 4 + 3]).toBe(255)
  await page.get('input[aria-label="叠加透明度"]').setValue('75')
  expect(page.get('canvas').element.style.opacity).toBe('0.75')

  await page.get('input[aria-label="画笔直径"]').setValue('1')
  await page.get('button[aria-label="橡皮"]').trigger('click')
  expect(page.get('.semantic-toolbar').text()).toContain('背景')
  const viewport = page.get('.semantic-viewport')
  Object.defineProperty(viewport.element, 'setPointerCapture', { value: () => {} })
  for (const type of ['pointerdown', 'pointerup']) {
    viewport.element.dispatchEvent(new PointerEvent(type, { button: 0, clientX: 1, clientY: 1, pointerId: 1, bubbles: true }))
  }
  await flushPromises()
  expect(encodeMaskEdit).toHaveBeenCalledWith(Uint16Array.of(0, 0, 0, 0, 0, 0, 0, 8, 0, 0, 0, 0, 0, 0, 0))
  await page.get('button[aria-label="画笔"]').trigger('click')
  expect(page.get('.semantic-toolbar').text()).toContain('part')
})
