import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { invalidateWorkbenchSnapshots } from '@/shared/api/workbench-snapshot'
import { useProjectStore } from '@/app/stores/project.store'
import { useSessionStore } from '@/app/stores/session.store'
import { i18n, setI18nLocale } from '@/platform/i18n'
import ModelOperationsPage from '@/modules/models/pages/ModelOperationsPage.vue'
import ModelConversionSourcePickerDialog from '@/modules/models/components/ModelConversionSourcePickerDialog.vue'
import ModelConversionForm from '@/modules/models/components/ModelConversionForm.vue'
import AdditionalEvaluationPanel from '@/modules/models/components/AdditionalEvaluationPanel.vue'
import TrainingTaskList from '@/modules/models/components/TrainingTaskList.vue'
import ModelTrainingForm from '@/modules/models/components/ModelTrainingForm.vue'
import SelectField from '@/shared/ui/components/Select.vue'
import {
  createModelConversionTask, createModelTrainingTask, getModelConversionTaskDetail, getModelTrainingTaskDetail, listDeploymentSourceModels, listPlatformBaseModels, listTrainingParameterSchemas,
  listModelTrainingTasks, listModelConversionTasks, type DeploymentSourceModelSummary,
  listProjectModelCatalog, previewModelConversion,
} from '@/modules/models/services/model.service'
import { getDatasetExportDetail, listProjectDatasetExports, type DatasetExportSummary } from '@/modules/datasets/services/dataset.service'
import { listDatasetVersionPage } from '@/modules/datasets/services/dataset-workspace.service'
import { createModelEvaluation, listDetectionEvaluations, listModelEvaluations } from '@/modules/models/services/model-evaluation.service'
import { conversionTask, trainingTask } from './task_lifecycle_support'

vi.mock('@/modules/models/services/model.service', async (importOriginal) => ({
  ...await importOriginal<typeof import('@/modules/models/services/model.service')>(),
  createModelConversionTask: vi.fn(), previewModelConversion: vi.fn(), listDeploymentSourceModels: vi.fn(), listPlatformBaseModels: vi.fn(),
  listTrainingParameterSchemas: vi.fn(), listModelTrainingTasks: vi.fn(), listModelConversionTasks: vi.fn(),
  listProjectModelCatalog: vi.fn(), getModelTrainingTaskDetail: vi.fn(), createModelTrainingTask: vi.fn(), getModelConversionTaskDetail: vi.fn(),
}))
vi.mock('@/modules/datasets/services/dataset.service', async (importOriginal) => ({
  ...await importOriginal<typeof import('@/modules/datasets/services/dataset.service')>(), listProjectDatasetExports: vi.fn(), getDatasetExportDetail: vi.fn(),
}))
vi.mock('@/modules/datasets/services/dataset-workspace.service', async (importOriginal) => ({
  ...await importOriginal<typeof import('@/modules/datasets/services/dataset-workspace.service')>(), listDatasetVersionPage: vi.fn(),
}))
vi.mock('@/modules/models/services/model-evaluation.service', async (importOriginal) => ({
  ...await importOriginal<typeof import('@/modules/models/services/model-evaluation.service')>(),
  listDetectionEvaluations: vi.fn(), listModelEvaluations: vi.fn(), createModelEvaluation: vi.fn(),
}))
vi.mock('@/modules/models/training-parameter-support', async (importOriginal) => ({
  ...await importOriginal<typeof import('@/modules/models/training-parameter-support')>(),
  getDefaultTrainingModelParameterValues: () => ({ learning_rate: '0.001' }),
  getModelLayerTrainingFields: () => [],
  validateTrainingModelLayerValues: () => null,
}))
enableAutoUnmount(afterEach)

const sourceModel: DeploymentSourceModelSummary = {
  model_id: 'model-trained', project_id: 'project-1', scope_kind: 'project', model_name: 'PCB classifier',
  model_type: 'yolo11', task_type: 'classification', model_scale: 's', metadata: { display_name: '托盘分类' }, version_count: 1, build_count: 0,
  available_versions: [{
    model_version_id: 'version-trained', source_kind: 'training-output', file_ids: ['checkpoint', 'labels'],
    metadata: { category_names: ['ok', 'ng', 'rework'] }, checkpoint_file_id: 'checkpoint', checkpoint_storage_uri: 'best.pt',
    labels_file_id: 'labels', labels_storage_uri: 'labels.txt',
  }],
}

function setupPage() {
  const pinia = createPinia()
  const projects = useProjectStore(pinia)
  projects.projects = [{ project_id: 'project-1', display_name: 'Project 1', description: '' }]
  projects.selectedProjectId = 'project-1'
  const session = useSessionStore(pinia)
  session.currentUser = {
    principal_id: 'user-1', principal_type: 'user', project_ids: ['project-1', 'project-2'], scopes: ['models:read', 'tasks:read', 'tasks:write'],
    username: 'tester', display_name: 'Tester', auth_provider_kind: 'local', auth_credential_kind: 'session',
  }
  vi.spyOn(session, 'ensureDeviceBootstrap').mockResolvedValue(null)
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/:pathMatch(.*)*', component: { template: '<div />' } }] })
  const mountPage = () => ({ projects, router, wrapper: mount(ModelOperationsPage, {
    global: { plugins: [pinia, i18n, router], stubs: {
      ResourceCleanupPanel: true, ImportedModelAssets: true,
      TrainingDatasetExportPickerDialog: true, RouterLink: { props: ['to'], template: '<a :href="to"><slot /></a>' },
    } },
  }) })
  return { router, mountPage, session }
}

