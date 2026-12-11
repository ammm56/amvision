import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { expect, it, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'
import { useProjectStore } from '@/app/stores/project.store'
import { useSessionStore } from '@/app/stores/session.store'
import { i18n } from '@/platform/i18n'
import * as datasets from '@/modules/datasets/services/dataset-workspace.service'
import * as annotations from '../services/annotation.service'
import SegmentedButtonGroup from '@/shared/ui/components/SegmentedButtonGroup.vue'
import Select from '@/shared/ui/components/Select.vue'
import AnnotationCreatePage from './AnnotationCreatePage.vue'

vi.mock('@/modules/datasets/services/dataset-workspace.service', () => ({
  listDatasetVersionPage: vi.fn(),
  getDatasetWorkspace: vi.fn(),
  listDatasetSamples: vi.fn(),
}))
vi.mock('../services/annotation.service', () => ({
  createJob: vi.fn(),
  uploadImages: vi.fn(),
  uploadVideoBatch: vi.fn(),
  getVideoBatchOperation: vi.fn(),
  cancelVideoBatchOperation: vi.fn(),
  listImageBatches: vi.fn(),
  listBatchMembers: vi.fn(),
  getAnnotationCapabilities: vi.fn(),
}))

it.each(['r2', 'r3'])('retains sample selection and checks source revision %s before creation', async revision => {
  vi.resetAllMocks()
  setActivePinia(createPinia())
  vi.mocked(annotations.getAnnotationCapabilities).mockResolvedValue({
    task_types: ['detection', 'classification'],
    auto_annotation: false,
    workflow_annotation: false,
  })
  useProjectStore().selectedProjectId = 'project-1'
  useSessionStore().currentUser = {
    scopes: ['datasets:read', 'annotations:write'],
    project_ids: ['project-1'],
  } as never
  const version = {
    dataset_version_id: 'v1',
    dataset_id: 'parts',
    version_number: 2,
    task_type: 'detection',
    sample_count: 25,
    metadata: { content_revision: 'r2' },
    split_counts: { train: 25 },
  }
  vi.mocked(datasets.listDatasetVersionPage).mockResolvedValue({ items: [version], total: 1 } as never)
  vi.mocked(datasets.getDatasetWorkspace).mockResolvedValue({
    ...version,
    categories: [{ category_id: 1, name: 'part' }],
  } as never)
  vi.mocked(datasets.listDatasetSamples).mockImplementation(async (_, __, query) => ({
    items: [{ sample_id: 's' + query.offset, file_name: 'part.jpg', split: 'train' }],
    total: 25,
    offset: query.offset,
    limit: 24,
  }) as never)
  vi.mocked(annotations.createJob).mockResolvedValue({ job_id: 'created', task_id: 'prepare' } as never)
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/annotations/new', component: AnnotationCreatePage },
      { path: '/annotations/:id', component: { template: '<div />' } },
    ],
  })
  await router.push('/annotations/new')
  const page = mount(AnnotationCreatePage, { global: { plugins: [router, i18n] } })
  try {
    await flushPromises()
    // 切换左侧数据来源为 dataset
    const sourceSegment = page.findAllComponents(SegmentedButtonGroup)[0]!
    sourceSegment.vm.$emit('update:modelValue', 'dataset')
    await flushPromises()

    page.getComponent(Select).vm.$emit('update:modelValue', 'v1')
    await flushPromises()
    await page.get('.ann-create-actions button:last-child').trigger('click')
    await flushPromises()
    const range = page.findAll('.ann-dataset-options input[type=radio]')
    expect((range[0]!.element as HTMLInputElement).checked).toBe(true)
    await range[1]!.setValue(true)
    await flushPromises()
    await page.get('.sample-list input').setValue(true)
    await page.findAll('.sample-picker button').at(-1)!.trigger('click')
    await flushPromises()
    await page.get('.sample-list input').setValue(true)

    await page.get('.ann-create-actions button:last-child').trigger('click')
    await flushPromises()
    await page.get('input[maxlength="255"]').setValue('classify parts')
    const copyCheckbox = page.get('.ann-create-col .ann-inline-check input:disabled, .ann-create-col .ann-inline-check input[type=checkbox]')
    await copyCheckbox.setValue(true)
    const typeSelect = page.findAllComponents(Select).find(c => c.attributes('aria-label') === '标注类型' || c.props('ariaLabel') === '标注类型')!
    typeSelect.vm.$emit('update:modelValue', 'classification')
    await flushPromises()
    expect((copyCheckbox.element as HTMLInputElement).disabled).toBe(true)
    expect((copyCheckbox.element as HTMLInputElement).checked).toBe(false)

    await page.get('.ann-create-actions button:last-child').trigger('click')
    await flushPromises()
    if (revision === 'r3') {
      const updated = { ...version, metadata: { content_revision: revision } }
      vi.mocked(datasets.listDatasetVersionPage).mockResolvedValue({ items: [updated], total: 1 } as never)
      vi.mocked(datasets.getDatasetWorkspace).mockResolvedValue({ ...updated, categories: [{ category_id: 1, name: 'part' }] } as never)
    }
    await page.get('.ann-create-actions button:last-child').trigger('click')
    await flushPromises()
    if (revision === 'r3') {
      expect(annotations.createJob).not.toHaveBeenCalled()
      expect(page.text()).toContain('来源版本已变化，请重新选择范围。')
      expect(page.findAll<HTMLInputElement>('.ann-dataset-options input').map(input => input.element.checked)).toEqual([false, false])
      expect((page.get('.ann-create-actions button:last-child').element as HTMLButtonElement).disabled).toBe(true)
      await page.findAll('button').find(button => button.text() === '重新选择版本')!.trigger('click')
      await flushPromises()
      page.getComponent(Select).vm.$emit('update:modelValue', 'v1')
      await flushPromises()
      await page.get('.ann-create-actions button:last-child').trigger('click')
      await page.get('.ann-dataset-options input[value=all]').setValue(true)
      await page.get('.ann-create-actions button:last-child').trigger('click')
      await page.get('.ann-create-actions button:last-child').trigger('click')
      await page.get('.ann-create-actions button:last-child').trigger('click')
      await flushPromises()
    }
    expect(annotations.createJob).toHaveBeenCalledWith(
      expect.objectContaining({
        task_type: revision === 'r2' ? 'classification' : 'detection',
        copy_annotations: false,
        sample_ids: revision === 'r2' ? ['s0', 's24'] : [],
        expected_content_revision: revision,
        dataset_version_id: 'v1',
      }),
    )
    expect(router.currentRoute.value.fullPath).toBe('/annotations/created?task=prepare')
  } finally {
    page.unmount()
  }
})

