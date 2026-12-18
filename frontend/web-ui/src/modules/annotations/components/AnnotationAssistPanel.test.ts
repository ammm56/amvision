import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'
import { i18n } from '@/platform/i18n'
import AnnotationAssistPanel from './AnnotationAssistPanel.vue'

const job = {
  id: 'j1',
  project_id: 'p1',
  name: 'Seg Job',
  task_type: 'segmentation' as const,
  state: 'available',
  revision: 2,
  rules_revision: 1,
  rules: {
    categories: [{ id: 0, name: '缺陷', color: '#3385ff', enabled: true, description: '' }],
    keypoint_names: [],
    skeleton: [],
    instructions: '',
  },
  source: { kind: 'image_batch' },
  counts: { unannotated: 1, annotated: 0, skipped: 0 },
  updated_at: '',
}

const sample = {
  id: 's1',
  ordinal: 0,
  file_name: 'a.png',
  width: 64,
  height: 64,
  image_digest: 'd1',
  revision: 1,
  status: 'unannotated',
  annotation_source: 'none' as const,
  draft: { objects: [], disposition: 'normal' as const, reason: '', is_anomalous: null },
}

describe('AnnotationAssistPanel', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
  })

  it('supports deployment quick predict, SAM3 interactive assist + preset import, and emits clean events', async () => {
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/', component: { template: '<div />' } },
        { path: '/workflows/apps', component: { template: '<div />' } },
      ],
    })
    await router.push('/')
    await router.isReady()

    const preset = {
      preset_id: 'sam3-interactive-assist',
      name: 'SAM3 交互辅助分割',
      description: '点击或框选生成实例轮廓',
      mode: 'interactive',
      task_types: ['segmentation' as const],
      application_id: 'preset-sam3-interactive',
      template_id: 'sam3-interactive-assist',
      template_version: '1.0.0',
      imported: false,
      published: false,
      runtime_ready: false,
      workflow_runtime_id: null,
    }

    const wrapper = mount(AnnotationAssistPanel, {
      global: { plugins: [router, i18n] },
      slots: { locate: '<div data-qa="localization-controls">本地运行实例</div>' },
      props: {
        job,
        sample,
        readOnly: false,
        quickSources: [
          {
            deployment_instance_id: 'dep-stopped',
            name: '未启动模型',
            revision: 'r0',
            ready: false,
            sync_ready: false,
            async_ready: false,
            available_modes: [],
            device: 'cpu',
            runtime_state: 'stopped',
          },
          {
            deployment_instance_id: 'dep-1',
            name: '质检模型 v1',
            revision: 'r1',
            ready: true,
            sync_ready: true,
            async_ready: false,
            available_modes: ['sync'],
            device: 'GPU0',
            runtime_state: 'running',
          },
        ],
        quickBusy: false,
        interactiveSupported: true,
        interactivePresets: [preset],
        assistSources: [
          {
            kind: 'workflow-app',
            workflow_runtime_id: 'wf-1',
            application_id: 'app-1',
            name: 'SAM3 点选分割',
            workflow_app_version_id: 'v1',
            display_version: 'v1',
            revision_id: 'rev-1',
            generation: 1,
            worker_epoch: '1',
            runtime_state: 'running',
            model_sessions: [
              {
                loader_node_id: 'load_sam3',
                model_family: 'sam3',
                model_asset_id: 'sam3/default',
                device: 'cpu',
                precision: 'fp32',
                state: 'ready',
              },
            ],
            image_inputs: [{ binding_id: 'image', label: '图像', payload_type_id: 'image.v1', required: true }],
            text_inputs: [],
            prompt_inputs: [{ binding_id: 'prompts', label: '提示', payload_type_id: 'prompts.v1', required: true }],
            outputs: [{ binding_id: 'regions', label: '分割结果', payload_type_id: 'regions.v1' }],
            ready: true,
            revision: 'a'.repeat(64),
          },
        ],
        selectedAssistRuntimeId: 'wf-1',
        assistMode: 'point',
        assistBusy: false,
        assistError: '',
        assistPoints: [{ x: 10, y: 12, label: 'positive' }],
        assistBox: null,
        previewObjects: [
          {
            id: 'tmp-1',
            category_id: 0,
            bbox: [2, 2, 20, 20],
            polygons: [[2, 2, 22, 2, 22, 22]],
            rle: null,
            keypoints: [],
            rotation: 0,
          },
        ],
        previewScores: [null],
        previewWarnings: [],
        canRunAutoLabel: true,
      },
    })

    const text = wrapper.text()
    expect(text).toContain('未提供分数')
    expect(text).toContain('sam3 · cpu / fp32')
    expect(text).toContain('SAM3 交互辅助分割')
    expect(text).not.toContain('一键预测并写入画布')

    const importBtn = wrapper.find('button[aria-label*="一键导入预设"]')
    expect(importBtn.exists()).toBe(true)
    expect(importBtn.attributes('title')).toContain('自动发布默认版本 v1')
    await importBtn.trigger('click')
    expect(wrapper.emitted('importPreset')).toEqual([[preset]])

    await wrapper.findAll('button').find(b => b.text().includes('采纳到草稿'))!.trigger('click')
    expect(wrapper.emitted('acceptPreview')).toBeTruthy()

    await wrapper.get('button[aria-label="返回辅助方式"]').trigger('click')
    expect(wrapper.emitted('changeMethod')).toEqual([[]])
    expect(wrapper.text()).not.toContain('采纳到草稿')
    await wrapper.get('button[data-method="quick"]').trigger('click')
    // 默认优先选中就绪的同步部署，且下拉包含全部兼容部署（含未启动）
    expect(wrapper.text()).toContain('质检模型 v1 (同步 · GPU0)')
    await wrapper.findAll('button').find(b => b.text().includes('一键预测并写入画布'))!.trigger('click')
    expect(wrapper.emitted('quickPredict')).toEqual([['dep-1']])

    await wrapper.setProps({
      job: { ...job, task_type: 'detection' },
      assistMode: 'off',
      locateSupported: true,
      locateReady: true,
      candidateKind: 'locate',
    })
    await wrapper.get('button[aria-label="返回辅助方式"]').trigger('click')
    await wrapper.get('button[data-method="locate"]').trigger('click')
    expect(wrapper.find('[data-qa="localization-controls"]').exists()).toBe(true)
    expect(wrapper.text()).toContain('候选框 1')
    expect(wrapper.text()).toContain('20 × 20 px')
    expect(wrapper.text()).not.toContain('未提供分数')
    await wrapper.findAll('button').find(b => b.text().includes('放弃'))!.trigger('click')
    expect(wrapper.emitted('cancelPreview')).toEqual([[]])
    await wrapper.setProps({ previewObjects: [] })
    expect(wrapper.find('.ann-assist-preview-card').exists()).toBe(false)

    const pipeline = { ...preset, mode: 'auto', preset_id: 'locateanything-sam3-pipeline', name: 'LocateAnything + SAM3 定位分割串联' }
    await wrapper.setProps({
      job,
      interactivePresets: [preset, pipeline],
      previewObjects: [{
        id: 'mask', category_id: 0, bbox: [2, 2, 20, 20],
        polygons: [[2, 2, 22, 2, 22, 22]], holes: [[5, 5, 7, 5, 7, 7]],
        rle: null, keypoints: [], rotation: 0,
      }],
    })
    expect(wrapper.text()).toContain('文本定位与分割')
    expect(wrapper.text()).toContain(pipeline.name)
    expect(wrapper.text()).toContain('候选轮廓 1')
    expect(wrapper.text()).toContain('外轮廓 1 · 孔洞 1')
    expect(wrapper.text()).not.toContain('候选框')
  })

  it('triggers direct video propagation and renders applied frame stats without review redirect', async () => {
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: '/', component: { template: '<div />' } }],
    })
    await router.push('/')
    await router.isReady()

    const wrapper = mount(AnnotationAssistPanel, {
      global: { plugins: [router, i18n] },
      props: {
        job,
        sample: {
          ...sample,
          draft: {
            objects: [
              {
                id: 'seed-1',
                category_id: 0,
                bbox: [2, 2, 20, 20],
                polygons: [[2, 2, 22, 2, 22, 22]],
                rle: null,
                keypoints: [],
                rotation: 0,
              },
            ],
            disposition: 'normal',
            reason: '',
            is_anomalous: null,
          },
        },
        readOnly: false,
        quickSources: [],
        quickBusy: false,
        interactiveSupported: true,
        assistSources: [],
        selectedAssistRuntimeId: '',
        assistMode: 'off',
        assistBusy: false,
        assistError: '',
        assistPoints: [],
        assistBox: null,
        previewObjects: [],
        previewScores: [],
        previewWarnings: [],
        canRunAutoLabel: true,
        propagationSources: [
          {
            kind: 'workflow-app',
            workflow_runtime_id: 'wf-prop-1',
            application_id: 'app-prop-1',
            name: 'SAM3 视频跨帧分割',
            workflow_app_version_id: 'v1',
            display_version: 'v1',
            revision_id: 'rev-prop-1',
            generation: 1,
            worker_epoch: '1',
            runtime_state: 'running',
            model_sessions: [
              {
                loader_node_id: 'load_sam3',
                model_family: 'sam3',
                model_asset_id: 'sam3/default',
                device: 'cuda:0',
                precision: 'fp16',
                state: 'ready',
              },
            ],
            frame_inputs: [{ binding_id: 'frames', label: '视频帧', payload_type_id: 'frame-window.v1', required: true }],
            prompt_inputs: [{ binding_id: 'prompts', label: '提示', payload_type_id: 'prompt-regions.v1', required: true }],
            outputs: [{ binding_id: 'tracks', label: '轨迹', payload_type_id: 'tracks.v1' }],
            ready: true,
            revision: 'b'.repeat(64),
          },
        ],
        selectedPropagationRuntimeId: 'wf-prop-1',
        propagateBusy: false,
        propagateError: '',
        propagateResult: {
          run_id: 'prop-run-9',
          task_id: 'task-prop-9',
          keyframe_sample_id: 's1',
          direction: 'forward',
          window_size: 5,
          propagated_frames: 4,
          applied_frames: 4,
          object_count: 6,
          elapsed_ms: 420,
          warnings: [],
          run: {} as never,
        },
      },
    })

    expect(wrapper.text()).toContain('视频跨帧传播')
    expect(wrapper.text()).not.toContain('从当前帧传播')
    await wrapper.get('button[data-method="propagate"]').trigger('click')
    const text = wrapper.text()
    expect(text).toContain('sam3 · cuda:0 / fp16')
    expect(text).toContain('写入 4 帧（共 6 个对象，耗时 420 ms）')
    expect(text).not.toMatch(/待审候选|逐帧审阅/)

    await wrapper.findAll('button').find(b => b.text().includes('从当前帧传播'))!.trigger('click')
    await flushPromises()
    expect(wrapper.emitted('propagateKeyframe')).toEqual([[{ direction: 'forward', windowSize: 8 }]])
  })

  it('disambiguates duplicate quick-predict deployment names with short instance ids', async () => {
    const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/:pathMatch(.*)*', component: { template: '<div />' } }] })
    const wrapper = mount(AnnotationAssistPanel, {
      global: { plugins: [router, i18n] },
      props: {
        job: { ...job, task_type: 'anomaly' as const },
        sample,
        readOnly: false,
        quickSources: [
          {
            deployment_instance_id: 'deployment-instance-111111',
            name: 'PatchCore 瓶口缺陷检测',
            model_version_id: 'mv-1',
            revision: 'r1',
            ready: false,
            sync_ready: false,
            async_ready: false,
            available_modes: [],
            device: 'cpu',
            backend: 'onnxruntime',
            runtime_state: 'stopped',
          },
          {
            deployment_instance_id: 'deployment-instance-222222',
            name: 'PatchCore 瓶口缺陷检测',
            model_version_id: 'mv-2',
            revision: 'r2',
            ready: true,
            sync_ready: true,
            async_ready: false,
            available_modes: ['sync'],
            device: 'cpu',
            backend: 'onnxruntime',
            runtime_state: 'running',
          },
        ],
        quickBusy: false,
        interactiveSupported: false,
        interactivePresets: [],
        assistSources: [],
        selectedAssistRuntimeId: '',
        assistMode: 'off',
        assistPoints: [],
        assistBox: null,
        assistBusy: false,
        assistError: '',
        previewObjects: [],
        previewScores: [],
        previewWarnings: [],
        canRunAutoLabel: true,
      },
    })

    await wrapper.get('button[data-method="quick"]').trigger('click')
    const trigger = wrapper.get('[aria-label="单图预测部署"]')
    expect(trigger.text()).toContain('#222222')
    await trigger.trigger('click')
    const options = Array.from(document.querySelectorAll('[role="option"]')).map(el => el.textContent ?? '')
    expect(options.some(text => text.includes('PatchCore 瓶口缺陷检测 #222222'))).toBe(true)
    expect(options.some(text => text.includes('PatchCore 瓶口缺陷检测 #111111'))).toBe(true)
  })
})
