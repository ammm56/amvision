import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { i18n } from '@/platform/i18n'
import * as api from '../services/annotation.service'
import { instancePixels } from '../services/instance-mask'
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
let originalCreateObjectURL: typeof URL.createObjectURL
let originalRevokeObjectURL: typeof URL.revokeObjectURL

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(api.getImage).mockResolvedValue(new Blob(['png'], { type: 'image/png' }))
  originalCreateObjectURL = URL.createObjectURL
  originalRevokeObjectURL = URL.revokeObjectURL
  URL.createObjectURL = vi.fn(() => 'blob:mock-anomaly')
  URL.revokeObjectURL = vi.fn()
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
  URL.createObjectURL = originalCreateObjectURL
  URL.revokeObjectURL = originalRevokeObjectURL
  vi.restoreAllMocks()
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

function mockViewportGeometry(view: ReturnType<typeof mount>) {
  const viewportEl = view.find('.anomaly-viewport').element as HTMLElement
  const canvasEl = view.find('canvas').element as HTMLCanvasElement
  vi.spyOn(viewportEl, 'getBoundingClientRect').mockReturnValue({
    x: 0, y: 0, left: 0, top: 0, width: 100, height: 100, right: 100, bottom: 100, toJSON: () => ({}),
  })
  vi.spyOn(canvasEl, 'getBoundingClientRect').mockReturnValue({
    x: 0, y: 0, left: 0, top: 0, width: 100, height: 100, right: 100, bottom: 100, toJSON: () => ({}),
  })
  canvasEl.setPointerCapture = vi.fn()
  return canvasEl
}

it('paints a new RLE defect mask on an unannotated sample and auto-marks is_anomalous=true', async () => {
  const unannotated: api.AnnotationSample = {
    ...sample,
    id: 'sample-unannotated',
    draft: { objects: [], disposition: 'normal', reason: '', is_anomalous: null },
  }
  const view = mount(AnomalyTools, {
    props: {
      job: 'job-1',
      sample: unannotated,
      draft: unannotated.draft,
      categories,
      selected: null,
      readonly: false,
      required: false,
    },
    global: { plugins: [i18n] },
  })
  await flushPromises()
  try {
    const canvasEl = mockViewportGeometry(view)
    ;(view.vm as unknown as { fit: () => void }).fit()
    await view.vm.$nextTick()

    // 默认已进入画笔工具且无需先点击“异常”
    expect(view.find('[data-anomaly-tool="brush"]').attributes('aria-pressed')).toBe('true')
    canvasEl.dispatchEvent(new PointerEvent('pointerdown', { button: 0, pointerId: 1, clientX: 20, clientY: 20, bubbles: true }))
    canvasEl.dispatchEvent(new PointerEvent('pointermove', { button: 0, pointerId: 1, clientX: 40, clientY: 40, bubbles: true }))
    canvasEl.dispatchEvent(new PointerEvent('pointerup', { button: 0, pointerId: 1, clientX: 40, clientY: 40, bubbles: true }))
    await view.vm.$nextTick()

    const emitted = view.emitted('change')
    expect(emitted).toBeTruthy()
    const nextDraft = emitted![0]![0] as api.Draft
    expect(nextDraft.is_anomalous).toBe(true)
    expect(nextDraft.objects).toHaveLength(1)
    expect(nextDraft.objects[0]!.rle).not.toBeNull()
    expect(nextDraft.objects[0]!.polygons).toEqual([])
  } finally {
    view.unmount()
  }
})

