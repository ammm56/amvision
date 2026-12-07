import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { expect, it, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'
import { useProjectStore } from '@/app/stores/project.store'
import { useSessionStore } from '@/app/stores/session.store'
import { i18n } from '@/platform/i18n'
import * as datasets from '@/modules/datasets/services/dataset-workspace.service'
import * as annotations from '../services/annotation.service'
import Select from '@/shared/ui/components/Select.vue'
import AnnotationCreatePage from './AnnotationCreatePage.vue'

vi.mock('@/modules/datasets/services/dataset-workspace.service', () => ({
  listDatasetVersionPage: vi.fn(), getDatasetWorkspace: vi.fn(), listDatasetSamples: vi.fn(),
}))
vi.mock('../services/annotation.service', () => ({ createJob: vi.fn(), uploadImages: vi.fn(), getAnnotationCapabilities: vi.fn() }))

it('retains selected samples across pages and prevents cross-type annotation copying', async () => {
  setActivePinia(createPinia())
  vi.mocked(annotations.getAnnotationCapabilities).mockResolvedValue({
    task_types: ['detection', 'classification'], auto_annotation: false, workflow_annotation: false,
  })
  useProjectStore().selectedProjectId = 'project-1'
  useSessionStore().currentUser = { scopes: ['datasets:read', 'annotations:write'], project_ids: ['project-1'] } as never
  const version = { dataset_version_id: 'v1', dataset_id: 'parts', version_number: 2, task_type: 'detection',
    sample_count: 25, metadata: { content_revision: 'r2' }, split_counts: { train: 25 } }
  vi.mocked(datasets.listDatasetVersionPage).mockResolvedValue({ items: [version], total: 1 } as never)
  vi.mocked(datasets.getDatasetWorkspace).mockResolvedValue({ ...version, categories: [{ category_id: 1, name: 'part' }] } as never)
  vi.mocked(datasets.listDatasetSamples).mockImplementation(async (_, __, query) => ({
    items: [{ sample_id: 's' + query.offset, file_name: 'part.jpg', split: 'train' }],
    total: 25, offset: query.offset, limit: 24,
  }) as never)
  vi.mocked(annotations.createJob).mockResolvedValue({ job_id: 'created', task_id: 'prepare' } as never)
  const router = createRouter({ history: createMemoryHistory(), routes: [
    { path: '/annotations/new', component: AnnotationCreatePage },
    { path: '/annotations/:id', component: { template: '<div />' } },
  ] })
  await router.push('/annotations/new')
  const page = mount(AnnotationCreatePage, { global: { plugins: [router, i18n] } })
  try {
    await flushPromises()
    page.getComponent(Select).vm.$emit('update:modelValue', 'v1')
    await flushPromises()
    await page.get('input[type=checkbox]').setValue(true)
    await flushPromises()
    await page.get('.sample-list input').setValue(true)
    await page.findAll('.sample-picker button').at(-1)!.trigger('click')
    await flushPromises()
    await page.get('.sample-list input').setValue(true)
    await page.get('.ui-wizard-footer__end button:last-child').trigger('click')
    await flushPromises()
    await page.get('input[maxlength="255"]').setValue('classify parts')
    await page.get('input[type=checkbox]').setValue(true)
    page.getComponent(Select).vm.$emit('update:modelValue', 'classification')
    await flushPromises()
    expect(page.get<HTMLInputElement>('input[type=checkbox]').element.disabled).toBe(true)
    expect(page.get<HTMLInputElement>('input[type=checkbox]').element.checked).toBe(false)
    await page.get('.ui-wizard-footer__end button:last-child').trigger('click')
    await flushPromises()
    await page.get('.ui-wizard-footer__end button:last-child').trigger('click')
    await flushPromises()
    expect(annotations.createJob).toHaveBeenCalledWith(expect.objectContaining({
      task_type: 'classification', copy_annotations: false, sample_ids: ['s0', 's24'],
      expected_content_revision: 'r2', dataset_version_id: 'v1',
    }))
    expect(router.currentRoute.value.fullPath).toBe('/annotations/created?task=prepare')
  } finally {
    page.unmount()
  }
})
