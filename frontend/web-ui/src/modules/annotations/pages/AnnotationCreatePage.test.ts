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
import ConfirmDialog from '@/shared/ui/components/ConfirmDialog.vue'
import AnnotationFrameResults from '../components/AnnotationFrameResults.vue'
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
  batchImage: vi.fn(),
  editedFrameBatch: vi.fn(),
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
    display_name: 'Parts dataset',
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
  const page = mount(AnnotationCreatePage, { global: { plugins: [router, i18n], stubs: { DatasetSampleImage: true } } })
  try {
    await flushPromises()
    // 从数据来源选择数据集后，通过行内单选控件选择版本。
    const sourceSegment = page.findAllComponents(SegmentedButtonGroup)[0]!
    sourceSegment.vm.$emit('update:modelValue', 'dataset')
    await flushPromises()

    expect(page.get('.ann-wizard-steps [aria-current="step"]').text()).toContain('选择版本')
    expect(page.get('.ann-version-table').text()).toContain('Parts dataset')
    await page.get('.ann-version-table input[value="v1"]').setValue(true)
    await flushPromises()
    await page.get('.ann-create-actions .ui-button--primary').trigger('click')
    await flushPromises()
    expect(page.get('.ann-wizard-steps [aria-current="step"]').text()).toContain('样本范围')
    expect(page.findAll('.ann-wizard-steps .is-done')).toHaveLength(1)
    const range = page.findAll('.ann-dataset-options input[type=radio]')
    expect((range[0]!.element as HTMLInputElement).checked).toBe(true)
    await range[1]!.setValue(true)
    await flushPromises()
    await page.get('.sample-list input').setValue(true)
    await page.get('.sample-picker .pagination-controls__buttons button:last-child').trigger('click')
    await flushPromises()
    await page.get('.sample-list input').setValue(true)

    await page.get('.ann-create-actions .ui-button--primary').trigger('click')
    await flushPromises()
    await page.get('input[maxlength="255"]').setValue('classify parts')
    const copyCheckbox = page.get('.ann-create-col .ann-inline-check input:disabled, .ann-create-col .ann-inline-check input[type=checkbox]')
    await copyCheckbox.setValue(true)
    const typeSelect = page.findAllComponents(Select).find(c => c.attributes('aria-label') === '标注类型' || c.props('ariaLabel') === '标注类型')!
    typeSelect.vm.$emit('update:modelValue', 'classification')
    await flushPromises()
    expect((copyCheckbox.element as HTMLInputElement).disabled).toBe(true)
    expect((copyCheckbox.element as HTMLInputElement).checked).toBe(false)

    await page.get('.ann-create-actions .ui-button--primary').trigger('click')
    await flushPromises()
    expect(page.get('.ann-review-list').text()).toContain('Parts dataset v2')
    expect(page.get('.ann-review-list').text()).toContain('指定样本 · 2 / 25 张')
    if (revision === 'r3') {
      const updated = { ...version, metadata: { content_revision: revision } }
      vi.mocked(datasets.listDatasetVersionPage).mockResolvedValue({ items: [updated], total: 1 } as never)
      vi.mocked(datasets.getDatasetWorkspace).mockResolvedValue({ ...updated, categories: [{ category_id: 1, name: 'part' }] } as never)
    }
    await page.get('.ann-create-actions .ui-button--primary').trigger('click')
    await flushPromises()
    if (revision === 'r3') {
      expect(annotations.createJob).not.toHaveBeenCalled()
      expect(page.text()).toContain('来源版本已变化，请重新选择范围。')
      expect(page.findAll<HTMLInputElement>('.ann-dataset-options input').map(input => input.element.checked)).toEqual([false, false])
      expect((page.get('.ann-create-actions .ui-button--primary').element as HTMLButtonElement).disabled).toBe(true)
      await page.findAll('button').find(button => button.text() === '重新选择版本')!.trigger('click')
      await flushPromises()
      await page.get('.ann-version-table input[value="v1"]').setValue(true)
      await flushPromises()
      await page.get('.ann-create-actions .ui-button--primary').trigger('click')
      await page.get('.ann-dataset-options input[value=all]').setValue(true)
      await page.get('.ann-create-actions .ui-button--primary').trigger('click')
      await page.get('.ann-create-actions .ui-button--primary').trigger('click')
      await page.get('.ann-create-actions .ui-button--primary').trigger('click')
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

it('confirms and restores frame removals before deriving a 50-image batch and creating a job', async () => {
  vi.resetAllMocks()
  Object.defineProperties(URL, { createObjectURL: {value: () => 'blob:test', configurable:true}, revokeObjectURL: {value: () => undefined, configurable:true} })
  vi.mocked(annotations.listBatchMembers).mockResolvedValue({
    items: [0, 1, 2, 3].map(id => ({ id, file_name: `frame_${id}.jpg` })), total: 52, offset: 0, limit: 24,
  })
  vi.mocked(annotations.batchImage).mockResolvedValue(new Blob())
  vi.mocked(annotations.editedFrameBatch).mockResolvedValue('batch-from-video-edited')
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
      extracted_frames: 52,
      skipped_duplicates: 2,
      scanned_frames: 54,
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

    await page.get('.ann-create-actions .ui-button--primary').trigger('click')
    await flushPromises()
    const maxInput = page.find('input[max="2000"]').element as HTMLInputElement
    expect(maxInput.value).toBe('300')
    const dedupCheck = page.find('.ann-video-dedup-row input[type="checkbox"]').element as HTMLInputElement
    expect(dedupCheck.checked).toBe(true)

    expect(page.get('.ann-create-actions .ui-button--primary').text()).toBe('开始抽帧')
    await page.get('.ann-create-actions .ui-button--primary').trigger('click')
    await flushPromises()
    expect(annotations.uploadVideoBatch).toHaveBeenCalledWith(
      'project-1',
      videoFile,
      expect.objectContaining({ mode: 'interval_frames', max_frames: 300, dedup_enabled: true }),
    )
    expect(page.text()).toContain('已抽取 52 帧')
    expect(page.text()).toContain('已跳过重复帧 2 张')

    await page.get('.ann-create-actions .ui-button--primary').trigger('click')
    await flushPromises()
    const frames = page.get('.ann-frame-results')
    page.getComponent(AnnotationFrameResults).vm.$emit('editing', true)
    await flushPromises()
    expect(page.find('.ann-create-actions').exists()).toBe(false)
    expect(page.get('.ann-wizard-steps [aria-current="step"]').text()).toContain('抽帧结果')
    page.getComponent(AnnotationFrameResults).vm.$emit('editing', false)
    await flushPromises()
    expect(page.get('.ann-wizard-steps [aria-current="step"]').text()).toContain('抽帧结果')
    const frameCheckboxes = frames.findAll('.ann-frames input')
    await frameCheckboxes[2]!.setValue(true)
    await frameCheckboxes[3]!.setValue(true)
    const remove = () => frames.findAll('button').find(button => button.text() === '移除所选')!
    await remove().trigger('click')
    expect(frames.text()).toContain('保留图片 52 / 52')
    page.getComponent(ConfirmDialog).vm.$emit('confirm')
    await flushPromises()
    expect(frames.text()).toContain('保留图片 50 / 52')
    expect(frames.findAll('.ann-frames article')).toHaveLength(2)
    await frames.findAll('button').find(button => button.text() === '撤销上次移除')!.trigger('click')
    expect(frames.text()).toContain('保留图片 52 / 52')
    await frames.findAll('.ann-frames input')[2]!.setValue(true)
    await frames.findAll('.ann-frames input')[3]!.setValue(true)
    await remove().trigger('click')
    page.getComponent(ConfirmDialog).vm.$emit('confirm')
    await flushPromises()
    await page.get('.ann-create-actions .ui-button--primary').trigger('click')
    await flushPromises()
    const classNameInput = page.find('.ann-table .ann-cell-input')
    await classNameInput.setValue('scratch')
    await page.get('.ann-create-actions .ui-button--primary').trigger('click')
    await flushPromises()
    await page.get('.ann-create-actions .ui-button--primary').trigger('click')
    await flushPromises()
    expect(annotations.editedFrameBatch).toHaveBeenCalledWith(
      'project-1', 'batch-from-video', 52, { 2: { excluded: true }, 3: { excluded: true } }, expect.any(AbortSignal),
    )
    expect(annotations.createJob).toHaveBeenCalledWith(
      expect.objectContaining({
        source_kind: 'image_batch',
        image_batch_id: 'batch-from-video-edited',
      }),
    )
    expect(router.currentRoute.value.fullPath).toBe('/annotations/vid-job?task=task-prep-vid')
  } finally {
    page.unmount()
  }
})

it('shows the auto-label option for anomaly annotation jobs', async () => {
  vi.resetAllMocks()
  setActivePinia(createPinia())
  vi.mocked(annotations.getAnnotationCapabilities).mockResolvedValue({
    task_types: ['detection', 'anomaly'],
    auto_annotation: true,
    workflow_annotation: false,
  })
  useProjectStore().selectedProjectId = 'project-1'
  useSessionStore().currentUser = {
    scopes: ['datasets:read', 'annotations:write'],
    project_ids: ['project-1'],
  } as never
  const version = {
    dataset_id: 'ds-anom',
    dataset_version_id: 'v-anom',
    version_number: 1,
    display_name: 'Bottle anomaly',
    task_type: 'anomaly',
    sample_count: 10,
    metadata: { content_revision: 'r1' },
    split_counts: { train: 10 },
  }
  vi.mocked(datasets.listDatasetVersionPage).mockResolvedValue({ items: [version], total: 1 } as never)
  vi.mocked(datasets.getDatasetWorkspace).mockResolvedValue({ ...version, categories: [{ category_id: 1, name: 'defect' }] } as never)
  vi.mocked(datasets.listDatasetSamples).mockResolvedValue({ items: [], total: 0 } as never)
  vi.mocked(annotations.createJob).mockResolvedValue({ job_id: 'anom-job', task_id: 'task-prep-anom' } as never)

  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/annotations/new', component: AnnotationCreatePage },
      { path: '/annotations/:id', component: { template: '<div />' } },
    ],
  })
  await router.push('/annotations/new')
  const page = mount(AnnotationCreatePage, { global: { plugins: [router, i18n], stubs: { DatasetSampleImage: true } } })
  try {
    await flushPromises()
    const sourceSegment = page.findAllComponents(SegmentedButtonGroup)[0]!
    sourceSegment.vm.$emit('update:modelValue', 'dataset')
    await flushPromises()
    await page.get('.ann-version-table input[value="v-anom"]').setValue(true)
    await flushPromises()
    await page.get('.ann-create-actions .ui-button--primary').trigger('click')
    await flushPromises()
    await page.get('.ann-create-actions .ui-button--primary').trigger('click')
    await flushPromises()

    const typeSelect = page.findAllComponents(Select).find(c => c.attributes('aria-label') === '标注类型' || c.props('ariaLabel') === '标注类型')!
    typeSelect.vm.$emit('update:modelValue', 'anomaly')
    await flushPromises()
    expect(page.text()).toContain('创建后进入完全自动标注')
  } finally {
    page.unmount()
  }
})
