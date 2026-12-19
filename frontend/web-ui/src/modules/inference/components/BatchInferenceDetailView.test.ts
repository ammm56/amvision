import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { i18n } from '@/platform/i18n'
import { getTaskDeployment } from '@/modules/deployments/services/deployment.service'
import * as service from '../services/inference.service'
import BatchInferenceDetailView from './BatchInferenceDetailView.vue'

vi.mock('../services/inference.service', async (original) => ({
  ...await original<typeof service>(),
  getBatchInferenceTask: vi.fn(), listBatchInferenceTaskItems: vi.fn(),
  fetchBatchInferenceTaskItemImageBlob: vi.fn(), getBatchInferenceTaskItemResult: vi.fn(),
  cancelBatchInferenceTask: vi.fn(), deleteBatchInferenceTask: vi.fn(),
}))
vi.mock('@/modules/deployments/services/deployment.service', async (original) => ({
  ...await original<typeof import('@/modules/deployments/services/deployment.service')>(),
  getTaskDeployment: vi.fn().mockResolvedValue(null),
}))

enableAutoUnmount(afterEach)
afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks() })

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason: Error) => void
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no })
  return { promise, resolve, reject }
}
function task(id = 'a', state = 'succeeded'): service.BatchInferenceTask {
  return { batch_task_id: id, project_id: 'p', task_type: 'detection', display_name: `Batch ${id}`,
    deployment_instance_id: 'd', deployment_display_name: 'Deployment', source_kind: 'upload',
    source_summary: {}, parameters: {}, state, total_items: 1, completed_items: 1,
    succeeded_items: 1, failed_items: 0, skipped_items: 0, output_object_prefix: '',
    created_at: '2026-12-03T00:00:00Z', updated_at: '2026-12-03T00:00:00Z' }
}
function item(id = 'one', state = 'succeeded'): service.BatchInferenceTaskItem {
  return { item_id: id, batch_task_id: 'a', sequence_no: 0, input_label: `${id}.png`,
    input_source_kind: 'upload', has_input_image: true, has_preview_image: false, state, result_summary: {} }
}
function render() {
  return mount(BatchInferenceDetailView, { props: { batchTaskId: 'a', deployments: [] },
    global: { plugins: [i18n], stubs: { Teleport: true, InferenceCanvasViewer: true,
      InferenceResultInspector: true, BatchInferenceTaskLog: true } } })
}
async function click(wrapper: ReturnType<typeof render>, text: string) {
  const button = wrapper.findAll('button').find(button => button.text() === text)
  expect(button, text).toBeDefined()
  await button!.trigger('click')
}

