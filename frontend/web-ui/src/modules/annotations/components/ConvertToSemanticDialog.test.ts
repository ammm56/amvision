import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { i18n } from '@/platform/i18n'
import * as api from '../services/annotation.service'
import ConvertToSemanticDialog from './ConvertToSemanticDialog.vue'

vi.mock('../services/annotation.service', async importOriginal => {
  const actual = await importOriginal<typeof import('../services/annotation.service')>()
  return {
    ...actual,
    listVersions: vi.fn(),
    convertToSemantic: vi.fn(),
  }
})

let wrapper: ReturnType<typeof mount> | undefined

const segJob = {
  id: 'j-seg',
  project_id: 'p1',
  name: 'seg-job',
  task_type: 'segmentation',
  state: 'available',
  revision: 4,
  rules_revision: 1,
  rules: {
    categories: [
      { id: 0, name: 'bg_obj', color: '#3b82f6', enabled: true, description: '' },
      { id: 2, name: 'defect', color: '#ef4444', enabled: true, description: '' },
    ],
    keypoint_names: [],
    skeleton: [],
    instructions: '',
  },
  source: { kind: 'image_batch' },
  counts: { annotated: 1 },
  updated_at: '',
} as unknown as api.AnnotationJob

beforeEach(() => {
  vi.resetAllMocks()
  setActivePinia(createPinia())
  vi.mocked(api.listVersions).mockResolvedValue({
    items: [
      {
        id: 'ver-1',
        number: 1,
        description: 'baseline',
        created_by: 'u1',
        created_at: '',
        digest: 'abc',
        summary: { sample_count: 1, object_count: 2, counts: { approved: 1 } },
      },
    ],
    total: 1,
    offset: 0,
    limit: 50,
  })
  vi.mocked(api.convertToSemantic).mockResolvedValue({ job_id: 'ann-sem-new', task_id: 'task-sem-new' })
})

afterEach(() => {
  wrapper?.unmount()
  wrapper = undefined
})

it('reorders category priority and submits convertToSemantic request', async () => {
  wrapper = mount(ConvertToSemanticDialog, {
    props: { job: segJob },
    global: { plugins: [i18n] },
  })
  await flushPromises()

  // 将第二个类别 defect(id=2) 上移为第一优先
  const upBtns = wrapper.findAll('button[aria-label="上移优先级"]')
  await upBtns[1]!.trigger('click')
  await wrapper.find('input').setValue('derived-semantic')

  const confirmBtn = wrapper.findAll('button').find(b => b.text() === '开始转换生成新作业')!
  await confirmBtn.trigger('click')
  await flushPromises()

  expect(api.convertToSemantic).toHaveBeenCalledWith(
    'j-seg',
    expect.objectContaining({
      name: 'derived-semantic',
      scope: 'all',
      category_priority: [2, 0],
      expected_revision: 4,
    }),
  )
  expect(wrapper.emitted('created')?.[0]?.[0]).toEqual({ job_id: 'ann-sem-new', task_id: 'task-sem-new' })
})
