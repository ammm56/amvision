import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { i18n } from '@/platform/i18n'
import * as api from '../services/annotation.service'
import AnomalyTools from './AnomalyTools.vue'

vi.mock('../services/annotation.service', () => ({
  getImage: vi.fn(),
}))

const obj1: api.AnnotationObject = {
  id: 'anom-1',
  category_id: 1,
  bbox: null,
  polygons: [[10, 10, 50, 10, 50, 50, 10, 50]],
  holes: [],
  rle: null,
  keypoints: [],
  rotation: 0,
}

const sample: api.AnnotationSample = {
  id: 'sample-1',
  ordinal: 0,
  file_name: 'defect.png',
  width: 100,
  height: 100,
  image_digest: 'sha',
  revision: 1,
  status: 'annotated',
  annotation_source: 'manual',
  draft: {
    objects: [obj1],
    disposition: 'normal',
    reason: '',
    is_anomalous: true,
  },
}

const categories: api.Category[] = [
  { id: 1, name: 'scratch', color: '#ef4444', description: '', enabled: true },
]

let originalDecode: PropertyDescriptor | undefined

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(api.getImage).mockResolvedValue(new Blob(['png'], { type: 'image/png' }))
  vi.stubGlobal('URL', {
    createObjectURL: vi.fn(() => 'blob:mock-anomaly'),
    revokeObjectURL: vi.fn(),
  })
  originalDecode = Object.getOwnPropertyDescriptor(HTMLImageElement.prototype, 'decode')
  Object.defineProperty(HTMLImageElement.prototype, 'decode', {
    configurable: true,
    value: vi.fn().mockResolvedValue(undefined),
  })
})

afterEach(() => {
  if (originalDecode) {
    Object.defineProperty(HTMLImageElement.prototype, 'decode', originalDecode)
  } else {
    delete (HTMLImageElement.prototype as unknown as { decode?: unknown }).decode
  }
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

it('supports crosshair toggle, locked edit guard, duplicate emit, and hidden objects in AnomalyTools', async () => {
  const view = mount(AnomalyTools, {
    props: {
      job: 'job-1',
      sample,
      draft: sample.draft,
      categories,
      selected: 'anom-1',
      readonly: false,
      required: true,
      showCrosshair: false,
      lockedIds: ['anom-1'],
      hiddenIds: [],
    },
    global: { plugins: [i18n] },
  })
  await flushPromises()

  try {
    const crosshairBtn = view.find('button[aria-label="切换十字准星 (X)"]')
    expect(crosshairBtn.attributes('aria-pressed')).toBe('false')
    await crosshairBtn.trigger('click')
    expect(view.emitted('toggleCrosshair')).toHaveLength(1)

    const dupBtn = view.find('button[aria-label="复制所选 (Ctrl+D)"]')
    expect(dupBtn.attributes('disabled')).toBeDefined()

    // 锁定状态按压选中区域顶点时不应产生编辑改写
    view.find('canvas').element.dispatchEvent(new PointerEvent('pointerdown', { button: 0, clientX: 10, clientY: 10, bubbles: true }))
    await view.vm.$nextTick()
    expect(view.emitted('change')).toBeUndefined()

    // 解锁后允许触发复制事件，并支持 hiddenIds 切换不报错
    await view.setProps({ lockedIds: [], hiddenIds: ['anom-1'], showCrosshair: true })
    expect(crosshairBtn.attributes('aria-pressed')).toBe('true')
    expect(dupBtn.attributes('disabled')).toBeUndefined()
    await dupBtn.trigger('click')
    expect(view.emitted('duplicateSelected')).toHaveLength(1)
  } finally {
    view.unmount()
  }
})
