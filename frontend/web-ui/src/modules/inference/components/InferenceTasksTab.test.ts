import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { invalidateWorkbenchSnapshots, revalidateWorkbenchList } from '@/shared/api/workbench-snapshot'

import { i18n } from '@/platform/i18n'
import type { TaskDeploymentInstance } from '@/modules/deployments/services/deployment.service'
import {
  cancelBatchInferenceTask,
  deleteDirectInferenceRecord,
  listBatchInferenceTasks,
  listDirectInferenceRecords,
  listTaskInferenceTasks,
} from '../services/inference.service'
import InferenceTasksTab from './InferenceTasksTab.vue'

enableAutoUnmount(afterEach)
afterEach(() => {
  invalidateWorkbenchSnapshots()
  vi.useRealTimers()
})

vi.mock('@/shared/api/workbench-snapshot', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api/workbench-snapshot')>()
  return { ...actual, revalidateWorkbenchList: vi.fn(actual.revalidateWorkbenchList) }
})

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason: Error) => void
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej })
  return { promise, resolve, reject }
}

function mountTab() {
  return mount(InferenceTasksTab, {
    props: { projectId: 'project-1', deployments },
    global: { plugins: [i18n], stubs: { Teleport: true } },
  })
}

vi.mock('../services/inference.service', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../services/inference.service')>()
  return {
    ...actual,
    listBatchInferenceTasks: vi.fn(),
    listDirectInferenceRecords: vi.fn(),
    listTaskInferenceTasks: vi.fn(),
    cancelBatchInferenceTask: vi.fn(),
    deleteBatchInferenceTask: vi.fn(),
    deleteDirectInferenceRecord: vi.fn(),
  }
})

const deployments: TaskDeploymentInstance[] = [
  {
    deployment_instance_id: 'deploy-1',
    project_id: 'project-1',
    display_name: '零件检测主线',
    status: 'active',
    model_id: 'm1',
    model_version_id: 'mv1',
    model_name: 'yolo11-s',
    model_scale: 's',
    task_type: 'detection',
    source_kind: 'model-build',
    runtime_backend: 'openvino',
    device_name: 'cpu',
    runtime_precision: 'fp32',
    runtime_execution_mode: 'async',
    runtime_configuration: {
      execution: {
        instance_count: 1,
        isolation_level: 'session',
        overflow_policy: 'reject',
        performance_goal: 'latency',
      },
      lifecycle: {
        warmup_dummy_inference_count: null,
        warmup_dummy_image_size: null,
        keep_warm_enabled: null,
        keep_warm_interval_seconds: null,
      },
      backend_options: { kind: 'default' },
    },
    input_size: { width: 640, height: 640 },
    labels: ['bolt'],
    created_at: '2026-11-27T01:00:00Z',
    updated_at: '2026-11-27T01:00:00Z',
    metadata: {},
  },
]

