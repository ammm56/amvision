import { findTaskDatasetVersion } from '@/modules/datasets/services/dataset-workspace.service'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { i18n } from '@/platform/i18n'
import { updateAnomalyModelVersionThresholds } from '../services/model.service'
import {
  fetchDenseLayer,
  getDenseReport,
  getModelEvaluation,
  listDenseSamples,
  type DenseEvaluationReport,
  type ModelEvaluationRecord,
} from '../services/model-evaluation.service'
import DenseEvaluationDetailPage from './DenseEvaluationDetailPage.vue'

vi.mock('vue-router', () => ({
  useRoute: () => ({ params: { taskType: 'anomaly', taskId: 'eval-anom-1' } }),
}))
const selectProject = vi.hoisted(() => vi.fn())
vi.mock('@/app/stores/project.store', () => ({
  useProjectStore: () => ({ projects: [{ project_id: 'proj-1' }], selectedProjectId: 'other', selectProject }),
}))
vi.mock('../model-display-name', () => ({
  readCatalogVersionNames: vi.fn(async () => new Map([['mv-anom-1', 'Metal · v2']])),
}))
vi.mock('@/app/stores/session.store', () => ({
  useSessionStore: () => ({ currentUser: null, hasScopes: () => true }),
}))
vi.mock('../services/model.service', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../services/model.service')>()),
  updateAnomalyModelVersionThresholds: vi.fn(),
}))
vi.mock('../services/model-evaluation.service', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../services/model-evaluation.service')>()),
  getModelEvaluation: vi.fn(),
  getDenseReport: vi.fn(),
  fetchDenseLayer: vi.fn(),
  listDenseSamples: vi.fn(),
}))

vi.mock('@/modules/datasets/services/dataset-workspace.service', () => ({
  findTaskDatasetVersion: vi.fn(),
  getDatasetWorkspace: vi.fn(),
}))

enableAutoUnmount(afterEach)

const task: ModelEvaluationRecord = {
  task_id: 'eval-anom-1',
  display_name: 'PatchCore 金属缺陷评估',
  project_id: 'proj-1',
  state: 'succeeded',
  created_at: '2026-12-17T02:00:00Z',
  finished_at: '2026-12-17T02:00:15Z',
  sample_count: 20,
  metadata: {
    model_id: 'model-anom-1',
    model_version_id: 'mv-anom-1',
  },
}

const report: DenseEvaluationReport = {
  source_model: 'patchcore · v1',
  source_dataset: 'metal-mvtec · v1',
  split_name: 'test',
  duration_seconds: 12.4,
  sample_count: 20,
  normal_count: 10,
  anomaly_count: 10,
  image_auroc: 0.985,
  image_f1: 0.952,
  image_precision: 0.909,
  image_recall: 1.0,
  image_fpr: 0.1,
  pixel_auroc: 0.971,
  pixel_f1: 0.812,
  pixel_precision: 0.8,
  pixel_recall: 0.75,
  pixel_counts: { tp: 120, fp: 30, fn: 40 },
  mask_overlap: { hits: 7, total: 10 },
  aupro_030: 0.934,
  aupimo: 0.912,
  pixel_sample_count: 10,
  threshold: 0.514259,
  pixel_threshold: 0.45,
  normal_quantile_warning: true,
  confusion_matrix: { tp: 10, fp: 1, tn: 9, fn: 0 },
  operating_points: [
    { target_recall: 0.95, threshold: 0.612500041, fpr: 0.0, actual_recall: 1.0, tp: 10, fp: 0, tn: 10, fn: 0 },
    { target_recall: 0.99, threshold: 0.584, fpr: 0.1, actual_recall: 1.0, tp: 10, fp: 1, tn: 9, fn: 0 },
    { target_recall: 1.0, threshold: 0.584, fpr: 0.1, actual_recall: 1.0, tp: 10, fp: 1, tn: 9, fn: 0 },
  ],
  per_category_metrics: [
    {
      category: 'metal_plate',
      sample_count: 20,
      normal_count: 10,
      anomaly_count: 10,
      image_auroc: 0.985,
      f1: 0.952,
      precision: 0.909,
      recall: 1.0,
      fpr: 0.1,
      fp: 1,
      fn: 0,
    },
  ],
  per_defect_metrics: [
    {
      category: 'metal_plate',
      defect: 'scratch',
      pixel_f1: 0.645,
      mask_overlap: { hits: 7, total: 10 },
      sample_count: 10,
      detected_count: 10,
      fn: 0,
      recall: 1.0,
      mean_score: 0.88,
      image_auroc: 0.99,
    },
  ],
  raw_calibration: {
    image_min: 0.12,
    image_max: 4.5,
    raw_image_threshold: 2.31,
    threshold_source: 'normal_quantile_fallback',
    normal_quantile: 0.975,
  },
  active_thresholds: {
    image_threshold: 0.55,
    pixel_threshold: 0.45,
  },
}

