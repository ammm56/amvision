import { mount } from '@vue/test-utils'
import { expect, it } from 'vitest'
import { defineComponent } from 'vue'
import { i18n } from '@/platform/i18n'
import InstanceSegmentationTools from './InstanceSegmentationTools.vue'
import type { AnnotationSample, Draft } from '../services/annotation.service'
import { instancePixels } from '../services/instance-mask'

const draft: Draft = { objects: [], disposition: 'normal', reason: '', is_anomalous: null }
const sample: AnnotationSample = { id: 'sample', ordinal: 0, file_name: 'test.png', width: 80, height: 60, image_digest: 'image', revision: 0, status: 'draft', draft, review: {} }
const categories = [{ id: 7, name: 'part', color: '#6699ee', description: '', enabled: true }]
const canvasStub = defineComponent({
  template: '<div></div>',
  methods: {
    pointerToSource(event: PointerEvent) { return [event.clientX, event.clientY] },
    sourceToViewport(x: number, y: number) { return { x, y } },
  },
})

it('creates and updates one instance with two regions and a hole, then renders its read-only mode', async () => {
  const view = mount(InstanceSegmentationTools, {
    props: { job: 'job', sample, draft, categories, readonly: false, selected: null },
    global: { plugins: [i18n], stubs: { AnnotationCanvas: canvasStub } },
  })
  const button = (label: RegExp) => view.findAll('button').find(item => label.test(item.text()))!
  const draw = async (points: [number, number][]) => {
    const overlay = view.get('.instance-overlay').element
    for (const [clientX, clientY] of points) {
      overlay.dispatchEvent(new PointerEvent('pointerdown', { button: 0, clientX, clientY, bubbles: true }))
    }
    await view.vm.$nextTick()
    await button(/闭合轮廓|Close contour/).trigger('click')
    const changed = view.emitted('change')?.at(-1)?.[0] as Draft
    await view.setProps({ draft: changed, selected: changed.objects[0]!.id })
    return changed
  }
  try {
    await button(/新建实例|New instance/).trigger('click')
    await draw([[5, 5], [40, 5], [40, 40], [5, 40]])
    await button(/添加区域|Add region/).trigger('click')
    await draw([[48, 8], [72, 8], [72, 30], [48, 30]])
    await button(/添加孔洞|Add hole/).trigger('click')
    const changed = await draw([[10, 10], [20, 10], [20, 20], [10, 20]])
    expect(changed.objects).toHaveLength(1)
    const pixels = instancePixels(changed.objects[0]!, sample.width, sample.height)
    expect(pixels[15 * sample.width + 15]).toBe(0)
    expect(pixels[12 * sample.width + 50]).toBe(1)
    await button(/移除轮廓|Remove contour/).trigger('click')
    view.get('.instance-overlay').element.dispatchEvent(new PointerEvent('pointerdown', { button: 0, clientX: 15, clientY: 10, bubbles: true }))
    const withoutHole = view.emitted('change')?.at(-1)?.[0] as Draft
    expect(withoutHole.objects[0]!.holes).toEqual([])
    await view.setProps({ readonly: true })
    expect(button(/添加孔洞|Add hole/)).toBeUndefined()
    expect(view.find('.instance-overlay').exists()).toBe(true)
  } finally { view.unmount() }
})