describe('InferenceTasksTab', () => {
  beforeEach(() => {
    invalidateWorkbenchSnapshots()
    vi.clearAllMocks()
    vi.mocked(listBatchInferenceTasks).mockResolvedValue([
      {
        batch_task_id: 'batch-1',
        project_id: 'project-1',
        task_type: 'detection',
        display_name: '零件抽检-1023',
        deployment_instance_id: 'deploy-1',
        deployment_display_name: '零件检测主线',
        source_kind: 'dataset_version',
        source_summary: {},
        parameters: {},
        state: 'running',
        total_items: 10,
        completed_items: 4,
        succeeded_items: 4,
        failed_items: 0,
        skipped_items: 0,
        output_object_prefix: 'projects/project-1/results/batches/batch-1',
        created_at: '2026-11-27T10:00:00Z',
        updated_at: '2026-11-27T10:01:00Z',
      },
    ])
    vi.mocked(listDirectInferenceRecords).mockResolvedValue([
      {
        record_id: 'rec-1',
        project_id: 'project-1',
        request_id: 'req-1',
        task_type: 'detection',
        deployment_instance_id: 'deploy-1',
        deployment_display_name: '零件检测主线',
        input_source_kind: 'upload',
        input_label: 'sample.jpg',
        has_input_image: true,
        has_preview_image: false,
        result_object_key: 'k',
        item_count: 2,
        latency_ms: 15,
        parameters: {},
        result_summary: {},
        created_at: '2026-11-27T09:00:00Z',
      },
    ])
    vi.mocked(listTaskInferenceTasks).mockResolvedValue([])
  })

  it('aborts every list request when the last page leaves', async () => {
    const pending = deferred<Awaited<ReturnType<typeof listBatchInferenceTasks>>>()
    vi.mocked(listBatchInferenceTasks).mockReturnValue(pending.promise)
    const wrapper = mountTab()
    await flushPromises()
    const signals = [
      ...vi.mocked(listBatchInferenceTasks).mock.calls.map(([input]) => input.signal!),
      ...vi.mocked(listDirectInferenceRecords).mock.calls.map(([input]) => input.signal!),
      ...vi.mocked(listTaskInferenceTasks).mock.calls.map(([input]) => input.signal!),
    ]
    expect(signals).toHaveLength(7)
    expect(signals.every(signal => signal && !signal.aborted)).toBe(true)
    wrapper.unmount()
    expect(signals.every(signal => signal.aborted)).toBe(true)
    pending.resolve([])
    await flushPromises()
    expect(listBatchInferenceTasks).toHaveBeenCalledTimes(1)
  })

  it('preserves a shared request until all mounted consumers leave', async () => {
    const pending = deferred<Awaited<ReturnType<typeof listBatchInferenceTasks>>>()
    vi.mocked(listBatchInferenceTasks).mockReturnValue(pending.promise)
    const first = mountTab()
    const second = mountTab()
    await flushPromises()
    expect(listBatchInferenceTasks).toHaveBeenCalledTimes(1)
    const signal = vi.mocked(listBatchInferenceTasks).mock.calls[0][0].signal!
    first.unmount()
    expect(signal.aborted).toBe(false)
    second.unmount()
    expect(signal.aborted).toBe(true)
    pending.resolve([])
    await flushPromises()
  })

  it('cancels project reads and ignores an A to B to A late failure', async () => {
    const pending = deferred<Awaited<ReturnType<typeof listBatchInferenceTasks>>>()
    vi.mocked(listBatchInferenceTasks).mockReturnValueOnce(pending.promise)
    const wrapper = mountTab()
    await flushPromises()
    const signal = vi.mocked(listBatchInferenceTasks).mock.calls[0][0].signal!
    await wrapper.setProps({ projectId: 'project-2' })
    await flushPromises()
    expect(signal.aborted).toBe(true)
    await wrapper.setProps({ projectId: 'project-1' })
    await flushPromises()
    pending.reject(new Error('old project failure'))
    await flushPromises()
    expect(wrapper.text()).toContain('零件抽检-1023')
    expect(wrapper.text()).not.toContain('old project failure')
    expect(listBatchInferenceTasks).toHaveBeenCalledTimes(3)
  })

  it('does not accumulate poll subscribers while a refresh is in flight', async () => {
    vi.useFakeTimers()
    const wrapper = mountTab()
    await flushPromises()
    const pending = deferred<Awaited<ReturnType<typeof listBatchInferenceTasks>>>()
    vi.mocked(listBatchInferenceTasks).mockReturnValueOnce(pending.promise)
    await vi.advanceTimersByTimeAsync(3000)
    await flushPromises()
    await vi.advanceTimersByTimeAsync(12000)
    expect(revalidateWorkbenchList).toHaveBeenCalledTimes(2)
    expect(listBatchInferenceTasks).toHaveBeenCalledTimes(2)
    pending.resolve([])
    await flushPromises()
    await vi.advanceTimersByTimeAsync(6000)
    expect(listBatchInferenceTasks).toHaveBeenCalledTimes(2)
    expect(wrapper.text()).toContain('sample.jpg')
  })

  it('manual refresh replaces a slow poll and reports failure before retry', async () => {
    vi.useFakeTimers()
    const wrapper = mountTab()
    await flushPromises()
    const poll = deferred<Awaited<ReturnType<typeof listBatchInferenceTasks>>>()
    vi.mocked(listBatchInferenceTasks).mockReturnValueOnce(poll.promise)
    await vi.advanceTimersByTimeAsync(3000)
    await flushPromises()
    const signal = vi.mocked(listBatchInferenceTasks).mock.calls[1][0].signal!
    vi.mocked(listBatchInferenceTasks).mockRejectedValueOnce(new Error('refresh failure'))
    await wrapper.findAll('button').find(button => button.text() === '刷新')!.trigger('click')
    await flushPromises()
    expect(signal.aborted).toBe(true)
    expect(wrapper.text()).toContain('refresh failure')
    poll.resolve([])
    await flushPromises()
    expect(wrapper.text()).toContain('零件抽检-1023')
    await wrapper.findAll('button').find(button => button.text() === '刷新')!.trigger('click')
    await flushPromises()
    expect(wrapper.text()).not.toContain('refresh failure')
    expect(listBatchInferenceTasks).toHaveBeenCalledTimes(4)
  })

  it('does not start another list request after a cancel finishes on a departed page', async () => {
    const pending = deferred<Awaited<ReturnType<typeof cancelBatchInferenceTask>>>()
    vi.mocked(cancelBatchInferenceTask).mockReturnValueOnce(pending.promise)
    const wrapper = mountTab()
    await flushPromises()
    await wrapper.get('.col-actions button:nth-child(2)').trigger('click')
    await wrapper.findAll('button').find(button => button.text() === '确认取消')!.trigger('click')
    await flushPromises()
    wrapper.unmount()
    pending.resolve({} as never)
    await flushPromises()
    expect(listBatchInferenceTasks).toHaveBeenCalledTimes(1)
  })

  it('does not remove the current project row when an earlier delete completes', async () => {
    const pending = deferred<void>()
    vi.mocked(deleteDirectInferenceRecord).mockReturnValueOnce(pending.promise)
    const wrapper = mountTab()
    await flushPromises()
    await wrapper.get('.col-actions .ui-button--row-danger').trigger('click')
    await wrapper.findAll('button').find(button => button.text() === '确认删除')!.trigger('click')
    await flushPromises()
    await wrapper.setProps({ projectId: 'project-2' })
    await flushPromises()
    await wrapper.setProps({ projectId: 'project-1' })
    await flushPromises()
    pending.resolve()
    await flushPromises()
    expect(wrapper.text()).toContain('sample.jpg')
    expect(wrapper.text()).not.toContain('删除推理记录?')
    expect(listBatchInferenceTasks).toHaveBeenCalledTimes(3)
  })

  it('merges batch and direct records and supports cancel & delete confirmations', async () => {
    vi.mocked(cancelBatchInferenceTask).mockResolvedValue({} as never)
    vi.mocked(deleteDirectInferenceRecord).mockResolvedValue()

    const wrapper = mount(InferenceTasksTab, {
      props: { projectId: 'project-1', deployments },
      global: { plugins: [i18n], stubs: { Teleport: true } },
    })
    await flushPromises()

    expect(wrapper.text()).toContain('零件抽检-1023')
    expect(wrapper.text()).toContain('sample.jpg')
    await wrapper.get('button[title="零件抽检-1023"]').trigger('click')
    expect(wrapper.emitted('open-batch')).toEqual([['batch-1']])

    await wrapper.find('input[placeholder="搜索任务名称"]').setValue('抽检')
    expect(wrapper.text()).toContain('零件抽检-1023')
    expect(wrapper.text()).not.toContain('sample.jpg')

    await wrapper.find('button[aria-label="清空搜索"]').trigger('click')
    await wrapper.get('.col-actions button:nth-child(2)').trigger('click')
    expect(wrapper.text()).toContain('取消推理任务?')
    await wrapper.findAll('button').find((b) => b.text() === '确认取消')?.trigger('click')
    await flushPromises()
    expect(cancelBatchInferenceTask).toHaveBeenCalledWith('batch-1')

    await wrapper.get('.col-actions .ui-button--row-danger').trigger('click')
    expect(wrapper.text()).toContain('删除推理记录?')
    await wrapper.findAll('button').find((b) => b.text() === '确认删除')?.trigger('click')
    await flushPromises()
    expect(deleteDirectInferenceRecord).toHaveBeenCalledWith('rec-1')
  })
})
