import { flushPromises, shallowMount } from '@vue/test-utils'
import { ref } from 'vue'
import { describe, expect, it, vi } from 'vitest'

vi.mock('vue-i18n', async (importOriginal) => ({
  ...await importOriginal<typeof import('vue-i18n')>(),
  useI18n: () => ({ t: (key: string) => key, locale: ref('zh-CN') }),
}))
import ModelTrainingForm from './ModelTrainingForm.vue'
import { ApiError } from '@/shared/api/error'
import { getDatasetWorkspace } from '@/modules/datasets/services/dataset-workspace.service'

vi.mock('@/modules/datasets/services/dataset-workspace.service', async importOriginal => ({
  ...await importOriginal<typeof import('@/modules/datasets/services/dataset-workspace.service')>(),
  getDatasetWorkspace: vi.fn(),
}))

function mountWizard() {
  return shallowMount(ModelTrainingForm, {
    global: { stubs: { TrainingPreflightResults: false, WizardFooter: false } },
    props: {
      selectedTaskType: 'detection', loading: false, trainingDatasetExportsCount: 0,
      trainingSelectedModelSummary: null, selectedTrainingDatasetExport: null,
      trainingDeviceOptions: [], outputModelName: '', maxEpochs: 100, batchMode: 'auto',
      batchSize: 4, batchTargetMemoryFraction: 0.6, batchRecoverOnOom: true,
      batchMaxOomRetries: 3, trainingDevice: '', evaluationInterval: 1, ampMode: 'auto',
      ampDtype: 'auto', checkpointInterval: 5, inputWidth: 640, inputHeight: 640,
      trainingDisplayName: '', warmStartModelVersionId: '', trainingTaskSupportsWarmStart: true,
      trainingModelParameterFields: [], trainingAugmentationParameterFields: [],
      trainingAugmentationEnabled: true, trainingSupportsAugmentationToggle: false,
      trainingModelParameterValues: {}, trainingModelParameterSectionTitle: '', batchModeOptions: [],
      ampModeOptions: [], ampDtypeOptions: [], canWriteTasks: true, trainingSubmitting: false,
      lastTrainingSubmission: null,
    },
  })
}

