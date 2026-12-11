import { mount } from '@vue/test-utils'
import { expect, it } from 'vitest'
import { defineComponent } from 'vue'
import { i18n } from '@/platform/i18n'
import InstanceSegmentationTools from './InstanceSegmentationTools.vue'
import type { AnnotationSample, Draft } from '../services/annotation.service'
import { instancePixels } from '../services/instance-mask'

const draft: Draft = { objects: [], disposition: 'normal', reason: '', is_anomalous: null }
const sample: AnnotationSample = { id: 'sample', ordinal: 0, file_name: 'test.png', width: 80, height: 60, image_digest: 'image', revision: 0, status: 'unannotated', annotation_source: 'none', draft }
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
  const button = (label: RegExp) => view.findAll('button').find(item => label.test(item.attributes('aria-label') || item.text()))!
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

it('supports crosshair toggle, duplicate emit, and blocks locked edits', async () => {
  const obj = {
    id: 'inst-1',
    category_id: 7,
    bbox: null,
    polygons: [[10, 10, 40, 10, 40, 40, 10, 40]],
    holes: [],
    rle: null,
    keypoints: [],
    rotation: 0,
  }
  const view = mount(InstanceSegmentationTools, {
    props: {
      job: 'job',
      sample,
      draft: { ...draft, objects: [obj] },
      categories,
      readonly: false,
      selected: 'inst-1',
      showCrosshair: true,
      lockedIds: ['inst-1'],
      hiddenIds: [],
    },
    global: { plugins: [i18n], stubs: { AnnotationCanvas: canvasStub } },
  })
  try {
    const crosshairBtn = view.find('button[aria-label="切换十字准星 (X)"]')
    expect(crosshairBtn.attributes('aria-pressed')).toBe('true')
    await crosshairBtn.trigger('click')
    expect(view.emitted('toggleCrosshair')).toHaveLength(1)

    const dupBtn = view.find('button[aria-label="复制所选 (Ctrl+D)"]')
    expect(dupBtn.attributes('disabled')).toBeDefined()

    // 锁定对象尝试使用编辑工具时应被阻断且不触发 change
    const removeBtn = view.findAll('button').find(b => b.attributes('aria-label') === '移除轮廓')!
    await removeBtn.trigger('click')
    view.get('.instance-overlay').element.dispatchEvent(new PointerEvent('pointerdown', { button: 0, clientX: 20, clientY: 10, bubbles: true }))
    await view.vm.$nextTick()
    expect(view.emitted('change')).toBeUndefined()
    expect(view.text()).toContain('对象已锁定')

    // 解锁后允许复制触发 duplicateSelected
    await view.setProps({ lockedIds: [] })
    expect(dupBtn.attributes('disabled')).toBeUndefined()
    await dupBtn.trigger('click')
    expect(view.emitted('duplicateSelected')).toHaveLength(1)
  } finally { view.unmount() }
})

it('keeps contour vertex edits, splits a disconnected region, and protects the locked merge target', async () => {
  const object = {
    id: 'instance', category_id: 7, bbox: null, rle: null, keypoints: [], rotation: 0,
    polygons: [[5, 5, 35, 5, 35, 35, 5, 35], [52, 12, 74, 12, 74, 34, 52, 34]],
    holes: [[12, 12, 22, 12, 22, 22, 12, 22]],
  }
  const view = mount(InstanceSegmentationTools, {
    props: { job: 'job', sample, draft: { ...draft, objects: [object] }, categories, readonly: false, selected: object.id },
    global: { plugins: [i18n], stubs: { AnnotationCanvas: canvasStub } },
  })
  const latestDraft = () => view.emitted('change')!.at(-1)![0] as Draft
  const point = (clientX: number, clientY: number) => view.get('.instance-overlay').element.dispatchEvent(new PointerEvent('pointerdown', { button: 0, clientX, clientY, bubbles: true }))
  try {
    expect(view.findAll('.instance-rail button')).toHaveLength(15)
    await view.get('button[aria-label="插入顶点"]').trigger('click')
    point(17, 12)
    const inserted = latestDraft()
    expect(inserted.objects[0]!.holes![0]).toEqual([12, 12, 17, 12, 22, 12, 22, 22, 12, 22])
    const vertex = { hole: true, ring: 0, index: 2 }
    expect(view.emitted('update:vertex')?.at(-1)).toEqual([vertex])
    await view.setProps({ draft: inserted })
    view.vm.changeVertex(vertex, 1, 13)
    const edited = latestDraft()
    expect(edited.objects[0]!.holes![0]?.slice(2, 4)).toEqual([17, 13])
    await view.setProps({ draft: edited })

    await view.get('button[aria-label="拆分独立区域"]').trigger('click')
    point(62, 20)
    const split = latestDraft()
    expect(split.objects).toHaveLength(2)
    const region = split.objects[1]!
    await view.setProps({ draft: split, selected: region.id, lockedIds: [object.id] })
    await view.get('button[aria-label="合并同类实例"]').trigger('click')
    point(8, 8)
    await view.vm.$nextTick()
    expect(latestDraft()).toBe(split)
    expect(view.text()).toContain('对象已锁定')

    await view.setProps({ lockedIds: [] })
    point(8, 8)
    const merged = latestDraft()
    expect(merged.objects).toHaveLength(1)
    expect(instancePixels(merged.objects[0]!, sample.width, sample.height)).toEqual(instancePixels(edited.objects[0]!, sample.width, sample.height))
  } finally { view.unmount() }
})