async function page() {
  const app = setupPage()
  await app.router.push('/models')
  return app.mountPage()
}
async function settlePage(): Promise<void> {
  await flushPromises()
  await vi.dynamicImportSettled()
  await flushPromises()
}

async function openConversionWizard(wrapper: Awaited<ReturnType<typeof page>>['wrapper']): Promise<void> {
  await wrapper.get('[data-tab-id="conversion"]').trigger('click')
  await settlePage()
  await wrapper.findAll('button').find(button => button.text().includes('创建转换'))!.trigger('click')
  await settlePage()
}


beforeEach(() => {
  invalidateWorkbenchSnapshots()
  vi.clearAllMocks()
  setI18nLocale('zh-CN')
  vi.mocked(listPlatformBaseModels).mockResolvedValue([])
  vi.mocked(listDeploymentSourceModels).mockImplementation(async (projectId, taskType) => projectId === 'project-1' && taskType === 'classification' ? [sourceModel] : [])
  vi.mocked(listTrainingParameterSchemas).mockResolvedValue({ protocol_version: 1, items: [] })
  vi.mocked(listProjectDatasetExports).mockResolvedValue([])
  vi.mocked(listDatasetVersionPage).mockResolvedValue({ items: [], total: 0, offset: 0, limit: 100 })
  vi.mocked(listModelTrainingTasks).mockResolvedValue([])
  vi.mocked(listModelConversionTasks).mockResolvedValue([])
  vi.mocked(listDetectionEvaluations).mockResolvedValue([])
  vi.mocked(listModelEvaluations).mockResolvedValue([])
  vi.mocked(listProjectModelCatalog).mockResolvedValue({ items: [], total: 0 })
  vi.mocked(createModelConversionTask).mockResolvedValue({ task_id: 'conversion-1' } as never)
  vi.mocked(previewModelConversion).mockResolvedValue({ task_type: 'classification', source_model_version_id: 'version-trained', target_formats: ['openvino-ir'], steps: [] })
})

it('prefills an anomaly training version from later pages and blocks empty evaluation splits', async () => {
  const app = setupPage()
  app.session.currentUser!.scopes.push('datasets:read')
  vi.mocked(listDeploymentSourceModels).mockResolvedValue([{ ...sourceModel, task_type: 'anomaly', model_type: 'patchcore' }])
  const dataset = {
    dataset_version_id: 'metal-v2', version_number: 2, display_name: '金属', dataset_id: 'metal',
    project_id: 'project-1', task_type: 'anomaly', created_at: null, sample_count: 3, category_count: 2,
    object_count: 0, split_counts: { val: 3 }, metadata: {},
  }
  vi.mocked(listDatasetVersionPage).mockImplementation(async query => ({
    items: query.offset ? [dataset] : [{ ...dataset, dataset_version_id: 'train-only', version_number: 1, split_counts: { train: 3 } }],
    total: 2, offset: Number(query.offset), limit: 1,
  }))
  await app.router.push({ path: '/models', query: {
    tab: 'evaluation', evaluation: 'anomaly', evaluationFrom: 'version-trained', datasetFrom: 'metal-v2',
  } })
  const { wrapper } = app.mountPage()
  await settlePage()
  const panel = wrapper.getComponent(AdditionalEvaluationPanel)
  const [model, version, split] = panel.findAllComponents(SelectField)
  expect(model?.props('modelValue')).toBe('version-trained')
  expect(version?.props('modelValue')).toBe('metal-v2')
  expect(split?.props('modelValue')).toBe('val')
  expect(split?.props('options')).toEqual([{ value: 'val', label: 'val · 3' }])
  version!.vm.$emit('update:modelValue', 'train-only')
  await settlePage()
  expect(panel.text()).toContain('该版本没有 test 或 val 样本')
  expect(panel.get('button[type="submit"]').attributes('disabled')).toBeDefined()
  wrapper.unmount()
})

it('shows report titles for existing classification evaluations and preserves user-entered names', async () => {
  const app = setupPage()
  const existing = {
    task_id: 'evaluation-default', project_id: 'project-1', state: 'succeeded', created_at: '2026-11-24T05:42:00Z',
    display_name: 'classification evaluation dataset-export-1', uses_default_name: null,
    model_version_id: 'version-trained', dataset_export_id: 'dataset-export-1', sample_count: 96,
  }
  vi.mocked(listModelEvaluations).mockResolvedValue([
    existing,
    { ...existing, task_id: 'evaluation-custom', display_name: '产线分类复核' },
    { ...existing, task_id: 'evaluation-user-entered', uses_default_name: false },
    { ...existing, task_id: 'evaluation-unavailable', model_version_id: 'removed-version' },
  ])
  vi.mocked(listProjectModelCatalog).mockResolvedValue({
    items: [{
      ...sourceModel,
      available_versions: [{ ...sourceModel.available_versions[0]!, version_number: 2 }],
    }],
    total: 1,
  })
  await app.router.push({ path: '/models', query: { tab: 'evaluation', evaluation: 'classification' } })
  const { wrapper } = app.mountPage()
  await settlePage()
  const panel = wrapper.getComponent(AdditionalEvaluationPanel)
  expect(panel.findAll('tbody tr').map(row => row.get('td').text())).toEqual([
    '图像分类评估 · 托盘分类 · v2',
    '产线分类复核',
    'classification evaluation dataset-export-1',
    '图像分类评估',
  ])
  expect(panel.get('tbody a').attributes('href')).toBe('/models/classification/evaluation-tasks/evaluation-default')
})

