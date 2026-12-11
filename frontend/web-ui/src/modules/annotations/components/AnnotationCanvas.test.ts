import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import AnnotationCanvas from './AnnotationCanvas.vue'
import { getImage, type AnnotationSample, type Draft } from '../services/annotation.service'

vi.mock('../services/annotation.service', () => ({ getImage: vi.fn() }))

const draft: Draft = {
  objects: [{ id: 'box', category_id: 0, bbox: [60, 50, 60, 40], rotation: 0, polygons: [], rle: null, keypoints: [] }],
  disposition: 'normal', reason: '', is_anomalous: null,
}
const sample: AnnotationSample = { id: 'sample', ordinal: 0, file_name: 'frame.png', width: 180, height: 140, image_digest: 'image', revision: 0, status: 'annotated', annotation_source: 'manual', draft }

beforeEach(() => {
  vi.mocked(getImage).mockResolvedValue(new Blob())
  vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:annotation-test')
  vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
  vi.stubGlobal('Image', function () {
    return Object.assign(document.createElement('img'), { decode: async () => {} })
  })
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, sample.width, sample.height))
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null)
})

afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

it('starts rotation with Shift already held and snaps the selected box without toggling multi-select', async () => {
  const wrapper = mount(AnnotationCanvas, {
    props: { job: 'job', sample, draft, categories: [], category: 0, tool: 'select', readonly: false, selected: 'box', selectedIds: ['box'], oriented: true },
  })
  try {
    await flushPromises()
    const canvas = wrapper.get('canvas').element
    Object.defineProperty(canvas, 'setPointerCapture', { value: () => {} })
    const dispatch = (type: string, clientX: number, clientY: number) => {
      canvas.dispatchEvent(new PointerEvent(type, { clientX, clientY, shiftKey: true, button: 0, pointerId: 1, bubbles: true }))
    }
    dispatch('pointerdown', 90, 26)
    dispatch('pointermove', 113, 31)
    dispatch('pointerup', 113, 31)
    expect(wrapper.emitted('toggleSelect')).toBeUndefined()
    expect(wrapper.emitted('change')).toEqual([[{ ...draft, objects: [{ ...draft.objects[0], rotation: 30 }] }]])

    await wrapper.setProps({ hiddenIds: ['box'] })
    dispatch('pointerdown', 90, 26)
    dispatch('pointerup', 113, 31)
    expect(wrapper.emitted('change')).toHaveLength(1)
  } finally { wrapper.unmount() }
})
