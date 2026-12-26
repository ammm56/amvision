import { mount, flushPromises } from '@vue/test-utils'
import { afterEach, expect, it, vi } from 'vitest'
import { i18n } from '@/platform/i18n'
import type { WorkflowAppRuntime } from '../types'
import RuntimeAdmission from './RuntimeAdmission.vue'

const api = vi.hoisted(() => vi.fn())
vi.mock('@/shared/api/http-client', async importOriginal => ({
  ...await importOriginal<typeof import('@/shared/api/http-client')>(), apiRequest: api,
}))
const run = vi.hoisted(() => vi.fn())
const query = vi.hoisted(() => vi.fn())
vi.mock('../services/workflow-runtime.service', () => ({ getWorkflowRuntimeStatus: query, getWorkflowRun: run }))

const runtime = {
  project_id: 'p', workflow_runtime_id: 'r', active_revision_id: 'rev', revision_generation: 1,
} as WorkflowAppRuntime
const status = {
  workflow_runtime_revision_id: 'rev', runtime_generation: 1, ready: false,
  reason: 'group_unavailable', entries: [
    { group_id: 'line', entry_id: 'accept', display_name: '来图', ready: true, allow_when_degraded: true },
    { group_id: 'line', entry_id: 'scan', ready: false, reason: 'required_group_unavailable' },
    { group_id: 'other', entry_id: 'hold', ready: true, busy: true, reason: 'workflow_runtime_busy' },
  ],
}

afterEach(() => { vi.useRealTimers(); query.mockReset() })

it('503 仍展示降级范围和占用，刷新失败后立即清空成功状态', async () => {
  vi.useFakeTimers()
  query.mockResolvedValueOnce(status).mockRejectedValueOnce(Error())
  const wrapper = mount(RuntimeAdmission, { props: {runtime}, global:{plugins:[i18n]} })
  await flushPromises()
  const header = wrapper.get('header').text()
  expect(header).toContain('执行组未就绪')
  expect(wrapper.findAll('summary').map(s => s.text())).toEqual(['来图独立运行','已暂停 · 必需组故障','执行组忙'])
  await vi.advanceTimersByTimeAsync(2000)
  expect(wrapper.text()).toContain('暂时无法读取状态')
  expect(wrapper.find('summary').exists()).toBe(false)
  wrapper.unmount()
  await vi.advanceTimersByTimeAsync(4000)
  expect(query).toHaveBeenCalledTimes(2)
})

it('只对待确认任务续接一次，回执不明时不提供重放', async () => {
  vi.useFakeTimers()
  query.mockResolvedValue({ ...status, entries: [{ ...status.entries[0], kind: 'task' }] })
  api.mockResolvedValueOnce({ steps: [
    { id: 'one', entry_id: 'accept', task_id: 'job1', state: 'confirm' },
    { id: 'two', entry_id: 'accept', task_id: 'job2', state: 'dispatching' },
  ] }).mockResolvedValueOnce({ state: 'completed' })
  const wrapper = mount(RuntimeAdmission, { props: {runtime}, global:{plugins:[i18n]} })
  await flushPromises()
  expect(wrapper.text()).toContain('待人工确认')
  expect(wrapper.findAll('button')).toHaveLength(1)
  await wrapper.get('button').trigger('click')
  await flushPromises()
  expect(api).toHaveBeenLastCalledWith('/workflows/app-runtimes/r/continuations/one/confirm', {method:'POST'})
  expect(wrapper.text()).not.toContain('job1')
  expect(wrapper.text()).toContain('job2')
  wrapper.unmount()
})

it('切版移除入口后仍能检查原执行，不能重发', async () => {
  query.mockResolvedValue(status)
  const record = { workflow_run_id: 'old-run', workflow_runtime_id: 'r' }
  run.mockResolvedValue(record)
  api.mockResolvedValue({ steps: [
    { id: 'orphan', entry_id: 'old-entry', task_id: 'job3', state: 'dispatching', run_id: 'old-run' },
  ] })
  const wrapper = mount(RuntimeAdmission, { props: {runtime}, global:{plugins:[i18n]} })
  await flushPromises()
  expect(wrapper.text()).toContain('old-entry')
  expect(wrapper.text()).not.toContain('确认继续')
  await wrapper.get('button').trigger('click')
  await flushPromises()
  expect(wrapper.emitted('inspect-run')).toEqual([[record]])
  wrapper.unmount()
})