it('extracts video frames into a managed batch with defaults (max 300, dedup on) and creates a job', async () => {
  vi.resetAllMocks()
  setActivePinia(createPinia())
  vi.mocked(annotations.getAnnotationCapabilities).mockResolvedValue({
    task_types: ['detection', 'obb', 'semantic-segmentation'],
    auto_annotation: false,
    workflow_annotation: false,
  })
  useProjectStore().selectedProjectId = 'project-1'
  useSessionStore().currentUser = { scopes: ['annotations:write'], project_ids: ['project-1'] } as never
  vi.mocked(annotations.uploadVideoBatch).mockResolvedValue({ task_id: 'task-vid-1', state: 'queued' })
  vi.mocked(annotations.getVideoBatchOperation).mockResolvedValue({
    task_id: 'task-vid-1',
    state: 'succeeded',
    progress: { percent: 100 },
    error: null,
    result: {
      image_batch_id: 'batch-from-video',
      file_name: 'line_frames.zip',
      extracted_frames: 6,
      skipped_duplicates: 2,
      scanned_frames: 8,
      fps: 25,
      size: 1024,
      sha256: 'abc',
    },
  })
  vi.mocked(annotations.createJob).mockResolvedValue({ job_id: 'vid-job', task_id: 'task-prep-vid' } as never)

  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/annotations/new', component: AnnotationCreatePage },
      { path: '/annotations/:id', component: { template: '<div />' } },
    ],
  })
  await router.push('/annotations/new')
  const page = mount(AnnotationCreatePage, { global: { plugins: [router, i18n] } })
  try {
    await flushPromises()
    const sourceSegment = page.findAllComponents(SegmentedButtonGroup)[0]!
    sourceSegment.vm.$emit('update:modelValue', 'video')
    await flushPromises()

    const fileInput = page.find('input[type="file"]').element as HTMLInputElement
    const videoFile = new File(['mp4-bytes'], 'line.mp4', { type: 'video/mp4' })
    Object.defineProperty(fileInput, 'files', { value: [videoFile], configurable: true })
    await page.find('input[type="file"]').trigger('change')
    await flushPromises()

    await page.get('.ann-create-actions button:last-child').trigger('click')
    await flushPromises()

    const maxInput = page.find('input[max="2000"]').element as HTMLInputElement
    expect(maxInput.value).toBe('300')
    const dedupCheck = page.find('.ann-video-dedup-row input[type="checkbox"]').element as HTMLInputElement
    expect(dedupCheck.checked).toBe(true)

    await page.findAll('button').find(b => b.text().includes('开始抽帧'))!.trigger('click')
    await flushPromises()
    expect(annotations.uploadVideoBatch).toHaveBeenCalledWith(
      'project-1',
      videoFile,
      expect.objectContaining({ mode: 'interval_frames', max_frames: 300, dedup_enabled: true }),
    )
    expect(page.text()).toContain('已抽取 6 帧')
    expect(page.text()).toContain('已跳过重复帧 2 张')

    await page.get('.ann-create-actions button:last-child').trigger('click')
    await flushPromises()

    const classNameInput = page.find('.ann-table .ann-cell-input')
    await classNameInput.setValue('scratch')
    await page.get('.ann-create-actions button:last-child').trigger('click')
    await flushPromises()
    await page.get('.ann-create-actions button:last-child').trigger('click')
    await flushPromises()
    expect(annotations.createJob).toHaveBeenCalledWith(
      expect.objectContaining({
        source_kind: 'image_batch',
        image_batch_id: 'batch-from-video',
      }),
    )
    expect(router.currentRoute.value.fullPath).toBe('/annotations/vid-job?task=task-prep-vid')
  } finally {
    page.unmount()
  }
})
