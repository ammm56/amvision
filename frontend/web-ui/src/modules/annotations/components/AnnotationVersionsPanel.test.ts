import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { beforeEach, expect, it, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'
import { useSessionStore } from '@/app/stores/session.store'
import { listDatasetCatalog } from '@/modules/datasets/services/dataset-workspace.service'
import { i18n } from '@/platform/i18n'
import SideDrawer from '@/shared/ui/components/SideDrawer.vue'
import * as api from '../services/annotation.service'
import AnnotationVersionsPanel from './AnnotationVersionsPanel.vue'

vi.mock('@/modules/datasets/services/dataset-workspace.service', () => ({ listDatasetCatalog: vi.fn() }))
vi.mock('../services/annotation.service', () => ({
  listVersions: vi.fn(),
  getVersion: vi.fn(),
  listPublications: vi.fn(),
  publishVersion: vi.fn(),
  publishJob: vi.fn(),
}))

const job: api.AnnotationJob = {
  id: 'job-1',
  project_id: 'project-1',
  name: '连接器轮廓标注',
  task_type: 'segmentation',
  state: 'available',
  revision: 6,
  rules_revision: 2,
  rules: { categories: [], instructions: '', keypoint_names: [], skeleton: [] },
  updated_at: '2026-12-10T02:08:00Z',
  counts: { annotated: 2 },
  source: { kind: 'image_batch' },
}
const publication: api.PublicationReference = {
  dataset_id: 'dataset-1',
  dataset_version_id: 'version-4',
  dataset_name: '连接器实例分割',
  version_number: 4,
  created_at: '2026-12-10T02:08:00Z',
  created_by: 'annotator',
}
const revision: api.AnnotationVersion = {
  id: 'snapshot-2',
  number: 2,
  description: '连接器轮廓微调完成',
  created_at: '2026-12-10T02:08:00Z',
  created_by: 'annotator',
  digest: 'test-digest',
  summary: { sample_count: 2, object_count: 3, counts: { annotated: 2 } },
  latest_publication: publication,
}

beforeEach(() => {
  vi.resetAllMocks()
  vi.mocked(listDatasetCatalog).mockResolvedValue({ items: [{ dataset_id: 'dataset-1', display_name: '连接器实例分割' }], total: 1 } as never)
  vi.mocked(api.listVersions).mockResolvedValue({ items: [revision], total: 1, offset: 0, limit: 20 })
  vi.mocked(api.getVersion).mockResolvedValue({
    ...revision,
    total: 2,
    offset: 0,
    limit: 20,
    snapshot: {
      revision: 6,
      rules_revision: 2,
      rules: { categories: [], instructions: '', keypoint_names: [], skeleton: [] },
      samples: [
        { id: 'sample-1', file_name: 'conn_0001.jpg', status: 'annotated', revision: 1, object_count: 1, disposition: 'normal', reason: '', is_anomalous: null },
        { id: 'sample-2', file_name: 'conn_0002.jpg', status: 'annotated', revision: 2, object_count: 2, disposition: 'normal', reason: '', is_anomalous: null },
      ],
    },
  })
  vi.mocked(api.listPublications).mockResolvedValue({ items: [publication] } as never)
  vi.mocked(api.publishVersion).mockResolvedValue({ task_id: 'publish-task' } as never)
})

async function render(scopes: string[]) {
  const pinia = createPinia()
  useSessionStore(pinia).currentUser = { scopes, project_ids: [job.project_id] } as never
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', component: { template: '<div />' } },
      { path: '/datasets/:dataset/versions/:version', component: { template: '<div />' } },
    ],
  })
  await router.push('/')
  const wrapper = mount(AnnotationVersionsPanel, {
    props: { job, refresh: 0, blocked: false },
    global: { plugins: [pinia, i18n, router], stubs: { AnnotationPublicationPreview: true, teleport: true } },
  })
  await flushPromises()
  return wrapper
}

it('keeps five history columns and puts provenance, rules and samples in the snapshot drawer', async () => {
  const wrapper = await render(['annotations:read', 'annotations:manage', 'datasets:read'])
  try {
    const columns = wrapper.findAll('.ann-versions-table th').map(th => th.text())
    expect(columns).toEqual(['快照', '说明', '创建时间', '输出数据集版本', '操作'])
    expect(wrapper.get('.ann-versions-table a').attributes('href')).toContain('/datasets/dataset-1/versions/version-4')
    await wrapper.get('.ann-versions-table button').trigger('click')
    await flushPromises()
    const drawer = wrapper.findAllComponents(SideDrawer).find(item => item.props('open'))!
    expect(drawer.props('size')).toBe('compact')
    expect(wrapper.get('.ann-snapshot-detail').text()).toContain('类别与规则')
    expect(wrapper.get('.ann-snapshot-samples').text()).toContain('conn_0002.jpg')
    expect(wrapper.get('.ann-snapshot-detail').text()).toContain('快照统计')
    expect(wrapper.get('.annotation-version-publications a').attributes('href')).toContain('project_id=project-1')
    await wrapper.findAll('.ann-snapshot-footer button').find(item => item.text() === '恢复为当前草稿')!.trigger('click')
    expect(wrapper.emitted('restore')?.[0]).toEqual([revision])
  } finally {
    wrapper.unmount()
  }
})

it('saves a standalone snapshot and publishes an unpublished snapshot with the configured dataset', async () => {
  const unpublished = { ...revision, latest_publication: null }
  vi.mocked(api.listVersions).mockResolvedValue({ items: [unpublished], total: 1, offset: 0, limit: 20 })
  vi.mocked(api.listPublications).mockResolvedValue({ items: [] } as never)
  const wrapper = await render(['annotations:read', 'annotations:write', 'annotations:publish', 'datasets:read', 'datasets:write'])
  try {
    expect(wrapper.get<HTMLInputElement>('input[name="annotation-job-dataset-target"][value=existing]').element.checked).toBe(true)
    await wrapper.get('textarea').setValue('独立保存说明')
    await wrapper.findAll('.ann-publish-card__submit button').find(item => item.text() === '仅保存标注快照')!.trigger('click')
    expect(wrapper.emitted('save')?.[0]).toEqual(['独立保存说明'])
    expect(api.publishJob).not.toHaveBeenCalled()
    await wrapper.get('.ann-versions-table button').trigger('click')
    await flushPromises()
    expect(wrapper.get('.ann-snapshot-detail').text()).toContain('未生成')
    await wrapper.get('.ann-snapshot-footer__primary').trigger('click')
    await flushPromises()
    expect(wrapper.get('.ann-snapshot-publish').text()).toContain(revision.description)
    await wrapper.findAll('button').find(item => item.text() === '确认生成')!.trigger('click')
    await flushPromises()
    expect(api.publishVersion).toHaveBeenCalledWith(job.id, revision.id, job.revision, publication.dataset_id, 'annotated', 0.6,
      expect.any(String), expect.objectContaining({ split_ratios: [60, 20, 20] }))
    expect(wrapper.emitted('published')?.[0]).toEqual(['publish-task'])
  } finally {
    wrapper.unmount()
  }
})