it('erases across all unlocked objects when unselected (Option A) and removes emptied objects', async () => {
  const smallObj: api.AnnotationObject = {
    id: 'anom-small',
    category_id: 1,
    bbox: null,
    polygons: [[48, 48, 52, 48, 52, 52, 48, 52]],
    holes: [],
    rle: null,
    keypoints: [],
    rotation: 0,
  }
  const draftWithSmall: api.Draft = {
    objects: [smallObj],
    disposition: 'normal',
    reason: '',
    is_anomalous: true,
  }
  const view = mount(AnomalyTools, {
    props: {
      job: 'job-1',
      sample: { ...sample, draft: draftWithSmall },
      draft: draftWithSmall,
      categories,
      selected: null,
      readonly: false,
      required: false,
    },
    global: { plugins: [i18n] },
  })
  await flushPromises()
  try {
    const canvasEl = mockViewportGeometry(view)
    const vm = view.vm as unknown as { fit: () => void; setTool: (t: string) => void; adjustBrushDiameter: (d: number) => void }
    vm.fit()
    vm.setTool('erase')
    vm.adjustBrushDiameter(32)
    await view.vm.$nextTick()

    canvasEl.dispatchEvent(new PointerEvent('pointerdown', { button: 0, pointerId: 2, clientX: 50, clientY: 50, bubbles: true }))
    canvasEl.dispatchEvent(new PointerEvent('pointerup', { button: 0, pointerId: 2, clientX: 50, clientY: 50, bubbles: true }))
    await view.vm.$nextTick()

    const emitted = view.emitted('change')
    expect(emitted).toBeTruthy()
    const nextDraft = emitted![0]![0] as api.Draft
    expect(nextDraft.objects).toEqual([])
  } finally {
    view.unmount()
  }
})

it('rounds newly drawn polygon coordinates to 2 decimal places', async () => {
  const emptySample: api.AnnotationSample = {
    ...sample,
    id: 'sample-poly',
    draft: { objects: [], disposition: 'normal', reason: '', is_anomalous: true },
  }
  const view = mount(AnomalyTools, {
    props: {
      job: 'job-1',
      sample: emptySample,
      draft: emptySample.draft,
      categories,
      selected: null,
      readonly: false,
      required: false,
    },
    global: { plugins: [i18n] },
  })
  await flushPromises()
  try {
    const canvasEl = mockViewportGeometry(view)
    const vm = view.vm as unknown as { fit: () => void; setTool: (t: string) => void }
    vm.fit()
    vm.setTool('polygon')
    await view.vm.$nextTick()

    canvasEl.dispatchEvent(new PointerEvent('pointerdown', { button: 0, clientX: 10.12345, clientY: 15.6789, bubbles: true }))
    canvasEl.dispatchEvent(new PointerEvent('pointerdown', { button: 0, clientX: 50.98765, clientY: 15.1111, bubbles: true }))
    canvasEl.dispatchEvent(new PointerEvent('pointerdown', { button: 0, clientX: 30.55555, clientY: 60.4444, bubbles: true }))
    await view.find('canvas').trigger('dblclick')
    await view.vm.$nextTick()

    const emitted = view.emitted('change')
    expect(emitted).toBeTruthy()
    const nextDraft = emitted![0]![0] as api.Draft
    expect(nextDraft.objects[0]!.polygons[0]).toEqual([10.12, 15.68, 50.99, 15.11, 30.56, 60.44])
  } finally {
    view.unmount()
  }
})

it('fills a closed freehand lasso stroke into an RLE defect region', async () => {
  const emptySample: api.AnnotationSample = {
    ...sample,
    id: 'sample-lasso',
    draft: { objects: [], disposition: 'normal', reason: '', is_anomalous: null },
  }
  const view = mount(AnomalyTools, {
    props: {
      job: 'job-1',
      sample: emptySample,
      draft: emptySample.draft,
      categories,
      selected: null,
      readonly: false,
      required: false,
    },
    global: { plugins: [i18n] },
  })
  await flushPromises()
  try {
    const canvasEl = mockViewportGeometry(view)
    const vm = view.vm as unknown as { fit: () => void; setTool: (t: string) => void }
    vm.fit()
    vm.setTool('lasso')
    await view.vm.$nextTick()

    canvasEl.dispatchEvent(new PointerEvent('pointerdown', { button: 0, pointerId: 3, clientX: 20, clientY: 20, bubbles: true }))
    canvasEl.dispatchEvent(new PointerEvent('pointermove', { button: 0, pointerId: 3, clientX: 60, clientY: 20, bubbles: true }))
    canvasEl.dispatchEvent(new PointerEvent('pointermove', { button: 0, pointerId: 3, clientX: 60, clientY: 60, bubbles: true }))
    canvasEl.dispatchEvent(new PointerEvent('pointermove', { button: 0, pointerId: 3, clientX: 20, clientY: 60, bubbles: true }))
    canvasEl.dispatchEvent(new PointerEvent('pointerup', { button: 0, pointerId: 3, clientX: 20, clientY: 60, bubbles: true }))
    await view.vm.$nextTick()

    const emitted = view.emitted('change')
    expect(emitted).toBeTruthy()
    const nextDraft = emitted![0]![0] as api.Draft
    expect(nextDraft.is_anomalous).toBe(true)
    expect(nextDraft.objects).toHaveLength(1)
    expect(nextDraft.objects[0]!.rle).not.toBeNull()
  } finally {
    view.unmount()
  }
})