describe('ModelOperationsPage copied training draft', () => {
  const baseModel = { ...sourceModel, model_id: 'model-base', model_scale: 's', scope_kind: 'platform-base' }
  const source = {
    ...trainingTask('old-training'), state: 'cancelled', model_scale: 's',
    task_spec: {
      output_model_name: 'one-tray-series', warm_start_model_version_id: 'version-trained', recipe_id: 'default',
      max_epochs: 31, batch_size: 4, input_size: { width: 224, height: 224 }, evaluation_interval: 2,
      dataset_export_id: 'old-export', dataset_export_manifest_key: 'datasets/old-export/manifest.json',
      extra_options: { batch_mode: 'fixed', amp_mode: 'disabled', requested_device: 'cpu', disable_augmentation: true, learning_rate: 0.003 },
    },
  }
  const dataset = {
    project_id: 'project-1', task_type: 'classification', status: 'completed', metadata: {}, dataset_export_id: 'old-export',
    manifest_object_key: 'datasets/old-export/manifest.json', format_id: 'imagenet', sample_count: 15, split_names: ['train'],
  } as DatasetExportSummary

  async function openCopy() {
    vi.mocked(listPlatformBaseModels).mockResolvedValue([baseModel])
    vi.mocked(listTrainingParameterSchemas).mockResolvedValue({ protocol_version: 1, items: [{
      task_type: 'classification', model_type: 'yolo11', schema_name: 'classification-yolo11',
      parameter_schema: {}, default_parameters: {}, numeric_fields: [],
      capabilities: { postprocess_mode: 'classification', supports_nms_threshold: false, distribution_loss_name: null,
        augmentation_families: [], best_metric_name: 'accuracy', best_metric_direction: 'maximize' },
    }] })
    const app = setupPage()
    await app.router.push('/models?tab=training&task=classification&trainingFrom=old-training')
    const mounted = app.mountPage()
    await settlePage()
    return mounted
  }

  it('restores exact sources and settings, then clears the copy when the draft is cancelled', async () => {
    vi.mocked(getModelTrainingTaskDetail).mockResolvedValue(source)
    vi.mocked(getDatasetExportDetail).mockResolvedValue(dataset)
    const { wrapper, router } = await openCopy()
    const form = wrapper.getComponent(ModelTrainingForm)
    expect(getDatasetExportDetail).toHaveBeenCalledWith('old-export')
    expect(form.props()).toMatchObject({
      outputModelName: 'one-tray-series', warmStartModelVersionId: 'version-trained',
      trainingSelectedModelSummary: baseModel, selectedTrainingDatasetExport: dataset,
      maxEpochs: 31, batchMode: 'fixed', batchSize: 4, inputWidth: 224, inputHeight: 224,
      evaluationInterval: 2, ampMode: 'disabled', trainingDevice: 'cpu', trainingAugmentationEnabled: false,
      trainingModelParameterValues: { learning_rate: '0.003' },
    })
    form.vm.$emit('cancel')
    await settlePage()
    expect(router.currentRoute.value.query.trainingFrom).toBeUndefined()
    await wrapper.findAll('button').find(item => item.text() === '创建训练')!.trigger('click')
    await settlePage()
    expect(wrapper.getComponent(ModelTrainingForm).props()).toMatchObject({
      maxEpochs: 100, evaluationInterval: 5, warmStartModelVersionId: '', selectedTrainingDatasetExport: null,
    })
    expect(createModelTrainingTask).not.toHaveBeenCalled()
  })

  it('requires a new data selection after cleanup and rejects original tasks from another project', async () => {
    vi.mocked(getModelTrainingTaskDetail).mockResolvedValueOnce(source).mockResolvedValueOnce({ ...source, project_id: 'project-2' })
    vi.mocked(getDatasetExportDetail).mockResolvedValue({ ...dataset, metadata: { files_cleaned_at: '2026-11-19' } })
    const { wrapper } = await openCopy()
    expect(wrapper.getComponent(ModelTrainingForm).props('selectedTrainingDatasetExport')).toBeNull()
    expect(wrapper.text()).toContain('原数据集导出已不可用')
    vi.mocked(getDatasetExportDetail).mockClear()
    const other = await openCopy()
    expect(other.wrapper.findComponent(ModelTrainingForm).exists()).toBe(false)
    expect(other.wrapper.text()).toContain('无法在当前项目读取原训练配置')
    expect(getDatasetExportDetail).not.toHaveBeenCalled()
  })

  it('opens and populates the training wizard when trainingFrom is pushed on an already-mounted page', async () => {
    const anomalyBase = {
      ...baseModel,
      model_id: 'base-patchcore',
      model_name: 'patchcore-default',
      model_type: 'patchcore',
      model_scale: 'default',
      task_type: 'anomaly' as const,
    }
    const anomalyDataset = {
      ...dataset,
      dataset_export_id: 'anom-export-1',
      task_type: 'anomaly',
      format_id: 'amvision-anomaly-v1',
      manifest_object_key: 'datasets/anom-export-1/samples.json',
    } as DatasetExportSummary
    const anomalyTask = {
      ...trainingTask('anomaly-train-1'),
      task_type: 'anomaly' as const,
      model_type: 'patchcore',
      model_scale: 'default',
      state: 'succeeded',
      task_spec: {
        model_type: 'patchcore',
        model_scale: 'default',
        output_model_name: 'bottle-patchcore',
        max_epochs: 1,
        input_size: { width: 256, height: 256 },
        dataset_export_id: 'anom-export-1',
        dataset_export_manifest_key: 'datasets/anom-export-1/samples.json',
        extra_options: { batch_mode: 'auto', batch_target_memory_fraction: 0.65, requested_device: 'cpu' },
      },
    }
    vi.mocked(listPlatformBaseModels).mockResolvedValue([anomalyBase])
    vi.mocked(listTrainingParameterSchemas).mockResolvedValue({
      protocol_version: 1,
      items: [{
        task_type: 'anomaly',
        model_type: 'patchcore',
        schema_name: 'anomaly-patchcore',
        parameter_schema: {},
        default_parameters: {},
        numeric_fields: [],
        capabilities: {
          postprocess_mode: 'anomaly_threshold',
          supports_nms_threshold: false,
          distribution_loss_name: null,
          augmentation_families: [],
          best_metric_name: 'image_auroc',
          best_metric_direction: 'maximize',
        },
      }],
    })
    vi.mocked(getModelTrainingTaskDetail).mockResolvedValue(anomalyTask)
    vi.mocked(getDatasetExportDetail).mockResolvedValue(anomalyDataset)

    const app = setupPage()
    await app.router.push('/models?tab=training&task=anomaly')
    const { wrapper, router } = app.mountPage()
    await settlePage()
    expect(wrapper.findComponent(ModelTrainingForm).exists()).toBe(false)

    await router.push({ path: '/models', query: { tab: 'training', task: 'anomaly', trainingFrom: 'anomaly-train-1' } })
    await settlePage()

    const form = wrapper.getComponent(ModelTrainingForm)
    expect(form.props()).toMatchObject({
      outputModelName: 'bottle-patchcore',
      trainingSelectedModelSummary: anomalyBase,
      selectedTrainingDatasetExport: anomalyDataset,
      batchMode: 'auto',
      batchTargetMemoryFraction: 0.65,
      trainingDevice: 'cpu',
    })
  })
})