it('查看原执行终态后可以核对完结，绝不发送继续执行请求', async () => {
  query.mockResolvedValue(status)
  api.mockResolvedValueOnce({ steps: [
    { id: 'old', entry_id: 'removed', task_id: 'job', state: 'dispatching', run_id: 'last' },
  ] }).mockResolvedValueOnce({ state: 'completed' })
  run.mockResolvedValue({ workflow_run_id: 'last', workflow_runtime_id: 'r', state: 'failed' })
  const wrapper = mount(RuntimeAdmission, { props: {runtime}, global:{plugins:[i18n]} })
  await flushPromises()
  expect(wrapper.text()).not.toContain('核对完结')
  await wrapper.get('button').trigger('click')
  await flushPromises()
  const finish = wrapper.findAll('button').find(b => b.text() === '核对完结')!
  await finish.trigger('click')
  await flushPromises()
  expect(api).toHaveBeenLastCalledWith('/workflows/app-runtimes/r/continuations/old/reconcile', {method:'POST'})
  expect(wrapper.text()).not.toContain('removed')
  wrapper.unmount()
})

it.each(['interval', 'daily'])('%s 只显示对应执行组当前进程的计数', async (kind) => {
  vi.useFakeTimers()
  const entry = { ...status.entries[0], kind, worker_instance_id: 'w' }
  query.mockResolvedValue({ ...status, entries: [entry] })
  const health = (id: string) => ({
    execution_groups: [{ group_id: 'line', worker_instance_id: id, ready: true, interval_stats: {
      [`${kind}:accept`]: { succeeded: 7, skipped: 3, failed: 0, busy: 1, last_reason: 'overrun' },
    } }],
  })
  const wrapper = mount(RuntimeAdmission, {
    props: { runtime: { ...runtime, health_summary: health('w') } }, global: { plugins: [i18n] },
  })
  await flushPromises()
  expect(wrapper.emitted('refresh-intervals')).toBeUndefined()
  const details = wrapper.get('details')
  details.element.setAttribute('open', '')
  await details.trigger('toggle')
  await vi.advanceTimersByTimeAsync(2000)
  expect(wrapper.emitted('refresh-intervals')).toEqual([[false], [true]])
  details.element.removeAttribute('open')
  await details.trigger('toggle')
  await vi.advanceTimersByTimeAsync(2000)
  expect(wrapper.emitted('refresh-intervals')).toHaveLength(2)
  expect(wrapper.text()).toContain('成功 7 · 跳过 3 · 忙 1 · 失败 0 · 最近原因 执行超过周期')
  await wrapper.setProps({ runtime: { ...runtime, health_summary: health('old') } })
  expect(wrapper.text()).not.toContain('成功 7')
  wrapper.unmount()
})

it('切换运行代次后丢弃旧响应，取消前一次请求', async () => {
  let finish!: (value: unknown) => void
  query.mockImplementationOnce(() => new Promise(resolve => {finish = resolve})).mockResolvedValueOnce(status)
  const wrapper = mount(RuntimeAdmission, { props: {runtime}, global:{plugins:[i18n]} })
  const signal = query.mock.calls[0][2] as AbortSignal
  await wrapper.setProps({runtime:{...runtime, revision_generation:2}})
  expect(signal.aborted).toBe(true)
  finish(status)
  await flushPromises()
  expect(wrapper.find('summary').exists()).toBe(false)
  wrapper.unmount()
})

it('原提交失败只核对原始执行，不提供续接或重发', async () => {
  query.mockResolvedValue(status)
  run.mockResolvedValue({ workflow_run_id: 'original', workflow_runtime_id: 'r', state: 'failed' })
  api.mockResolvedValueOnce({ steps: [
    { id: 'a', task_id: 'job', entry_id: 'finish', submission_id: 'original', state: 'submission_review' },
  ] }).mockResolvedValueOnce({ state: 'completed' })
  const wrapper = mount(RuntimeAdmission, { props: {runtime}, global: { plugins: [i18n] } })
  await flushPromises()
  expect(wrapper.get('button').text()).toBe('查看原提交')
  expect(wrapper.text()).not.toContain('确认继续')
  await wrapper.get('button').trigger('click')
  await flushPromises()
  expect(run).toHaveBeenLastCalledWith('original')
  await wrapper.findAll('button').find(b => b.text() === '核对完结')!.trigger('click')
  await flushPromises()
  expect(api).toHaveBeenLastCalledWith('/workflows/app-runtimes/r/continuations/a/reconcile', {method:'POST'})
  wrapper.unmount()
})