describe('DenseEvaluationDetailPage (anomaly)', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    vi.mocked(getModelEvaluation).mockResolvedValue(task)
    vi.mocked(getDenseReport).mockResolvedValue({ file_status: 'ready', payload: report })
    vi.mocked(listDenseSamples).mockResolvedValue({
      total: 0,
      items: [],
    })
    vi.mocked(updateAnomalyModelVersionThresholds).mockResolvedValue({
      model_id: 'model-anom-1',
      model_version_id: 'mv-anom-1',
      active_thresholds: {
        image_threshold: 0.612500041,
        pixel_threshold: 0.45,
        updated_from: 'evaluation_fpr_at_recall_95',
        updated_at: '2026-12-17T03:00:00Z',
      },
      raw_calibration: report.raw_calibration ?? {},
    })
  })

  it('resolves a dataset version for the summary and preserves the original report reference', async () => {
    vi.mocked(getModelEvaluation).mockResolvedValue({
      ...task, metadata: { ...task.metadata, dataset_version_id: 'version-metal' },
    })
    vi.mocked(getDenseReport).mockResolvedValue({
      file_status: 'ready', payload: { ...report, source_dataset: 'version-metal' },
    })
    vi.mocked(findTaskDatasetVersion).mockResolvedValue({
      project_id: 'proj-1', dataset_version_id: 'version-metal', dataset_id: 'metal',
      display_name: 'Metal Nut', version_number: 3, task_type: 'anomaly', created_at: null,
      sample_count: 26, category_count: 1, object_count: 26, split_counts: { train: 12, test: 14 }, metadata: {},
    })
    const wrapper = mount(DenseEvaluationDetailPage, { global: { plugins: [i18n] } })
    await flushPromises()
    expect(selectProject).toHaveBeenCalledExactlyOnceWith('proj-1')
    expect(wrapper.text()).toContain('Metal · v2')
    expect(findTaskDatasetVersion).toHaveBeenCalledWith('proj-1', 'version-metal', expect.anything())
    expect(wrapper.get('[title="version-metal"]').text()).toBe('Metal Nut · v3')
  })

  it('aligns predicted outlines with the original and annotated mask without replacing the heatmap', async () => {
    vi.mocked(listDenseSamples).mockResolvedValue({
      total: 1, items: [{
        index: 0, name: 'part.png', has_truth: true, has_prediction: true, label: 'anomaly',
        predicted_label: 'anomaly', score: 0.8, raw_score: 3.25,
        response_pixels: 125, response_iou: 0.25, peak_in_truth: false,
        pixel_counts: { tp: 30, fp: 95, fn: 12 },
        defect_regions: [{ region_id: 1, polygon: [[10, 20], [40, 20], [10, 50]] }],
      }],
    })
    vi.mocked(fetchDenseLayer).mockResolvedValue(new Blob())
    const wrapper = mount(DenseEvaluationDetailPage, { global: { plugins: [i18n], stubs: ['RouterLink'] } })
    await flushPromises()
    expect(fetchDenseLayer).toHaveBeenCalledWith('anomaly', task.task_id, 0, 'truth', expect.anything())
    expect(wrapper.get('[data-raw-score]').text()).toContain('3.25')
    expect(wrapper.text()).toContain('25.00%')
    expect(wrapper.text()).toContain('标注外')
    expect(wrapper.text()).toContain('输出掩膜误报 / 漏检像素 · 95 / 12')
    const load = async () => {
      const image = wrapper.get('.dense-images figure:first-child img')
      Object.defineProperties(image.element, { naturalWidth: { value: 640 }, naturalHeight: { value: 320 } })
      await image.trigger('load')
      expect(wrapper.get('svg.dense-outlines').attributes('viewBox')).toBe('0 0 640 320')
      expect(wrapper.get('.dense-outlines polygon').attributes('points')).toBe('10,20 40,20 10,50')
    }
    await load()
    await wrapper.get('[data-show-truth]').trigger('click')
    await load()
    expect(wrapper.find('.heatmap-scale').exists()).toBe(true)
    await wrapper.get('.dense-images input[type=checkbox]').setValue(false)
    expect(wrapper.find('.dense-outlines').exists()).toBe(false)
  })

  it('warns when the training test split was used for calibration', async () => {
    vi.mocked(getDenseReport).mockResolvedValue({
      file_status: 'ready', payload: { ...report, raw_calibration: { validation_split_used: 'test' } },
    })
    const wrapper = mount(DenseEvaluationDetailPage, { global: { plugins: [i18n], stubs: ['RouterLink'] } })
    await flushPromises()
    expect(wrapper.text()).toMatch(/独立验收|not independent/)
  })

  it('renders industrial metrics, FPR@Recall operating points, breakdown tab, and updates active_thresholds on click', async () => {
    const wrapper = mount(DenseEvaluationDetailPage, {
      global: { plugins: [i18n], stubs: ['RouterLink'] },
    })
    await flushPromises()

    expect(wrapper.text()).toContain('q=0.975')
    expect(wrapper.text()).toContain('0.985')
    expect(wrapper.text()).toContain('AUPRO@0.30 0.934')
    expect(wrapper.text()).toContain('AUPIMO 0.912')
    expect(wrapper.text()).toContain('Recall ≥ 95%')
    expect(wrapper.text()).toContain('0.612500041')

    expect(wrapper.get('[data-evaluated-threshold]').text()).toBe('0.514259')
    expect(wrapper.text()).toContain('掩膜命中 7 / 10')
    const applyButtons = wrapper.findAll('[data-apply-operating-point]')
    expect(applyButtons).toHaveLength(3)
    await applyButtons[0].trigger('click')
    await flushPromises()

    expect(updateAnomalyModelVersionThresholds).toHaveBeenCalledWith({
      projectId: 'proj-1',
      modelId: 'model-anom-1',
      versionId: 'mv-anom-1',
      imageThreshold: 0.612500041,
      updatedFrom: 'evaluation_fpr_at_recall_95',
    })
    expect(wrapper.text()).toContain('已将版本默认阈值更新为 0.612500041')

    expect(wrapper.get('[data-evaluated-threshold]').text()).toBe('0.514259')
    await wrapper.findAll('[role="tab"], button').find((b) => b.text().includes('像素级效果'))?.trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('120 / 30 / 40')
    // Switch to 多维度拆解 tab
    const breakdownTab = wrapper.findAll('[role="tab"], button').find((b) => b.text().includes('多维度拆解'))
    expect(breakdownTab).toBeDefined()
    await breakdownTab?.trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('0.645')
    expect(wrapper.findAll('td').some(cell => cell.text() === '7 / 10')).toBe(true)
    await flushPromises()
    expect(wrapper.text()).toContain('metal_plate')
    expect(wrapper.text()).toContain('scratch')
  })
})
