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
  counts: { draft: 1 },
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
  status: 'draft',
  draft: { objects: [], disposition: 'normal' as const, reason: '', is_anomalous: null },
  review: {},
}

describe('AnnotationAssistPanel', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
  })

  it('renders nullable scores as 未提供分数, never renders app stop buttons, and omits forbidden terms', async () => {
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/', component: { template: '<div />' } },
        { path: '/workflows/apps', component: { template: '<div />' } },
        { path: '/annotations/:jobId/auto-label/runs/:runId/review', component: { template: '<div />' } },
      ],
    })
    await router.push('/')
    await router.isReady()

    const wrapper = mount(AnnotationAssistPanel, {
      global: { plugins: [router, i18n] },
      props: {
        job,
        sample,
        readOnly: false,
        candidateGroups: [
          {
            run_id: 'run-1',
            mode: 'trial',
            source_kind: 'workflow-app',
            source_name: 'SAM3 文本分割',
            created_at: '2026-12-04T10:00:00Z',
            stale: false,
            pending_count: 1,
            candidates: [
              {
                id: 'c1',
                model_label: '缺陷',
                score: null,
                score_kind: null,
                state: 'pending',
                object: {
                  id: 'obj-1',
                  category_id: 0,
                  bbox: [2, 2, 20, 20],
                  polygons: [[2, 2, 22, 2, 22, 22]],
                  rle: null,
                  keypoints: [],
                  rotation: 0,
                },
              },
            ],
          },
        ],
        candidatesLoading: false,
        deciding: false,
        showPendingOnCanvas: true,
        quickSources: [],
        quickBusy: false,
        interactiveSupported: true,
        assistSources: [
          {
            kind: 'workflow-app',
            workflow_runtime_id: 'rt-1',
            application_id: 'app-1',
            name: 'SAM3 交互分割',
            workflow_app_version_id: 'ver-1',
            display_version: 'v1',
            revision_id: 'rev-1',
            generation: 1,
            worker_epoch: 'epoch-1',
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
            image_inputs: [{ binding_id: 'image', label: '图像', payload_type_id: 'image-ref.v1' }],
            prompt_inputs: [{ binding_id: 'prompts', label: '提示', payload_type_id: 'prompt-regions.v1' }],
            text_inputs: [],
            outputs: [{ binding_id: 'regions', label: '区域', payload_type_id: 'regions.v1' }],
            ready: true,
            revision: 'a'.repeat(64),
          },
        ],
        selectedAssistRuntimeId: 'rt-1',
        assistMode: 'point',
        assistBusy: false,
        assistError: '',
        assistPoints: [{ x: 10, y: 12, label: 'positive' }],
        assistBox: null,
        previewObjects: [
          {
            id: 'prev-1',
            category_id: 0,
            bbox: [4, 4, 16, 16],
            polygons: [[4, 4, 20, 4, 20, 20]],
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
    expect(text).toContain('前往应用')
    expect(text).toContain('运行中')
    expect(text).toContain('sam3 · cuda:0 / fp16')
    expect(text).not.toMatch(/契约|Runtime|binding_id|Generation/)
    expect(text).not.toContain('停止应用')
    expect(text).not.toContain('启动应用')

    await wrapper.findAll('button').find(b => b.text().includes('前往应用'))!.trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.fullPath).toBe('/workflows/apps')

    await wrapper.findAll('button').find(b => b.text().includes('接受写入草稿'))!.trigger('click')
    expect(wrapper.emitted('acceptPreview')).toHaveLength(1)

    await wrapper.findAll('button').find(b => b.text().includes('取消'))!.trigger('click')
    expect(wrapper.emitted('cancelPreview')).toHaveLength(1)

    await wrapper.find('button[aria-label="接受写入草稿"]').trigger('click')
    expect(wrapper.emitted('decideCandidate')).toEqual([['run-1', ['c1'], 'accept']])
  })

  it('renders Stage 6D video propagation section, emits propagateKeyframe, and routes to run review without forbidden terms', async () => {
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/', component: { template: '<div />' } },
        { path: '/workflows/apps', component: { template: '<div />' } },
        { path: '/annotations/:jobId/auto-label/runs/:runId/review', component: { template: '<div />' } },
      ],
    })
    await router.push('/')
    await router.isReady()

    const wrapper = mount(AnnotationAssistPanel, {
      global: { plugins: [router, i18n] },
      props: {
        job,
        sample,
        readOnly: false,
        candidateGroups: [],
        candidatesLoading: false,
        deciding: false,
        showPendingOnCanvas: true,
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
        draftObjectCount: 1,
        propagationSources: [
          {
            kind: 'workflow-app',
            workflow_runtime_id: 'wf-prop-1',
            application_id: 'app-prop',
            name: 'SAM3 视频跨帧传播',
            workflow_app_version_id: 'ver-prop-1',
            display_version: 'v1',
            revision_id: 'rev-prop-1',
            generation: 1,
            worker_epoch: 'epoch-prop-1',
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
          candidate_count: 6,
          elapsed_ms: 420,
          warnings: [],
          run: {} as never,
        },
      },
    })

    const text = wrapper.text()
    expect(text).toContain('视频跨帧传播（SAM3）')
    expect(text).toContain('sam3 · cuda:0 / fp16')
    expect(text).toContain('已向后续 4 帧生成 6 条待审候选')
    expect(text).not.toMatch(/契约|Runtime|binding_id|Generation/)

    await wrapper.findAll('button').find(b => b.text().includes('从当前帧传播候选'))!.trigger('click')
    expect(wrapper.emitted('propagateKeyframe')).toEqual([[{ direction: 'forward', windowSize: 8 }]])

    await wrapper.findAll('button').find(b => b.text().includes('逐帧审阅'))!.trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.fullPath).toBe('/annotations/j1/auto-label/runs/prop-run-9/review')
  })
})