it('only hides OS cursor (.is-brush) when pointer hovers inside the image area', async () => {
  const view = mount(AnomalyTools, {
    props: {
      job: 'job-1',
      sample,
      draft: sample.draft,
      categories,
      selected: null,
      readonly: false,
      required: false,
    },
    global: { plugins: [i18n] },
  })
  await flushPromises()
  try {
    const viewportEl = view.find('.anomaly-viewport').element as HTMLElement
    const canvasEl = view.find('canvas').element as HTMLCanvasElement
    vi.spyOn(viewportEl, 'getBoundingClientRect').mockReturnValue({
      x: 0, y: 0, left: 0, top: 0, width: 300, height: 100, right: 300, bottom: 100, toJSON: () => ({}),
    })
    vi.spyOn(canvasEl, 'getBoundingClientRect').mockReturnValue({
      x: 0, y: 0, left: 0, top: 0, width: 300, height: 100, right: 300, bottom: 100, toJSON: () => ({}),
    })
    ;(view.vm as unknown as { fit: () => void }).fit()
    await view.vm.$nextTick()

    // Before hover: OS cursor stays visible
    expect(view.find('canvas').classes()).not.toContain('is-brush')

    // Hover in left gray margin (x=5 when 100x100 image is centered at x=100..200)
    canvasEl.dispatchEvent(new PointerEvent('pointermove', { clientX: 5, clientY: 50, bubbles: true }))
    await view.vm.$nextTick()
    expect(view.find('canvas').classes()).not.toContain('is-brush')

    // Hover inside image (x=150, y=50)
    canvasEl.dispatchEvent(new PointerEvent('pointermove', { clientX: 150, clientY: 50, bubbles: true }))
    await view.vm.$nextTick()
    expect(view.find('canvas').classes()).toContain('is-brush')

    // Leave canvas -> restore OS cursor
    canvasEl.dispatchEvent(new PointerEvent('pointerleave', { bubbles: true }))
    await view.vm.$nextTick()
    expect(view.find('canvas').classes()).not.toContain('is-brush')
  } finally {
    view.unmount()
  }
})

