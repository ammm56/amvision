import { mount } from '@vue/test-utils'
import { expect, it, vi } from 'vitest'
import { i18n } from '@/platform/i18n'
import type { AnnotationJob, AnnotationObject, AnnotationSample, Draft } from '../services/annotation.service'
import { encodeInstance } from '../services/instance-mask'
import EditorRightPanel from './EditorRightPanel.vue'

vi.mock('vue-router', () => ({
  useRouter: () => ({ push: vi.fn() }),
}))

const job: AnnotationJob = {
  id: 'ann-1',
  project_id: 'project-1',
  name: '金属表面划痕异常标注',
  task_type: 'anomaly',
  state: 'ready',
  revision: 1,
  rules_revision: 1,
  rules: {
    categories: [{ id: 1, name: '划痕', color: '#ff8230', description: '', enabled: true }],
    keypoint_names: [],
    skeleton: [],
    instructions: '',
    anomaly_region_required: false,
  },
  counts: { total: 1, unannotated: 0, annotated: 1, skipped: 0 },
  source: { kind: 'upload' },
  updated_at: '2026-12-19T00:00:00Z',
}

const sample: AnnotationSample = {
  id: 's-1',
  ordinal: 0,
  file_name: 'ng_00.png',
  width: 100,
  height: 100,
  image_digest: 'sha',
  revision: 1,
  status: 'annotated',
  annotation_source: 'manual',
  draft: { objects: [], disposition: 'normal', reason: '', is_anomalous: true },
}

it('formats polygon vertices to 2 decimal places without raw IEEE-754 floats', () => {
  const polyObj: AnnotationObject = {
    id: 'poly-1',
    category_id: 1,
    bbox: null,
    polygons: [[87.73434448242188, 138.99996948242188, 167.73434448242188, 58.999969482421875, 182.73434448242188, 73.99996948242188]],
    holes: [],
    rle: null,
    keypoints: [],
    rotation: 0,
  }
  const draft: Draft = { objects: [polyObj], disposition: 'normal', reason: '', is_anomalous: true }
  const view = mount(EditorRightPanel, {
    props: {
      job,
      sample,
      draft,
      selectedId: 'poly-1',
      hiddenIds: [],
      readOnly: false,
      editorMode: 'manual',
      semanticBusy: false,
      saving: false,
      dirty: false,
      conflict: false,
      pointIndex: 0,
    },
    global: { plugins: [i18n] },
  })
  try {
    const text = view.find('.ann-point-table').text()
    expect(text).toContain('87.73')
    expect(text).toContain('139.00')
    expect(text).toContain('167.73')
    expect(text).toContain('59.00')
    expect(text).not.toContain('87.73434448242188')
    expect(view.find('select').exists()).toBe(false)
  } finally {
    view.unmount()
  }
})

it('renders RLE pixel mask summary card with split/merge controls for painted anomaly regions', async () => {
  const pixels = new Uint8Array(100 * 100)
  for (let y = 10; y < 14; y++) {
    for (let x = 10; x < 14; x++) pixels[y * 100 + x] = 1
  }
  for (let y = 50; y < 54; y++) {
    for (let x = 50; x < 54; x++) pixels[y * 100 + x] = 1
  }
  const rleObj: AnnotationObject = {
    id: 'rle-1',
    category_id: 1,
    bbox: null,
    polygons: [],
    holes: [],
    rle: encodeInstance(pixels, 100, 100),
    keypoints: [],
    rotation: 0,
  }
  const draft: Draft = { objects: [rleObj], disposition: 'normal', reason: '', is_anomalous: true }
  const view = mount(EditorRightPanel, {
    props: {
      job,
      sample,
      draft,
      selectedId: 'rle-1',
      hiddenIds: [],
      readOnly: false,
      editorMode: 'manual',
      semanticBusy: false,
      saving: false,
      dirty: false,
      conflict: false,
      pointIndex: 0,
    },
    global: { plugins: [i18n] },
  })
  try {
    const summary = view.find('[data-rle-mask-summary]')
    expect(summary.exists()).toBe(true)
    expect(summary.text()).toContain('32 px')
    expect(summary.text()).toContain('0.32%')
    expect(summary.text()).toContain('2')
    const splitBtn = summary.findAll('button').find(btn => btn.text().includes('按连通域拆分'))
    expect(splitBtn?.attributes('disabled')).toBeUndefined()
    await splitBtn!.trigger('click')
    expect(view.emitted('splitMaskComponents')).toHaveLength(1)
  } finally {
    view.unmount()
  }
})

it('does not overwrite polygon vertex coordinate with 0.00 when input is cleared (NaN)', async () => {
  const polyObj: AnnotationObject = {
    id: 'poly-nan',
    category_id: 1,
    bbox: null,
    polygons: [[87.734, 42.126, 95, 42, 95, 60]],
    holes: [],
    rle: null,
    keypoints: [],
    rotation: 0,
  }
  const draft: Draft = { objects: [polyObj], disposition: 'normal', reason: '', is_anomalous: true }
  const view = mount(EditorRightPanel, {
    props: {
      job,
      sample,
      draft,
      selectedId: 'poly-nan',
      hiddenIds: [],
      readOnly: false,
      editorMode: 'manual',
      semanticBusy: false,
      saving: false,
      dirty: false,
      conflict: false,
      pointIndex: 0,
      vertex: { hole: false, ring: 0, index: 0 },
    },
    global: { plugins: [i18n] },
  })
  try {
    const xInput = view.find('input[aria-label="P01 X"]')
    expect(xInput.exists()).toBe(true)
    ;(xInput.element as HTMLInputElement).value = ''
    await xInput.trigger('change')
    expect(view.emitted('changeVertex')).toBeUndefined()
    expect((xInput.element as HTMLInputElement).value).toBe('87.73')
  } finally {
    view.unmount()
  }
})