describe('ModelOperationsPage conversion flow', () => {
  it('copies the original source and supported conversion settings into a draft', async () => {
    const app = setupPage()
    app.session.currentUser!.scopes.push('models:write')
    vi.mocked(getModelConversionTaskDetail).mockResolvedValue({ ...conversionTask('past'), state: 'cancelled',
      target_formats: ['openvino-ir'], requested_target_formats: ['openvino-ir'], produced_formats: [],
      source_model_version_id: 'version-trained', runtime_profile_id: 'runtime-local',
      task_spec: { extra_options: { openvino_ir_precision: 'fp16', onnx_opset_version: 19 } },
    })
    await app.router.push('/models?tab=conversion&task=classification&conversionFrom=past')
    const { wrapper } = app.mountPage()
    await settlePage()
    const form = wrapper.getComponent(ModelConversionForm)
    expect(form.props()).toMatchObject({ conversionSourceModelVersionId: 'version-trained', conversionTarget: 'openvino-ir-fp16',
      conversionRuntimeProfileId: 'runtime-local', onnxOpsetVersion: 19 })
    expect(createModelConversionTask).not.toHaveBeenCalled()
    form.vm.$emit('cancel')
    await settlePage()
    expect(app.router.currentRoute.value.query.conversionFrom).toBeUndefined()
    expect(wrapper.findComponent(ModelConversionForm).exists()).toBe(false)
  })

  it('opens editable INT8 inputs when a failed draft has incomplete calibration settings', async () => {
    const app = setupPage()
    app.session.currentUser!.scopes.push('models:write')
    vi.mocked(getModelConversionTaskDetail).mockResolvedValue({
      ...conversionTask('past'), state: 'failed',
      target_formats: ['tensorrt-engine'], requested_target_formats: ['tensorrt-engine'], produced_formats: [],
      source_model_version_id: 'version-trained',
      task_spec: { extra_options: { tensorrt_engine_precision: 'int8' } },
    })
    await app.router.push('/models?tab=conversion&task=classification&conversionFrom=past')
    const { wrapper } = app.mountPage()
    await settlePage()
    expect(wrapper.getComponent(ModelConversionForm).props('tensorRtInt8')).toMatchObject({
      workspace_gib: 4,
      int8_calibration: { dataset_export_id: '', sample_count: 1 },
      int8_validation: { dataset_export_id: '', sample_count: 1 },
    })
    expect(createModelConversionTask).not.toHaveBeenCalled()
  })

  it('在训练、评估和转换间切换时保持异常检测类型', async () => {
    const app = setupPage()
    await app.router.push('/models?tab=training&task=anomaly')
    const { wrapper, router } = app.mountPage()
    await settlePage()
    await wrapper.get('[data-tab-id="evaluation"]').trigger('click')
    await settlePage()
    expect(router.currentRoute.value.query.evaluation).toBe('anomaly')
    expect(wrapper.getComponent(AdditionalEvaluationPanel).props('kind')).toBe('anomaly')
    expect(listDetectionEvaluations).not.toHaveBeenCalled()
    await wrapper.get('[data-tab-id="conversion"]').trigger('click')
    await settlePage()
    expect(router.currentRoute.value.query.task).toBe('anomaly')
  })

  it('loads project evaluations and keeps training actions out of the evaluation tab', async () => {
    const { wrapper } = await page()
    await settlePage()
    await wrapper.findAll('[role="tab"]').find(item => item.text().includes('评估'))!.trigger('click')
    await settlePage()
    expect(listDetectionEvaluations).toHaveBeenCalledWith('project-1', expect.any(AbortSignal))
    expect(wrapper.text()).toContain('暂无目标检测评估任务')
    const actions = wrapper.get('.model-ops-navigation__actions')
    expect(actions.text()).not.toContain('创建训练')
    expect(actions.text()).toContain('创建评估')
  })

  it.each(['version-trained', 'version-unavailable'])('only prefills the exact eligible classification version %s', async versionId => {
    const app = setupPage()
    app.session.currentUser!.scopes.push('datasets:read')
    vi.mocked(listDeploymentSourceModels).mockResolvedValue([{
      ...sourceModel,
      available_versions: [
        { ...sourceModel.available_versions[0]!, model_version_id: 'other-version', version_number: 1 },
        { ...sourceModel.available_versions[0]!, version_number: 2 },
      ],
    }])
    const datasetExport: DatasetExportSummary = {
      dataset_export_id: 'test-export', project_id: 'project-1', dataset_id: 'dataset-1',
      dataset_version_id: 'dataset-v1', format_id: 'imagenet-classification-v1', task_type: 'classification',
      status: 'completed', created_at: '2026-11-20T08:00:00Z', include_test_split: true, split_names: ['test'],
      sample_count: 3, category_names: ['ok', 'ng', 'rework'], metadata: {},
    }
    vi.mocked(listProjectDatasetExports).mockResolvedValue([
      { ...datasetExport, dataset_export_id: 'older-export', created_at: '2026-11-19T08:00:00Z' },
      datasetExport,
      { ...datasetExport, dataset_export_id: 'same-time-export' },
    ])
    vi.mocked(listDatasetVersionPage).mockResolvedValue({ items: [{
      dataset_version_id: 'dataset-v1', version_number: 2, display_name: '分类测试集', dataset_id: 'dataset-1',
      project_id: 'project-1', task_type: 'classification', created_at: null, sample_count: 3, category_count: 3,
      object_count: 0, split_counts: { test: 3 }, metadata: {},
    }], total: 1, offset: 0, limit: 100 })
    await app.router.push({ path: '/models', query: { tab: 'evaluation', evaluation: 'classification', evaluationFrom: versionId, datasetFrom: 'test-export' } })
    const { wrapper, router } = app.mountPage()
    await settlePage()
    const panel = wrapper.getComponent(AdditionalEvaluationPanel)
    expect(panel.get('h2').text()).toBe('创建评估')
    const [model, dataset] = panel.findAllComponents(SelectField)
    const available = versionId === 'version-trained'
    expect(model?.props('modelValue')).toBe(available ? versionId : '')
    expect(dataset?.props('modelValue')).toBe(available ? 'test-export' : '')
    const labels = dataset!.props('options').map(option => option.label)
    expect(labels.every(label => label.startsWith('分类测试集 · v2 · ImageNet · '))).toBe(true)
    expect(labels[0]).toContain('2026-11-19')
    expect(labels[1]).toMatch(/2026-11-20.* · #2$/)
    expect(labels[2]).toMatch(/2026-11-20.* · #1$/)
    if (!available) expect(panel.text()).toContain('训练输出的模型版本当前不可用')
    expect(createModelEvaluation).not.toHaveBeenCalled()
    expect(router.currentRoute.value.query).toEqual({ tab: 'evaluation', evaluation: 'classification' })
    await panel.findAll('button').find(button => button.text() === '取消')!.trigger('click')
    await settlePage()
    expect(panel.find('h2').exists()).toBe(false)
    expect(panel.findAll('button').some(button => button.text() === '创建评估')).toBe(false)
    expect(wrapper.find('.model-ops-navigation__actions').text()).toContain('创建评估')
  })

  it.each(['train', 'test'])('checks the export shortcut and clears it after cancellation (%s)', async split => {
    const app = setupPage()
    const row = { project_id: 'project-1', dataset_export_id: 'from-record', status: 'completed',
      task_type: 'classification', format_id: 'imagenet-classification-v1', manifest_object_key: 'input/manifest.json',
      category_names: ['ok', 'ng'], metadata: {}, sample_count: 2, split_names: [split] } as DatasetExportSummary
    vi.mocked(listProjectDatasetExports).mockResolvedValue([row])
    await app.router.push('/models?task=classification&datasetExport=from-record')
    const { wrapper, router } = app.mountPage()
    await settlePage()
    const form = wrapper.getComponent(ModelTrainingForm)
    expect(form.props('selectedTrainingDatasetExport')).toEqual(split === 'train' ? row : null)
    form.vm.$emit('cancel')
    await settlePage()
    expect(router.currentRoute.value.query).toEqual({ tab: 'training', task: 'classification' })
    expect(wrapper.findComponent(ModelTrainingForm).exists()).toBe(false)
  })

  it('keeps training inputs available when task history fails to load', async () => {
    vi.mocked(listModelTrainingTasks).mockRejectedValue(new Error('task history unavailable'))
    vi.mocked(listProjectDatasetExports).mockResolvedValue([{ dataset_export_id: 'export-1', task_type: 'detection', status: 'completed', metadata: {} }] as never)
    const { wrapper } = await page()
    await settlePage()
    await wrapper.findAll('button').find(item => item.text().includes('创建训练'))!.trigger('click')
    await settlePage()
    expect(wrapper.findComponent(ModelTrainingForm).props('trainingDatasetExportsCount')).toBe(1)
  })

  it('does not relabel old training records while a different task type is loading', async () => {
    vi.mocked(listModelTrainingTasks).mockImplementation((taskType) => taskType === 'detection'
      ? Promise.resolve([{ task_id: 'detection-task', state: 'succeeded', progress: {} }] as never)
      : new Promise(() => {}))
    vi.mocked(listProjectDatasetExports).mockImplementation((_projectId, taskType) => taskType === 'detection'
      ? Promise.resolve([{ dataset_export_id: 'export-old', metadata: {} }] as never)
      : new Promise(() => {}))
    const { wrapper } = await page()
    await settlePage()
    const tab = wrapper.findAll('[role="tab"]').find(item => item.text().includes('训练任务'))
    expect(tab).toBeDefined()
    await tab!.trigger('click')
    await settlePage()
    const list = wrapper.findComponent(TrainingTaskList)
    expect(list.props('trainingTasks')).toHaveLength(1)
    list.vm.$emit('change-task-type', 'classification')
    await vi.waitFor(() => expect(list.props('selectedTaskType')).toBe('classification'))
    expect(list.props('trainingTasks')).toHaveLength(0)
    expect(list.props('loading')).toBe(true)
    await wrapper.findAll('button').find(item => item.text().includes('创建训练'))!.trigger('click')
    await settlePage()
    expect(wrapper.findComponent(ModelTrainingForm).props('trainingDatasetExportsCount')).toBe(0)
  })

  it('submits the real trained version without a platform catalog entry, then clears it on project change', async () => {
    const { wrapper, projects } = await page()
    await openConversionWizard(wrapper)
    wrapper.findComponent(ModelConversionForm).vm.$emit('open-source-picker')
    await settlePage()
    wrapper.findComponent(ModelConversionSourcePickerDialog).vm.$emit('change-task-type', 'classification')
    await settlePage()
    const picker = wrapper.findComponent(ModelConversionSourcePickerDialog)
    expect(picker.text()).toContain('托盘分类')
    expect(picker.text()).toContain('3 个类别')
    expect(picker.text()).not.toContain('model-trained')
    expect(wrapper.findComponent(ModelConversionForm).props('selectedTaskType')).toBe('detection')
    await picker.findAll('button').find(button => button.text() === '取消')!.trigger('click')
    expect(wrapper.findComponent(ModelConversionForm).props('selectedTaskType')).toBe('detection')
    wrapper.findComponent(ModelConversionForm).vm.$emit('open-source-picker')
    await settlePage()
    const reopenedPicker = wrapper.findComponent(ModelConversionSourcePickerDialog)
    reopenedPicker.vm.$emit('change-task-type', 'classification')
    await settlePage()
    await reopenedPicker.findAll('button').find(button => button.text() === '使用所选版本')!.trigger('click')
    await settlePage()
    const form = wrapper.findComponent(ModelConversionForm)
    expect(form.text()).toContain('托盘分类')
    expect(form.text()).not.toContain('尚未选择基础模型')
    expect(form.find('button[type="submit"]').attributes('disabled')).toBeUndefined()
    await form.find('form').trigger('submit')
    await form.get('input[aria-label="CoreML"]').setValue()
    const configuration = form.get('.conversion-target-requirements')
    expect(configuration.get<HTMLInputElement>('input[value="ML Program"]').element.readOnly).toBe(true)
    expect(configuration.text()).toContain('没有可用于转换和校验的兼容环境')
    await configuration.findAll('button').find(button => button.text() === '查看要求')!.trigger('click')
    expect(configuration.text()).toContain('Apple 校验环境')
    expect(form.get('button[type="submit"]').attributes('disabled')).toBeDefined()
    await form.get('form').trigger('submit')
    expect(form.find('.conversion-parameters').exists()).toBe(false)
    expect(previewModelConversion).not.toHaveBeenCalled()
    await form.get('input[aria-label="ARM NPU"]').setValue()
    expect(form.get('.conversion-target-requirements').text()).toContain('厂商适配器')
    expect(form.get('button[type="submit"]').attributes('disabled')).toBeDefined()
    const openvino = form.findAll('label.conversion-target').find(item => item.text().includes('OpenVINO'))
    expect(openvino).toBeDefined()
    await openvino!.find('input').setValue()
    await form.find('form').trigger('submit')
    form.findComponent(SelectField).vm.$emit('update:modelValue', 'openvino-ir-fp16')
    await form.vm.$nextTick()
    await form.find('form').trigger('submit')
    expect(createModelConversionTask).not.toHaveBeenCalled()
    await settlePage()
    expect(previewModelConversion).toHaveBeenCalledWith(expect.objectContaining({ projectId: 'project-1', sourceModelVersionId: 'version-trained', target: 'openvino-ir-fp16' }), expect.any(AbortSignal))
    await form.find('form').trigger('submit')
    await settlePage()
    expect(createModelConversionTask).toHaveBeenCalledWith(expect.objectContaining({
      projectId: 'project-1', modelType: 'yolo11', sourceModelVersionId: 'version-trained', taskType: 'classification', target: 'openvino-ir-fp16',
    }), expect.stringMatching(/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/))
    projects.selectedProjectId = 'project-2'
    await settlePage()
    expect(form.find('button[type="submit"]').attributes('disabled')).toBeDefined()
    expect(form.text()).not.toContain('conversion-1')
    expect(listDeploymentSourceModels).toHaveBeenLastCalledWith('project-2', 'classification')
  })

  it('does not let an outdated preflight result authorize submission and permits retry', async () => {
    let finishFirst!: (value: Awaited<ReturnType<typeof previewModelConversion>>) => void
    vi.mocked(previewModelConversion).mockImplementationOnce(() => new Promise(resolve => { finishFirst = resolve }))
      .mockRejectedValueOnce(new Error('来源文件不可用'))
    const { wrapper } = await page()
    await openConversionWizard(wrapper)
    wrapper.findComponent(ModelConversionForm).vm.$emit('open-source-picker')
    await settlePage()
    wrapper.findComponent(ModelConversionSourcePickerDialog).vm.$emit('change-task-type', 'classification')
    await settlePage()
    const picker = wrapper.findComponent(ModelConversionSourcePickerDialog)
    await picker.findAll('button').find(button => button.text() === '使用所选版本')!.trigger('click')
    const form = wrapper.findComponent(ModelConversionForm)
    for (let i = 0; i < 3; i++) await form.find('form').trigger('submit')
    expect(form.find('button[type="submit"]').attributes('disabled')).toBeDefined()
    await form.findAll('button').find(button => button.text().includes('上一步'))!.trigger('click')
    await form.find('form').trigger('submit')
    await settlePage()
    finishFirst({ task_type: 'classification', source_model_version_id: 'version-trained', target_formats: ['onnx'], steps: [] })
    await settlePage()
    expect(form.text()).toContain('来源文件不可用')
    expect(form.find('button[type="submit"]').attributes('disabled')).toBeDefined()
    expect(createModelConversionTask).not.toHaveBeenCalled()
    await form.findAll('button').find(button => button.text().includes('重新检查'))!.trigger('click')
    await settlePage()
    expect(form.find('button[type="submit"]').attributes('disabled')).toBeUndefined()
    await form.findAll('button').find(button => button.text() === '取消')!.trigger('click')
    await settlePage()
    expect(wrapper.findComponent(ModelConversionForm).exists()).toBe(false)
    await openConversionWizard(wrapper)
    expect(wrapper.getComponent(ModelConversionForm).text()).not.toContain('检查结果')
  })

  it('does not submit a checkpoint-only reference or stale source after a task type change', async () => {
    const warmStart = { ...sourceModel, project_id: null, scope_kind: 'platform-base', model_id: 'pretrained', available_versions: [{
      ...sourceModel.available_versions[0], metadata: {}, labels_file_id: null, labels_storage_uri: null,
    }] }
    vi.mocked(listDeploymentSourceModels).mockResolvedValue([warmStart])
    const { wrapper } = await page()
    await openConversionWizard(wrapper)
    wrapper.findComponent(ModelConversionForm).vm.$emit('open-source-picker')
    await settlePage()
    expect(wrapper.findComponent(ModelConversionSourcePickerDialog).text()).toContain('暂无可转换')
    wrapper.findComponent(ModelConversionForm).vm.$emit('submit')
    await settlePage()
    expect(createModelConversionTask).not.toHaveBeenCalled()
  })

  it('shows an unavailable version with its reason and prevents selecting it', async () => {
    const missing = {
      ...sourceModel, task_type: 'detection',
      available_versions: [{ ...sourceModel.available_versions[0]!, checkpoint_state: 'missing' as const }],
    }
    vi.mocked(listDeploymentSourceModels).mockResolvedValue([missing])
    const { wrapper } = await page()
    await openConversionWizard(wrapper)
    wrapper.findComponent(ModelConversionForm).vm.$emit('open-source-picker')
    await settlePage()
    const picker = wrapper.findComponent(ModelConversionSourcePickerDialog)
    expect(picker.text()).toContain('托盘分类')
    expect(picker.text()).toContain('缺少 checkpoint')
    expect(picker.get('input[type="radio"]').attributes('disabled')).toBeDefined()
    expect(picker.findAll('button').find(button => button.text() === '使用所选版本')?.attributes('disabled')).toBeDefined()
  })

  it('blocks static export for AnomalyVFM in Conversion Step 2 and guides to Deployments', async () => {
    const anomalyVfmSource: DeploymentSourceModelSummary = {
      model_id: 'model-vfm-1',
      project_id: 'project-1',
      scope_kind: 'project',
      model_name: 'bottle-anomalyvfm',
      model_type: 'anomalyvfm',
      task_type: 'anomaly',
      model_scale: 'default',
      metadata: { display_name: 'AnomalyVFM 预筛' },
      version_count: 1,
      build_count: 0,
      available_versions: [{
        model_version_id: 'version-vfm-1',
        source_kind: 'training-output',
        file_ids: ['ckpt-vfm', 'meta-vfm'],
        metadata: { category_names: ['normal', 'anomaly'] },
        checkpoint_file_id: 'ckpt-vfm',
        checkpoint_storage_uri: 'projects/project-1/models/vfm/model_checkpoint.pt',
        checkpoint_state: 'present',
        labels_file_id: null,
        labels_storage_uri: null,
      }],
    }
    vi.mocked(listDeploymentSourceModels).mockImplementation(async (projectId, taskType) =>
      projectId === 'project-1' && taskType === 'anomaly' ? [anomalyVfmSource] : [],
    )
    const { wrapper } = await page()
    await openConversionWizard(wrapper)
    wrapper.findComponent(ModelConversionForm).vm.$emit('open-source-picker')
    await settlePage()
    wrapper.findComponent(ModelConversionSourcePickerDialog).vm.$emit('change-task-type', 'anomaly')
    await settlePage()
    const picker = wrapper.findComponent(ModelConversionSourcePickerDialog)
    await picker.findAll('button').find(button => button.text() === '使用所选版本')!.trigger('click')
    await settlePage()

    const form = wrapper.findComponent(ModelConversionForm)
    // Advance Step 1 -> Step 2 (Target selection)
    await form.find('form').trigger('submit')
    await settlePage()
    expect(form.find('[data-anomalyvfm-no-conversion]').exists()).toBe(true)
    expect(form.text()).toContain('AnomalyVFM 为零样本 PyTorch 视觉基础模型')
    expect(form.get('[data-anomalyvfm-no-conversion] a').attributes('href')).toBe('/deployments')
    expect(form.find('button[type="submit"]').attributes('disabled')).toBeDefined()
    expect(createModelConversionTask).not.toHaveBeenCalled()
  })

  it('allows selecting an anomaly model version with empty metadata in ModelConversionSourcePickerDialog', async () => {
    const anomalyEmptyMeta: DeploymentSourceModelSummary = {
      model_id: 'model-fre-empty-meta',
      project_id: 'project-1',
      scope_kind: 'project',
      model_name: 'bottle-fre',
      model_type: 'fre',
      task_type: 'anomaly',
      model_scale: 'default',
      metadata: { display_name: 'FRE 空元数据回归' },
      version_count: 1,
      build_count: 0,
      available_versions: [{
        model_version_id: 'version-fre-1',
        source_kind: 'training-output',
        file_ids: ['ckpt-fre'],
        metadata: {},
        checkpoint_file_id: 'ckpt-fre',
        checkpoint_storage_uri: 'projects/project-1/models/fre/model_checkpoint.pt',
        checkpoint_state: 'present',
        labels_file_id: null,
        labels_storage_uri: null,
      }],
    }
    vi.mocked(listDeploymentSourceModels).mockImplementation(async (projectId, taskType) =>
      projectId === 'project-1' && taskType === 'anomaly' ? [anomalyEmptyMeta] : [],
    )
    const { wrapper } = await page()
    await openConversionWizard(wrapper)
    wrapper.findComponent(ModelConversionForm).vm.$emit('open-source-picker')
    await settlePage()
    wrapper.findComponent(ModelConversionSourcePickerDialog).vm.$emit('change-task-type', 'anomaly')
    await settlePage()
    const picker = wrapper.findComponent(ModelConversionSourcePickerDialog)
    expect(picker.get('input[type="radio"]').attributes('disabled')).toBeUndefined()
    const useButton = picker.findAll('button').find(button => button.text() === '使用所选版本')
    expect(useButton?.attributes('disabled')).toBeUndefined()
    await useButton!.trigger('click')
    await settlePage()
    expect(wrapper.findComponent(ModelConversionSourcePickerDialog).exists()).toBe(false)
    expect(wrapper.findComponent(ModelConversionForm).text()).toContain('FRE 空元数据回归')
  })
})