it('preserves Shift straight-line connection on drag and resets anchor after external undo', async () => {
  const emptySample: api.AnnotationSample = {
    ...sample,
    id: 'sample-shift',
    draft: { objects: [], disposition: 'normal', reason: '', is_anomalous: null },
  }
  const view = mount(AnomalyTools, {
    props: {
      job: 'job-1',
      sample: emptySample,
      draft: emptySample.draft,
      categories,
      selected: null,
      readonly: false,
      required: false,
    },
    global: { plugins: [i18n] },
  })
  await flushPromises()
  try {
    const canvasEl = mockViewportGeometry(view)
    const vm = view.vm as unknown as { fit: () => void; adjustBrushDiameter: (d: number) => void }
    vm.fit()
    vm.adjustBrushDiameter(-12) // 16 -> 4px
    await view.vm.$nextTick()

    // Stroke 1 at (10, 50)
    canvasEl.dispatchEvent(new PointerEvent('pointerdown', { button: 0, pointerId: 1, clientX: 10, clientY: 50, bubbles: true }))
    canvasEl.dispatchEvent(new PointerEvent('pointerup', { button: 0, pointerId: 1, clientX: 10, clientY: 50, bubbles: true }))
    await view.vm.$nextTick()
    const draft1 = view.emitted('change')![0]![0] as api.Draft
    const objId = draft1.objects[0]!.id
    await view.setProps({ draft: draft1, selected: objId })

    // Stroke 2: Shift+click at (70, 50) with slight drag to (80, 50) -> midpoint (45, 50) must be painted!
    canvasEl.dispatchEvent(new PointerEvent('pointerdown', { button: 0, pointerId: 2, clientX: 70, clientY: 50, shiftKey: true, bubbles: true }))
    canvasEl.dispatchEvent(new PointerEvent('pointermove', { button: 0, pointerId: 2, clientX: 80, clientY: 50, shiftKey: true, bubbles: true }))
    canvasEl.dispatchEvent(new PointerEvent('pointerup', { button: 0, pointerId: 2, clientX: 80, clientY: 50, shiftKey: true, bubbles: true }))
    await view.vm.$nextTick()
    const draft2 = view.emitted('change')![1]![0] as api.Draft
    const px2 = instancePixels(draft2.objects[0]!, 100, 100)
    expect(px2[50 * 100 + 45]).toBe(1)

    // External Undo back to draft1 -> lastBrushPoint must be cleared!
    await view.setProps({ draft: { ...draft1, objects: [...draft1.objects] }, selected: objId })

    // Shift+click at (80, 20) should NOT connect from old (80, 50)
    canvasEl.dispatchEvent(new PointerEvent('pointerdown', { button: 0, pointerId: 3, clientX: 80, clientY: 20, shiftKey: true, bubbles: true }))
    canvasEl.dispatchEvent(new PointerEvent('pointerup', { button: 0, pointerId: 3, clientX: 80, clientY: 20, shiftKey: true, bubbles: true }))
    await view.vm.$nextTick()
    const draft3 = view.emitted('change')![2]![0] as api.Draft
    const px3 = instancePixels(draft3.objects[0]!, 100, 100)
    expect(px3[35 * 100 + 80]).toBe(0)
  } finally {
    view.unmount()
  }
})

it('auto-switches away from disabled eraser and restores preferred draw tool across normal samples', async () => {
  const view = mount(AnomalyTools, {
    props: {
      job: 'job-1',
      sample,
      draft: sample.draft,
      categories,
      selected: null,
      readonly: false,
      required: false,
    },
    global: { plugins: [i18n] },
  })
  await flushPromises()
  try {
    const vm = view.vm as unknown as { setTool: (t: string) => void }
    // Remember lasso as preferred drawing tool
    vm.setTool('lasso')
    await view.vm.$nextTick()
    expect(view.find('[data-anomaly-tool="lasso"]').attributes('aria-pressed')).toBe('true')

    // Switch to erase, then empty all objects -> eraser becomes disabled and auto-switches back to lasso
    vm.setTool('erase')
    await view.vm.$nextTick()
    expect(view.find('[data-anomaly-tool="erase"]').attributes('aria-pressed')).toBe('true')
    await view.setProps({ draft: { ...sample.draft, objects: [] } })
    await view.vm.$nextTick()
    expect(view.find('[data-anomaly-tool="lasso"]').attributes('aria-pressed')).toBe('true')

    // Navigate to a normal sample -> forces select; next unannotated sample -> restores lasso
    const normalSample: api.AnnotationSample = {
      ...sample,
      id: 'sample-normal',
      draft: { objects: [], disposition: 'normal', reason: '', is_anomalous: false },
    }
    await view.setProps({ sample: normalSample, draft: normalSample.draft })
    await flushPromises()
    expect(view.find('[data-anomaly-tool="select"]').attributes('aria-pressed')).toBe('true')

    const nextUnannotated: api.AnnotationSample = {
      ...sample,
      id: 'sample-next-unannotated',
      draft: { objects: [], disposition: 'normal', reason: '', is_anomalous: null },
    }
    await view.setProps({ sample: nextUnannotated, draft: nextUnannotated.draft })
    await flushPromises()
    expect(view.find('[data-anomaly-tool="lasso"]').attributes('aria-pressed')).toBe('true')
  } finally {
    view.unmount()
  }
})