describe('training wizard', () => {
  it('chooses initialization through the picker and treats an existing output as a separate selection', async () => {
    const wrapper = mountWizard()
    const base = { model_id: 'base', model_name: 'YOLO11', model_type: 'yolo11', model_scale: 's' }
    const target = { ...base, model_id: 'project', model_name: 'existing', scope_kind: 'project' }
    await wrapper.setProps({ baseCatalog: [base as never], projectModels: [target as never], outputModelName: 'existing', outputModelNameTaken: true })
    expect(wrapper.findAll('select-field-stub')).toHaveLength(1)
    expect(wrapper.text()).toContain('已有同名模型')
    await wrapper.get('.training-selection-strip button-stub').trigger('click')
    expect(wrapper.emitted('open-base-model-picker')).toHaveLength(1)
    wrapper.getComponent({ name: 'SelectField' }).vm.$emit('update:modelValue', target.model_id)
    await wrapper.vm.$nextTick()
    expect(wrapper.emitted('update:outputModelName')).toEqual([['existing']])
    expect(wrapper.text()).toContain('在所选模型下登记新版本')
    await wrapper.get('form').trigger('submit')
    expect(wrapper.text()).toContain('请填写输出模型名称并选择模型')
    await wrapper.setProps({ trainingSelectedModelSummary: { ...base, model_scale: 'm' } as never })
    await wrapper.get('form').trigger('submit')
    expect(wrapper.text()).toContain('选择与输出模型匹配的系列和规格')
    expect(wrapper.text()).not.toContain('modelOps.trainingDatasetExportEmptyTitle')
    await wrapper.setProps({ trainingSelectedModelSummary: base as never })
    await wrapper.get('form').trigger('submit')
    expect(wrapper.text()).toContain('modelOps.trainingDatasetExportEmptyTitle')
  })

  it('uses the selected dataset name and ignores an outdated workspace response', async () => {
    let finishOld!: (value: Awaited<ReturnType<typeof getDatasetWorkspace>>) => void
    vi.mocked(getDatasetWorkspace).mockImplementationOnce(() => new Promise(resolve => { finishOld = resolve }))
      .mockResolvedValueOnce({ dataset_id: 'dataset-b', dataset_version_id: 'version-b', version_number: 2, dataset: { display_name: '目标数据集' } } as never)
    const wrapper = mountWizard()
    await wrapper.setProps({ outputModelName: 'test', trainingSelectedModelSummary: { model_name: 'yolo' } as never,
      selectedTrainingDatasetExport: { dataset_export_id: 'a', dataset_id: 'dataset-a', dataset_version_id: 'version-a', category_names: [], metadata: {} } as never })
    await wrapper.find('form').trigger('submit')
    await wrapper.setProps({ selectedTrainingDatasetExport: { dataset_export_id: 'b', dataset_id: 'dataset-b', dataset_version_id: 'version-b', category_names: [], metadata: {} } as never })
    await flushPromises()
    finishOld({ dataset_id: 'dataset-a', dataset_version_id: 'version-a', version_number: 1, dataset: { display_name: '过期数据集' } } as never)
    await flushPromises()
    expect(wrapper.text()).toContain('目标数据集 · v2')
    expect(wrapper.text()).not.toContain('过期数据集')
  })

  it('keeps the export usable when its source name fails to load and permits retry', async () => {
    vi.mocked(getDatasetWorkspace).mockRejectedValueOnce(new Error('offline')).mockResolvedValueOnce({
      dataset_id: 'dataset-a', dataset_version_id: 'version-a', version_number: 3, dataset: { display_name: '恢复后的名称' },
    } as never)
    const wrapper = mountWizard()
    await wrapper.setProps({ outputModelName: 'test', trainingSelectedModelSummary: { model_name: 'yolo' } as never,
      selectedTrainingDatasetExport: { dataset_export_id: 'a', dataset_id: 'dataset-a', dataset_version_id: 'version-a', category_names: [], metadata: {} } as never })
    await wrapper.find('form').trigger('submit')
    await flushPromises()
    expect(wrapper.text()).toContain('来源名称暂不可用')
    await wrapper.find('.training-retry').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('恢复后的名称 · v3')
    expect(wrapper.text()).not.toContain('来源名称暂不可用')
  })
  it('shows the selected export split counts without substituting the source dataset totals', async () => {
    const wrapper = mountWizard()
    await wrapper.setProps({ outputModelName: 'test', trainingSelectedModelSummary: { model_name: 'yolo' } as never,
      selectedTrainingDatasetExport: { dataset_export_id: 'e1', category_names: [], split_names: ['train', 'val'], metadata: { split_counts: { train: 20, val: 5 } } } as never })
    await wrapper.find('form').trigger('submit')
    const splits = wrapper.find('.training-splits')
    expect(splits.text()).toContain('训练集 (train)20')
    expect(splits.text()).toContain('验证集 (val)5')
    expect(splits.text()).toContain('测试集 (test)未包含')
    await wrapper.setProps({ selectedTrainingDatasetExport: { dataset_export_id: 'e2', category_names: [], split_names: ['train'], metadata: {} } as never })
    expect(splits.text()).toContain('训练集 (train)—')
  })

  it('keeps incompatible exports on the data step and allows advancing after correction', async () => {
    const wrapper = mountWizard()
    await wrapper.setProps({ outputModelName: 'test', trainingSelectedModelSummary: { model_name: 'yolo' } as never,
      selectedTrainingDatasetExport: { dataset_export_id: 'e1', category_names: [], split_names: [], metadata: {} } as never,
      selectionError: '数据格式不支持' })
    await wrapper.find('form').trigger('submit')
    expect(wrapper.text()).toContain('数据格式不支持')
    await wrapper.find('form').trigger('submit')
    expect(wrapper.text()).not.toContain('初始化方式')
    await wrapper.setProps({ selectionError: null })
    await wrapper.find('form').trigger('submit')
    expect(wrapper.text()).toContain('初始化方式')
  })
  it('checks model and data before advancing and submits only after review', async () => {
    const wrapper = mountWizard()
    await wrapper.find('form').trigger('submit')
    expect(wrapper.text()).toContain('请填写输出模型名称并选择模型')
    expect(wrapper.emitted('submit')).toBeUndefined()
    await wrapper.setProps({ outputModelName: 'test', trainingSelectedModelSummary: { model_name: 'yolo', model_id: 'm', model_type: 'yolo', model_scale: 's' } as never })
    await wrapper.find('form').trigger('submit')
    expect(wrapper.text()).toContain('modelOps.trainingDatasetExportEmptyTitle')
    const open = wrapper.get('.training-selection-strip button-stub')
    expect(open.attributes('disabled')).not.toBe('true')
    await open.trigger('click')
    expect(wrapper.emitted('open-training-dataset-export-picker')).toHaveLength(1)
    await wrapper.find('form').trigger('submit')
    expect(wrapper.text()).toContain('请选择训练数据集')
    await wrapper.setProps({ selectedTrainingDatasetExport: { dataset_export_id: 'e1', category_names: [], task_type: 'detection', format_id: 'yolo' } as never })
    await wrapper.find('form').trigger('submit')
    expect(wrapper.text()).toContain('初始化方式')
    expect(wrapper.text()).toContain('已取消的任务不能恢复')
    await wrapper.find('form').trigger('submit')
    expect(wrapper.text()).toContain('基础参数')
    expect(wrapper.text()).toContain('批次与精度')
    expect(wrapper.text()).toContain('保存设置')
    await wrapper.find('form').trigger('submit')
    expect(wrapper.text()).toContain('检查训练配置')
    expect(wrapper.text()).toContain('e1')
    expect(wrapper.emitted('submit')).toBeUndefined()
    await wrapper.find('form').trigger('submit')
    expect(wrapper.emitted('submit')).toHaveLength(1)
  })

  it('does not switch to weight initialization until a weight is selected', async () => {
    const wrapper = mountWizard()
    await wrapper.setProps({ outputModelName: 'test', trainingSelectedModelSummary: { model_name: 'yolo' } as never, selectedTrainingDatasetExport: { dataset_export_id: 'e1', category_names: [] } as never })
    await wrapper.find('form').trigger('submit')
    await wrapper.find('form').trigger('submit')
    const radio = wrapper.find('input[aria-label="使用权重初始化"]')
    await radio.trigger('click')
    expect(wrapper.emitted('open-training-weight-picker')).toHaveLength(1)
    expect((radio.element as HTMLInputElement).checked).toBe(false)
  })

  it('does not advance from invalid training parameters', async () => {
    const wrapper = mountWizard()
    await wrapper.setProps({ outputModelName: 'test', trainingSelectedModelSummary: { model_name: 'yolo' } as never,
      selectedTrainingDatasetExport: { dataset_export_id: 'e1', category_names: [] } as never })
    for (let i = 0; i < 3; i++) await wrapper.find('form').trigger('submit')
    await wrapper.setProps({ configurationError: '学习率超出范围' })
    await wrapper.find('form').trigger('submit')
    expect(wrapper.text()).toContain('学习率超出范围')
    expect(wrapper.text()).not.toContain('检查训练配置')
    await wrapper.setProps({ configurationError: null })
    await wrapper.find('form').trigger('submit')
    expect(wrapper.text()).toContain('检查训练配置')
  })

  it('blocks submission after a failed preflight and enables it after retry', async () => {
    const previewTraining = vi.fn().mockRejectedValueOnce(new Error('导出文件不存在')).mockResolvedValueOnce({})
    const wrapper = mountWizard()
    await wrapper.setProps({ previewTraining, outputModelName: 'test',
      trainingSelectedModelSummary: { model_name: 'yolo' } as never,
      selectedTrainingDatasetExport: { dataset_export_id: 'e1', category_names: [] } as never })
    for (let i = 0; i < 4; i++) await wrapper.find('form').trigger('submit')
    await flushPromises()
    expect(wrapper.text()).toContain('导出文件不存在')
    await wrapper.find('form').trigger('submit')
    expect(wrapper.emitted('submit')).toBeUndefined()
    await wrapper.get('.training-preflight__notice button-stub').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('检查通过')
    await wrapper.find('form').trigger('submit')
    expect(wrapper.emitted('submit')).toHaveLength(1)
  })

  it('shows independent failed checks, keeps the draft and takes the user to the affected step', async () => {
    const previewTraining = vi.fn().mockRejectedValue(new ApiError(400, {
      message: '导出无效',
      details: { checks: [
        { check: 'dataset_export', status: 'failed', missing_files: ['annotations/instances_val.json'] },
        { check: 'initialization', status: 'failed', message: '初始化权重文件摘要与登记值不一致' },
        { check: 'environment', status: 'deferred' },
        { check: 'output_model', status: 'passed' },
      ] },
    }))
    const wrapper = mountWizard()
    await wrapper.setProps({ previewTraining, outputModelName: 'retained-output', warmStartModelVersionId: 'warm-a',
      trainingSelectedModelSummary: { model_name: 'yolo', model_id: 'yolo' } as never,
      selectedTrainingDatasetExport: { dataset_export_id: 'e1', category_names: [] } as never })
    for (let i = 0; i < 4; i++) await wrapper.find('form').trigger('submit')
    await flushPromises()
    expect(wrapper.get('[role="alert"]').text()).toContain('2 项检查未通过')
    expect(wrapper.get('details.training-preflight__files').text()).toContain('annotations/instances_val.json')
    expect(wrapper.get('.training-preflight').text()).toContain('由 Worker 确认')
    expect(wrapper.get('button-stub[type="submit"]').attributes('disabled')).toBe('true')
    await wrapper.find('form').trigger('submit')
    expect(wrapper.emitted('submit')).toBeUndefined()
    await wrapper.get('.training-preflight button-stub[aria-label="返回初始化"]').trigger('click')
    expect(wrapper.text()).toContain('初始化方式')
    expect(wrapper.props('outputModelName')).toBe('retained-output')
  })

  it('shows clean anomaly initialization, hoists SuperSimpleNet training_mode, and hides YOLO-only sections', async () => {
    const wrapper = mountWizard()
    await wrapper.setProps({
      selectedTaskType: 'anomaly',
      outputModelName: 'bottle-ssn',
      trainingTaskSupportsWarmStart: false,
      trainingSelectedModelSummary: {
        model_id: 'base-ssn',
        model_name: 'SuperSimpleNet',
        model_type: 'supersimplenet',
        model_scale: 'default',
      } as never,
      selectedTrainingDatasetExport: {
        dataset_export_id: 'exp-anom-1',
        category_names: ['normal', 'anomaly'],
        task_type: 'anomaly',
        format_id: 'mvtec-anomaly-v1',
        split_names: ['train', 'test'],
        metadata: { split_counts: { train: 50, test: 20 } },
      } as never,
      trainingModelParameterFields: [
        { key: 'training_mode', label: '训练模式', inputKind: 'select', options: [{ value: 'unsupervised', label: '无监督' }, { value: 'supervised', label: '监督' }] },
        { key: 'tiling_enabled', label: '启用滑窗切片', inputKind: 'select', options: [{ value: 'false', label: '关闭' }, { value: 'true', label: '开启' }] },
        { key: 'normal_quantile', label: '正常分位数', inputKind: 'number' },
        { key: 'tiling_tile_width', label: '切片宽度', inputKind: 'number' },
      ] as never,
      trainingModelParameterValues: {
        training_mode: 'unsupervised',
        tiling_enabled: 'false',
        tiling_tile_width: '512',
      },
      batchSize: 8,
    })
    // Step 1 -> Step 2 -> Step 3 (Initialization)
    await wrapper.find('form').trigger('submit')
    await wrapper.find('form').trigger('submit')
    expect(wrapper.find('[data-anomaly-init-card]').exists()).toBe(true)
    expect(wrapper.text()).toContain('本地预置预训练骨干初始化')
    expect(wrapper.text()).not.toContain('使用随机初始化的模型权重')
    expect(wrapper.text()).not.toContain('恢复中断任务')

    // Step 4 (Parameters): SuperSimpleNet supports GPU-fraction AutoBatch while hiding AMP & Save settings
    await wrapper.find('form').trigger('submit')
    expect(wrapper.find('[data-anomaly-basic-training-mode]').exists()).toBe(true)
    expect(wrapper.text()).toContain('批次大小')
    expect(wrapper.text()).toContain('modelOps.fields.batchTargetMemoryFraction')
    expect(wrapper.text()).not.toContain('modelOps.fields.ampMode')
    expect(wrapper.text()).not.toContain('保存设置')
    expect(wrapper.text()).toContain('高级参数（验证标定、滑窗切片与模型参数）')
    expect(wrapper.text()).not.toContain('切片宽度')
    expect(wrapper.find('[data-anomaly-input-mode]').exists()).toBe(true)
    expect(wrapper.find('[data-anomaly-size-preset]').exists()).toBe(true)
    expect(wrapper.find('[data-anomaly-overlap]').exists()).toBe(false)
    await wrapper.setProps({
      trainingModelParameterValues: { tiling_enabled: 'true', tiling_tile_width: '512', tiling_tile_height: '512' },
    })
    expect(wrapper.get('[data-anomaly-overlap]').text()).toContain('512 × 512 · 步长 256 × 256')

    // Step 5 (Review)
    await wrapper.find('form').trigger('submit')
    expect(wrapper.text()).toContain('本地预置骨干')
    expect(wrapper.text()).toContain('AutoBatch · 60%')
    expect(wrapper.text()).not.toContain('AMP')
    expect(wrapper.text()).not.toContain('验证间隔')
    expect(wrapper.get('.training-preflight').text()).toContain('本地预置骨干')
    expect(wrapper.get('.training-preflight').text()).not.toContain('从头训练')
  })

  it('locks EfficientAD batch size to fixed 1 inside the batch section', async () => {
    const wrapper = mountWizard()
    await wrapper.setProps({
      selectedTaskType: 'anomaly',
      outputModelName: 'bottle-ead',
      trainingModelParameterValues: { resize_mode: 'antialias' },
      trainingTaskSupportsWarmStart: false,
      trainingSelectedModelSummary: {
        model_id: 'base-ead',
        model_name: 'EfficientAD',
        model_type: 'efficient-ad',
        model_scale: 'small',
      } as never,
      selectedTrainingDatasetExport: {
        dataset_export_id: 'exp-anom-1',
        category_names: ['normal', 'anomaly'],
        task_type: 'anomaly',
        format_id: 'mvtec-anomaly-v1',
        split_names: ['train', 'test'],
        metadata: { split_counts: { train: 50, test: 20 } },
      } as never,
    })
    for (let i = 0; i < 3; i++) await wrapper.find('form').trigger('submit')
    expect(wrapper.find('[data-anomaly-efficientad-fixed-batch]').exists()).toBe(true)
    expect(wrapper.text()).not.toContain('modelOps.fields.batchTargetMemoryFraction')
    await wrapper.find('form').trigger('submit')
    expect(wrapper.get('.training-review').text()).toContain('浮点抗锯齿')
  })

  it.each(['dinomaly', 'inp-former'])('exposes only supported precision choices for %s', async modelType => {
    const wrapper = mountWizard()
    await wrapper.setProps({
      selectedTaskType: 'anomaly', outputModelName: 'test', trainingTaskSupportsWarmStart: false,
      trainingSelectedModelSummary: {
        model_id: 'base', model_name: modelType, model_type: modelType, model_scale: 'small',
      } as never,
      selectedTrainingDatasetExport: {
        dataset_export_id: 'export', task_type: 'anomaly', format_id: 'mvtec-anomaly-v1',
        category_names: ['normal', 'anomaly'], split_names: ['train', 'test'],
        metadata: { split_counts: { train: 50, test: 20 } },
      } as never,
      trainingDevice: 'cuda:0', ampMode: 'enabled', ampDtype: 'fp16',
      trainingModelParameterFields: [{
        key: 'checkpoint_selection', label: '保存权重', inputKind: 'select',
        options: [{ value: 'last', label: '最后一轮' }, { value: 'pixel_f1', label: '最佳像素 F1' }],
      }] as never,
      trainingModelParameterValues: { checkpoint_selection: 'pixel_f1' },
    })
    for (let i = 0; i < 3; i++) await wrapper.find('form').trigger('submit')
    const picker = () => wrapper.get('[data-anomaly-precision]').getComponent({ name: 'SelectField' })
    expect(picker().props('modelValue')).toBe('auto')
    expect(picker().props('options')).toHaveLength(3)
    picker().vm.$emit('update:modelValue', 'enabled')
    expect(wrapper.emitted('update:ampDtype')?.at(-1)).toEqual(['bf16'])
    picker().vm.$emit('update:modelValue', 'disabled')
    expect(wrapper.emitted('update:ampMode')?.at(-1)).toEqual(['disabled'])
    expect(wrapper.emitted('update:ampDtype')?.at(-1)).toEqual(['auto'])
    await wrapper.setProps({ trainingDevice: 'cpu' })
    expect(picker().props('options')).toHaveLength(2)
    expect(wrapper.get('[data-checkpoint-selection]').getComponent({ name: 'SelectField' }).props('modelValue')).toBe('pixel_f1')
    await wrapper.find('form').trigger('submit')
    expect(wrapper.text()).toContain('独立的 val 验证集')
  })

  it('locks AnomalyVFM epochs to 1, hoists calibration_mode, keeps AutoBatch, and warns on CPU without blocking', async () => {
    const wrapper = mountWizard()
    await wrapper.setProps({
      selectedTaskType: 'anomaly',
      outputModelName: 'bottle-vfm',
      trainingTaskSupportsWarmStart: false,
      trainingDevice: 'cpu',
      trainingDeviceOptions: [
        { label: '自动选择', value: '' },
        { label: 'cpu', value: 'cpu' },
        { label: 'cuda:0', value: 'cuda:0' },
      ],
      trainingSelectedModelSummary: {
        model_id: 'base-vfm',
        model_name: 'anomalyvfm-default',
        model_type: 'anomalyvfm',
        model_scale: 'default',
      } as never,
      selectedTrainingDatasetExport: {
        dataset_export_id: 'exp-anom-1',
        category_names: ['normal', 'anomaly'],
        task_type: 'anomaly',
        format_id: 'mvtec-anomaly-v1',
        split_names: ['train', 'test'],
        metadata: { split_counts: { train: 50, test: 20 } },
      } as never,
      trainingModelParameterFields: [
        { key: 'calibration_mode', label: '标定方式', inputKind: 'select', valueKind: 'string', options: [{ value: 'dataset', label: '按数据集单遍标定' }, { value: 'sigmoid_default', label: '原生 Sigmoid 默认标尺' }] },
        { key: 'precision', label: '推理计算精度', inputKind: 'select', valueKind: 'string', options: [{ value: 'float32', label: 'FP32' }, { value: 'float16', label: 'FP16' }] },
      ] as never,
      trainingModelParameterValues: {
        calibration_mode: 'sigmoid_default',
        precision: 'float32',
      },
      inputWidth: 768,
      inputHeight: 768,
    })
    for (let i = 0; i < 3; i++) await wrapper.find('form').trigger('submit')
    expect(wrapper.find('[data-anomaly-basic-calibration-mode]').exists()).toBe(true)
    expect(wrapper.find('[data-anomalyvfm-cpu-hint]').exists()).toBe(true)
    expect(wrapper.text()).toContain('零样本单遍标定，不训练权重')
    expect(wrapper.text()).toContain('modelOps.fields.batchTargetMemoryFraction')
    const widthInput = wrapper.get('input[aria-label="modelOps.fields.inputWidth"]')
    expect(widthInput.attributes('step')).toBe('16')

    // Step 5 review still accessible (CPU hint is non-blocking)
    await wrapper.find('form').trigger('submit')
    expect(wrapper.text()).toContain('原生 Sigmoid 默认标尺')
  })

  it('uses step=16 for FoundAD dinov3-base and step=14 for INP-Former', async () => {
    const wrapper = mountWizard()
    await wrapper.setProps({
      selectedTaskType: 'anomaly',
      outputModelName: 'bottle-foundad',
      trainingTaskSupportsWarmStart: false,
      trainingSelectedModelSummary: {
        model_id: 'base-foundad-v3',
        model_name: 'foundad-dinov3-base',
        model_type: 'foundad',
        model_scale: 'dinov3-base',
      } as never,
      selectedTrainingDatasetExport: {
        dataset_export_id: 'exp-anom-1',
        category_names: ['normal', 'anomaly'],
        task_type: 'anomaly',
        format_id: 'mvtec-anomaly-v1',
        split_names: ['train', 'test'],
        metadata: { split_counts: { train: 4, test: 20 } },
      } as never,
      inputWidth: 512,
      inputHeight: 512,
    })
    for (let i = 0; i < 3; i++) await wrapper.find('form').trigger('submit')
    expect(wrapper.get('input[aria-label="modelOps.fields.inputWidth"]').attributes('step')).toBe('16')
    expect(wrapper.text()).toContain('FoundAD (DINOv3-Base)')

    await wrapper.setProps({
      trainingSelectedModelSummary: {
        model_id: 'base-inp-s',
        model_name: 'inp-former-small',
        model_type: 'inp-former',
        model_scale: 'small',
      } as never,
      inputWidth: 392,
      inputHeight: 392,
    })
    expect(wrapper.get('input[aria-label="modelOps.fields.inputWidth"]').attributes('step')).toBe('14')
    expect(wrapper.text()).toContain('INP-Former')
  })
})