describe('batch detail request lifecycle', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    vi.mocked(getTaskDeployment).mockResolvedValue(null as never)
    vi.mocked(service.getBatchInferenceTask).mockImplementation(async id => task(id))
    vi.mocked(service.listBatchInferenceTaskItems).mockResolvedValue([item()])
    vi.mocked(service.fetchBatchInferenceTaskItemImageBlob).mockResolvedValue(new Blob(['image']))
    vi.mocked(service.getBatchInferenceTaskItemResult).mockResolvedValue({ file_status: 'ready', item_state: 'succeeded', payload: {} })
    vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:sample')
    vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
  })

  it('cancels both reads on route replacement and unmount, rejecting late A→B→A data', async () => {
    const old = deferred<service.BatchInferenceTask>()
    vi.mocked(service.getBatchInferenceTask).mockReturnValueOnce(old.promise)
    const wrapper = render()
    const signal = vi.mocked(service.getBatchInferenceTask).mock.calls[0][1]!
    expect(vi.mocked(service.listBatchInferenceTaskItems).mock.calls[0][1]?.signal).toBe(signal)
    await wrapper.setProps({ batchTaskId: 'b' })
    expect(signal.aborted).toBe(true)
    await wrapper.setProps({ batchTaskId: 'a' })
    await flushPromises()
    old.resolve({ ...task(), display_name: 'STALE' })
    await flushPromises()
    expect(wrapper.find('h2').text()).toBe('Batch a')
    const pending = deferred<service.BatchInferenceTask>()
    vi.mocked(service.getBatchInferenceTask).mockReturnValueOnce(pending.promise)
    await click(wrapper, '刷新')
    const current = vi.mocked(service.getBatchInferenceTask).mock.calls.at(-1)![1]!
    wrapper.unmount()
    expect(current.aborted).toBe(true)
    pending.resolve(task('late', 'running'))
    await flushPromises()
  })

  it('does not overlap slow polls and stops polling at a terminal state', async () => {
    vi.useFakeTimers()
    vi.mocked(service.getBatchInferenceTask).mockResolvedValueOnce(task('a', 'running'))
    const wrapper = render()
    await flushPromises()
    const slow = deferred<service.BatchInferenceTask>()
    vi.mocked(service.getBatchInferenceTask).mockReturnValueOnce(slow.promise)
    await vi.advanceTimersByTimeAsync(10000)
    expect(service.getBatchInferenceTask).toHaveBeenCalledTimes(2)
    slow.resolve(task())
    await flushPromises()
    await vi.advanceTimersByTimeAsync(10000)
    expect(service.getBatchInferenceTask).toHaveBeenCalledTimes(2)
    wrapper.unmount()
  })

  it('cancels the sibling read after failure and allows a manual retry', async () => {
    vi.mocked(service.getBatchInferenceTask).mockRejectedValueOnce(new Error('offline'))
    vi.mocked(service.listBatchInferenceTaskItems).mockReturnValueOnce(new Promise(() => {}))
    const wrapper = render()
    await flushPromises()
    expect(wrapper.text()).toContain('offline')
    expect(vi.mocked(service.listBatchInferenceTaskItems).mock.calls[0][1]?.signal?.aborted).toBe(true)
    await click(wrapper, '刷新')
    await flushPromises()
    expect(wrapper.find('h2').text()).toBe('Batch a')
    expect(wrapper.text()).not.toContain('offline')
  })

  it('starts image and result together, aborts on close and does not create a late object URL', async () => {
    const image = deferred<Blob>()
    vi.mocked(service.fetchBatchInferenceTaskItemImageBlob).mockReturnValueOnce(image.promise)
    const wrapper = render()
    await flushPromises()
    await click(wrapper, '查看结果')
    expect(service.getBatchInferenceTaskItemResult).toHaveBeenCalledTimes(1)
    const signal = vi.mocked(service.fetchBatchInferenceTaskItemImageBlob).mock.calls[0][3]!
    expect(vi.mocked(service.getBatchInferenceTaskItemResult).mock.calls[0][2]).toBe(signal)
    await flushPromises()
    expect(wrapper.findComponent({ name: 'InferenceCanvasViewer' }).props('hasResult')).toBe(true)
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    expect(signal.aborted).toBe(true)
    image.resolve(new Blob(['late']))
    await flushPromises()
    expect(URL.createObjectURL).not.toHaveBeenCalled()
  })

  it('keeps an image when result loading fails and revokes it on unmount', async () => {
    vi.mocked(service.getBatchInferenceTaskItemResult).mockRejectedValueOnce(new Error('missing'))
    const wrapper = render()
    await flushPromises()
    await click(wrapper, '查看结果')
    await flushPromises()
    expect(URL.createObjectURL).toHaveBeenCalledTimes(1)
    wrapper.unmount()
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:sample')
  })

  it('cancels the previous image and result when moving to the next sample', async () => {
    vi.mocked(service.listBatchInferenceTaskItems).mockResolvedValue([item('one'), item('two')])
    const image = deferred<Blob>()
    const result = deferred<service.BatchInferenceTaskItemResult>()
    vi.mocked(service.fetchBatchInferenceTaskItemImageBlob).mockReturnValueOnce(image.promise)
    vi.mocked(service.getBatchInferenceTaskItemResult).mockReturnValueOnce(result.promise)
    const wrapper = render()
    await flushPromises()
    await wrapper.findAll('button').find(button => button.text() === '查看结果')!.trigger('click')
    const oldSignal = vi.mocked(service.fetchBatchInferenceTaskItemImageBlob).mock.calls[0][3]!
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight' }))
    await flushPromises()
    expect(oldSignal.aborted).toBe(true)
    expect(service.getBatchInferenceTaskItemResult).toHaveBeenLastCalledWith('a', 'two', expect.any(AbortSignal))
    image.resolve(new Blob(['old']))
    result.resolve({ file_status: 'ready', item_state: 'succeeded', payload: {} })
    await flushPromises()
    expect(URL.createObjectURL).toHaveBeenCalledTimes(1)
    expect(wrapper.findComponent({ name: 'InferenceCanvasViewer' }).props('imageSrc')).toBe('blob:sample')
  })

  it('aborts failure previews on task changes and discards a late preview', async () => {
    vi.mocked(service.listBatchInferenceTaskItems).mockResolvedValue([item('failed', 'failed')])
    const image = deferred<Blob>()
    vi.mocked(service.fetchBatchInferenceTaskItemImageBlob).mockReturnValueOnce(image.promise)
    const wrapper = render()
    await flushPromises()
    await click(wrapper, '查看原因')
    const signal = vi.mocked(service.fetchBatchInferenceTaskItemImageBlob).mock.calls[0][3]!
    await wrapper.setProps({ batchTaskId: 'b' })
    expect(signal.aborted).toBe(true)
    image.resolve(new Blob(['old']))
    await flushPromises()
    expect(URL.createObjectURL).not.toHaveBeenCalled()
  })

  it.each(['cancel', 'delete'] as const)('ignores late %s completion after a task switch', async action => {
    const pending = deferred<service.BatchInferenceTask>()
    vi.mocked(service.getBatchInferenceTask).mockResolvedValueOnce(task('a', action === 'cancel' ? 'running' : 'succeeded'))
    vi.mocked(service.cancelBatchInferenceTask).mockReturnValueOnce(pending.promise)
    vi.mocked(service.deleteBatchInferenceTask).mockImplementationOnce(async () => { await pending.promise })
    const wrapper = render()
    await flushPromises()
    await click(wrapper, action === 'cancel' ? '取消任务' : '删除')
    await click(wrapper, action === 'cancel' ? '确认取消' : '确认删除')
    await wrapper.setProps({ batchTaskId: 'b' })
    await wrapper.setProps({ batchTaskId: 'a' })
    await flushPromises()
    const count = vi.mocked(service.getBatchInferenceTask).mock.calls.length
    pending.resolve({ ...task(), display_name: 'STALE' })
    await flushPromises()
    expect(service.getBatchInferenceTask).toHaveBeenCalledTimes(count)
    expect(wrapper.find('h2').text()).toBe('Batch a')
    expect(wrapper.emitted('deleted')).toBeUndefined()
  })

  it('keeps unknown decisions out of OK counts and reads historical thresholds from the actual results', async () => {
    vi.mocked(service.getBatchInferenceTask).mockResolvedValueOnce({
      ...task('history', 'succeeded'), task_type: 'anomaly',
      parameters: { decision_threshold: 0.31, pixel_threshold: 0.72 },
    })
    vi.mocked(service.listBatchInferenceTaskItems).mockResolvedValueOnce([
      { ...item('empty', 'succeeded'), result_summary: {} },
      { ...item('mixed', 'succeeded'), result_summary: { verdict: 'normal', is_anomalous: true } },
      { ...item('old', 'succeeded'), result_summary: {
        verdict: 'normal', gray_zone: true, decision_threshold: 0.415, pixel_threshold: 0,
      } },
    ])
    const wrapper = render()
    await flushPromises()
    expect(wrapper.get('[data-anomaly-unknown-count]').text()).toContain('2')
    expect(wrapper.get('[data-anomaly-ok-count]').text()).toContain('1')
    expect(wrapper.text()).toContain('灰区')
    await click(wrapper, '未判定 (2)')
    expect(wrapper.findAll('[data-anomaly-verdict="unknown"]')).toHaveLength(2)
    expect(wrapper.find('[data-anomaly-verdict="normal"]').exists()).toBe(false)
    await click(wrapper, '任务信息')
    expect(wrapper.text()).toContain('整图 0.415 / 像素 0.00')
  })

  it('renders anomaly OK/NG counts, verdict column, and fetches heatmap/mask blobs in fullscreen', async () => {
    vi.mocked(service.getBatchInferenceTask).mockResolvedValueOnce({
      ...task('anom-1', 'succeeded'),
      task_type: 'anomaly',
      total_items: 2,
      completed_items: 2,
      succeeded_items: 2,
    })
    vi.mocked(service.listBatchInferenceTaskItems).mockResolvedValueOnce([
      {
        ...item('ok-item', 'succeeded'),
        result_summary: { verdict: 'normal', is_anomalous: false, anomaly_score: 0.12, defect_region_count: 0 },
      },
      {
        ...item('ng-item', 'succeeded'),
        result_summary: { verdict: 'anomaly', is_anomalous: true, anomaly_score: 0.88, defect_region_count: 2 },
      },
    ])
    const wrapper = render()
    await flushPromises()
    expect(wrapper.find('[data-anomaly-ok-count]').text()).toContain('1')
    expect(wrapper.find('[data-anomaly-ng-count]').text()).toContain('1')
    expect(wrapper.text()).toContain('判定 / 得分')
    expect(wrapper.text()).toContain('异常 (NG)')
    expect(wrapper.text()).toContain('0.880')

    const viewBtns = wrapper.findAll('button').filter(b => b.text() === '查看结果')
    expect(viewBtns).toHaveLength(2)
    await viewBtns[1]!.trigger('click')
    await flushPromises()

    const kinds = vi.mocked(service.fetchBatchInferenceTaskItemImageBlob).mock.calls.map(c => c[2])
    expect(kinds).toContain('input')
    expect(kinds).toContain('heatmap')
    expect(kinds).toContain('mask')
  })
})
