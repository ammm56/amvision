import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { i18n } from '@/platform/i18n'
import type { WorkflowAppRuntime } from '../types'
import WorkflowRuntimeDetailsDrawer from './WorkflowRuntimeDetailsDrawer.vue'

const runtime: WorkflowAppRuntime = {
  format_id: 'workflow-app-runtime-v1',
  workflow_runtime_id: 'workflow-runtime-test',
  project_id: 'project-1',
  application_id: 'workflow-app-test',
  display_name: '测试运行时',
  application_snapshot_object_key: 'application.json',
  template_snapshot_object_key: 'template.json',
  revision_generation: 3,
  desired_state: 'running',
  observed_state: 'running',
  request_timeout_seconds: 30,
  heartbeat_interval_seconds: 5,
  heartbeat_timeout_seconds: 20,
  created_at: '2026-09-05T08:00:00Z',
  updated_at: '2026-09-05T08:01:00Z',
  heartbeat_at: '2026-09-05T08:01:00Z',
  health_summary: { local_buffer_broker: { state: 'healthy' } },
  metadata: {},
}

describe('WorkflowRuntimeDetailsDrawer', () => {
  afterEach(() => {
    vi.useRealTimers()
    document.body.innerHTML = ''
    document.body.style.overflow = ''
  })

  it('打开诊断时读取当前实例，按心跳周期更新，切换实例或离开诊断时清理旧定时器', async () => {
    vi.useFakeTimers()
    const wrapper = mount(WorkflowRuntimeDetailsDrawer, {
      attachTo: document.body,
      global: { plugins: [i18n], stubs: { StartupPolicyField: true } },
      props: { open: true, runtime, versionLabel: 'v2', triggerSourceCount: 0, initialTab: 'diagnostics' },
    })
    const other = { ...runtime, workflow_runtime_id: 'other', heartbeat_interval_seconds: 3 }
    expect(wrapper.emitted('refresh-devices')).toEqual([[runtime]])
    await vi.advanceTimersByTimeAsync(5000)
    await wrapper.setProps({ runtime: other })
    await vi.advanceTimersByTimeAsync(5000)
    await wrapper.setProps({ initialTab: 'overview' })
    await vi.advanceTimersByTimeAsync(5000)
    expect(wrapper.emitted('refresh-devices')).toEqual([[runtime], [runtime, true], [other], [other, true]])
    wrapper.unmount()
  })

  it('完整展示 48 个点位及本地设备，过期后不再显示已连接', async () => {
    vi.useFakeTimers()
    const devices = Array.from({ length: 48 }, (_, index) => ({
      format_id: 'amvar.runtime-device-status.v1', provider: 'sdk', serial_number: String(index), state: 'idle',
    }))
    const project_devices = Object.fromEntries(devices.map((_, i) => ['read-' + i, {
      resource_id: 'line', channel: 'ch-' + i, driver: 'modbus-tcp', action: 'read', available: true,
      sample: [i + 1, Date.now() / 1000],
    }]))
    const active = { ...runtime, heartbeat_at: new Date().toISOString(),
      health_summary: { worker_resources: { devices }, project_devices } }
    const wrapper = mount(WorkflowRuntimeDetailsDrawer, {
      attachTo: document.body, global: { plugins: [i18n], stubs: { StartupPolicyField: true } },
      props: { open: true, runtime: active, versionLabel: 'v2', triggerSourceCount: 0, initialTab: 'diagnostics' },
    })
    await flushPromises()
    const panel = document.querySelector('[aria-label="项目设备"]')
    expect(panel?.querySelectorAll('details')).toHaveLength(48)
    expect(panel?.textContent).toContain('已连接')
    expect(panel?.textContent).toContain('ch-47')
    expect(document.querySelectorAll('[aria-label="设备状态"] article')).toHaveLength(48)
    await vi.advanceTimersByTimeAsync(21000)
    expect(panel?.textContent).not.toContain('已连接')
    wrapper.unmount()
  })

  it('只在详情抽屉中显示 Runtime ID、generation 和健康详情', async () => {
    const wrapper = mount(WorkflowRuntimeDetailsDrawer, {
      attachTo: document.body,
      global: { plugins: [i18n], stubs: { StartupPolicyField: true } },
      props: {
        open: true,
        runtime,
        versionLabel: 'v2',
        triggerSourceCount: 2,
      },
    })

    await flushPromises()
    const drawer = document.querySelector('[role="dialog"]') as HTMLElement
    expect(drawer.textContent).toContain('workflow-runtime-test')
    expect(drawer.textContent).toContain('修订次数')
    expect(drawer.textContent).toContain('3')
    expect(drawer.textContent).toContain('local_buffer_broker')
    expect(drawer.textContent).toContain('healthy')
    expect(drawer.querySelector('[aria-label="设备状态"]')).toBeNull()
    const timeout = Array.from(drawer.querySelectorAll('dt')).find((item) => item.textContent === i18n.global.t('workflowEditor.appDetail.fields.requestTimeoutSeconds'))
    expect(timeout?.nextElementSibling?.textContent).toBe('30')
    expect(drawer.textContent).toContain('2')
    wrapper.unmount()
  })

  it('按设备显示最近心跳，不把实例存活当作设备可用，切换实例不沿用原设备', async () => {
    const base = {
      format_id: 'amvar.runtime-device-status.v1',
      provider: '设备包',
      serial_number: '001',
      state: 'idle',
      available: true,
      detection: 'callback+poll',
      last_probe_at: '2026-09-05T08:01:00Z',
      reconnect_count: 1,
      reconnect_attempts: 3,
      consecutive_failures: 2,
    }
    const devices = [
      base,
      {
        ...base, state: 'backoff', serial_number: '002', available: false,
        sdk_code: '0x80000211', last_stage: 'probe', last_error: '断线',
        next_retry_at: '2026-09-05T08:01:05Z',
      },
      { ...base, state: 'leased', serial_number: '003', available: false, waiting_external: true },
      { ...base, state: 'blocked', serial_number: '004', available: false, detection: 'poll' },
      { ...base, format_id: 'unsupported' }, null,
    ]
    const active = { ...runtime, heartbeat_at: new Date().toISOString(), health_summary: { worker_resources: { devices } } }
    const wrapper = mount(WorkflowRuntimeDetailsDrawer, {
      attachTo: document.body,
      global: { plugins: [i18n], stubs: { StartupPolicyField: true } },
      props: { open: true, runtime: active, versionLabel: 'v2', triggerSourceCount: 0, initialTab: 'diagnostics' },
    })
    await flushPromises()
    const panel = () => document.querySelector('[aria-label="设备状态"]')
    expect(panel()?.querySelectorAll('article')).toHaveLength(4)
    expect(panel()?.textContent).toContain('空闲 · 可借用')
    expect(panel()?.textContent).toContain('异常回调与轮询')
    expect(panel()?.textContent).toContain('离线 · 等待重连')
    expect(panel()?.textContent).toContain('下次尝试')
    expect(panel()?.textContent).toContain('成功 1 / 尝试 3 · 连续失败 2')
    expect(panel()?.textContent).toContain('probe · 断线 · 0x80000211')
    expect(panel()?.textContent).toContain('等待外部事件')
    expect(panel()?.textContent).toContain('待人工复位')
    await wrapper.setProps({ runtime: { ...active, heartbeat_at: '2000-01-01T00:00:00Z' } })
    expect(panel()?.textContent).toContain('历史快照')
    expect(panel()?.textContent).not.toContain('空闲 · 可借用')
    await wrapper.setProps({ runtime: { ...active, observed_state: 'stopped' } })
    expect(panel()?.textContent).toContain('历史快照')
    expect(panel()?.textContent).not.toContain('空闲 · 可借用')
    expect(panel()?.textContent).not.toContain('下次尝试')
    await wrapper.setProps({ runtime: { ...runtime, workflow_runtime_id: 'new' } })
    expect(panel()).toBeNull()
    wrapper.unmount()
  })
})
