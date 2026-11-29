import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { useProjectStore } from '@/app/stores/project.store'
import { useSessionStore } from '@/app/stores/session.store'
import { i18n } from '@/platform/i18n'
import {
  deleteWorkflowTriggerSource, disableWorkflowTriggerSource, getDirectoryPollProgress, getWorkflowTriggerSource,
  getWorkflowTriggerSourceHealth, listWorkflowTriggerSources,
  type WorkflowTriggerSource, type WorkflowTriggerSourceHealth,
} from '../services/trigger-source.service'
import TriggerSourcePage from './TriggerSourcePage.vue'

vi.mock('../services/trigger-source.service', async (importOriginal) => ({
  ...await importOriginal<typeof import('../services/trigger-source.service')>(),
  deleteWorkflowTriggerSource: vi.fn(),
  disableWorkflowTriggerSource: vi.fn(),
  getDirectoryPollProgress: vi.fn(),
  getWorkflowTriggerSource: vi.fn(),
  getWorkflowTriggerSourceHealth: vi.fn(),
  listWorkflowTriggerSources: vi.fn(),
}))

const source: WorkflowTriggerSource = {
  format_id: 'amvision.workflow-trigger-source.v1',
  project_id: 'project-1',
  trigger_source_id: 'directory-watch-private-id',
  workflow_runtime_id: 'workflow-runtime-private-id',
  display_name: '结果图片变化',
  trigger_kind: 'directory-watch',
  enabled: true,
  desired_state: 'running',
  observed_state: 'running',
  submit_mode: 'async',
  transport_config: { directory_path: 'D:/inputs' },
  match_rule: {},
  input_binding_mapping: {},
  result_mapping: { result_bindings: [] },
  default_execution_metadata: {},
  ack_policy: 'ack-after-run-created',
  result_mode: 'event-only',
  metadata: {},
  created_at: '2026-09-22T00:00:00Z',
  updated_at: '2026-09-22T00:00:00Z',
  last_triggered_at: '2026-09-22T08:28:56+08:00',
  health_summary: { adapter_running: true, request_count: 16, success_count: 16 },
}
const pagination = { offset: 0, limit: 20, totalCount: 1, hasMore: false, nextOffset: null }

function health(item: WorkflowTriggerSource): WorkflowTriggerSourceHealth {
  return {
    trigger_source_id: item.trigger_source_id, enabled: item.enabled, desired_state: item.desired_state,
    observed_state: item.observed_state, last_triggered_at: item.last_triggered_at,
    health_summary: item.health_summary as unknown as WorkflowTriggerSourceHealth['health_summary'],
  }
}

async function mountPage(scopes: string[], query: Record<string, string> = {}) {
  i18n.global.locale.value = 'zh-CN'
  vi.mocked(listWorkflowTriggerSources).mockResolvedValue({ items: [source], pagination })
  vi.mocked(getWorkflowTriggerSource).mockResolvedValue(source)
  vi.mocked(getWorkflowTriggerSourceHealth).mockResolvedValue(health(source))
  const pinia = createPinia()
  useProjectStore(pinia).selectedProjectId = 'project-1'
  useSessionStore(pinia).currentUser = { principal_id: 'test-user', principal_type: 'user', project_ids: ['project-1'], scopes }
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/', component: { template: '<div />' } }] })
  await router.push({ path: '/', query })
  const wrapper = mount(TriggerSourcePage, {
    attachTo: document.body,
    global: {
      plugins: [pinia, router, i18n],
      stubs: { ResourceMenu: { template: '<button @click="$emit(\'action\', \'delete\')">删除菜单项</button>' } },
    },
  })
  await flushPromises()
  return { wrapper, router }
}

function dialogButton(text: string): HTMLButtonElement {
  return [...document.querySelectorAll<HTMLButtonElement>('[role="dialog"] button')].find((button) => button.textContent?.trim() === text)!
}

afterEach(() => {
  document.body.innerHTML = ''
  vi.resetAllMocks()
})

describe('触发入口列表与详情', () => {
  it('默认独立展示列表，详情按页签展示并支持应用配置链接', async () => {
    const { wrapper, router } = await mountPage(['workflows:read', 'workflows:write'])
    try {
      const table = wrapper.get('.resource-table')
      expect(wrapper.find('form').exists()).toBe(false)
      expect(vi.mocked(getWorkflowTriggerSourceHealth)).not.toHaveBeenCalled()
      expect(table.text()).toContain('目录监听')
      expect(table.text()).toContain('2026-09-22')
      expect(table.text()).not.toContain('private-id')
      await table.findAll('button').find((button) => button.text() === '详情')!.trigger('click')
      await flushPromises()
      const drawer = document.querySelector('[role="dialog"]')!
      expect(drawer.querySelector('details')?.hasAttribute('open')).toBe(false)
      expect(drawer.textContent).toContain('运行计数')
      expect(drawer.textContent).toContain('16')
      dialogButton('配置').dispatchEvent(new MouseEvent('mousedown', { bubbles: true, button: 0 }))
      await flushPromises()
      expect(drawer.textContent).toContain('D:/inputs')
      vi.mocked(getWorkflowTriggerSourceHealth).mockResolvedValue(health({ ...source, last_triggered_at: null }))
      dialogButton('刷新').click()
      await flushPromises()
      expect(table.text()).toContain('未触发')
      drawer.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
      await flushPromises()
      expect(document.querySelector('[role="dialog"]')).toBeNull()

      const linkedSource = { ...source, trigger_source_id: 'another-page-source', display_name: '另一个入口' }
      vi.mocked(getWorkflowTriggerSource).mockResolvedValue(linkedSource)
      vi.mocked(getWorkflowTriggerSourceHealth).mockResolvedValue(health(linkedSource))
      await router.push({ query: { trigger_source_id: linkedSource.trigger_source_id, runtime_id: linkedSource.workflow_runtime_id, mode: 'config' } })
      await flushPromises()
      expect(dialogButton('配置').getAttribute('aria-selected')).toBe('true')
      expect(document.querySelector('[role="dialog"]')?.textContent).toContain('另一个入口')
      expect(table.text()).not.toContain('另一个入口')
    } finally {
      wrapper.unmount()
    }
  })

  it('轮询恢复按钮在刷新失败时禁用，切换到配置后隐藏', async () => {
    const { wrapper, router } = await mountPage(['workflows:read', 'workflows:write'])
    const pollSource: WorkflowTriggerSource = {
      ...source, trigger_source_id: 'poll-source', trigger_kind: 'directory-poll',
      enabled: false, desired_state: 'stopped', observed_state: 'stopped', health_summary: { adapter_running: false },
    }
    try {
      vi.mocked(getWorkflowTriggerSource).mockResolvedValue(pollSource)
      vi.mocked(getWorkflowTriggerSourceHealth).mockResolvedValue(health(pollSource))
      vi.mocked(getDirectoryPollProgress).mockResolvedValue({
        state: 'missing', updated_at: pollSource.updated_at, enabled: false, confirmed_stopped: true,
        scanning: false, last_scan: null, last_error: null, recorded_count: 2,
        checkpoint_updated_at: null, restore_available: true, operation: null,
      })
      await router.push({ query: { trigger_source_id: pollSource.trigger_source_id } })
      await flushPromises()
      dialogButton('诊断').dispatchEvent(new MouseEvent('mousedown', { bubbles: true, button: 0 }))
      await flushPromises()
      expect(dialogButton('选择恢复方式').disabled).toBe(false)

      vi.mocked(getDirectoryPollProgress).mockRejectedValue(new TypeError('lost connection'))
      dialogButton('刷新').click()
      await flushPromises()
      expect(dialogButton('选择恢复方式').disabled).toBe(true)

      dialogButton('配置').dispatchEvent(new MouseEvent('mousedown', { bubbles: true, button: 0 }))
      await flushPromises()
      expect(dialogButton('选择恢复方式')).toBeUndefined()
      expect(dialogButton('复制接入信息')).toBeDefined()
    } finally {
      wrapper.unmount()
    }
  })

  it('只读账号即使通过新建链接进入也看不到变更动作', async () => {
    const { wrapper } = await mountPage(['workflows:read'], { mode: 'create' })
    try {
      expect(wrapper.text()).not.toMatch(/新建触发入口|停用|删除菜单项/)
      expect(wrapper.find('form').exists()).toBe(false)
      await wrapper.findAll('button').find((button) => button.text() === '详情')!.trigger('click')
      await flushPromises()
      expect(dialogButton('停用')).toBeUndefined()
      expect(dialogButton('刷新')).toBeDefined()
    } finally {
      wrapper.unmount()
    }
  })

  it('运行中或停用结果待确认时，删除操作只显示阻止提示', async () => {
    const { wrapper } = await mountPage(['workflows:read', 'workflows:write'])
    const clickRow = async (label: string) => wrapper.findAll('button').find((button) => button.text() === label)!.trigger('click')
    try {
      await clickRow('删除菜单项')
      await flushPromises()
      expect(document.querySelector('[role="dialog"]')?.textContent).toContain('请先停用触发入口')
      expect(dialogButton('删除')).toBeUndefined()
      dialogButton('关闭').click()
      await flushPromises()

      await clickRow('停用')
      await flushPromises()
      expect(vi.mocked(disableWorkflowTriggerSource)).not.toHaveBeenCalled()
      vi.mocked(disableWorkflowTriggerSource).mockRejectedValue(new TypeError('lost connection'))
      dialogButton('停用').click()
      await flushPromises()
      expect(wrapper.get('.resource-table').text()).toContain('停用结果待确认')
      expect(wrapper.get('.resource-table').text()).toContain('上次：运行中')
      await clickRow('删除菜单项')
      await flushPromises()
      expect(document.querySelector('[role="dialog"]')?.textContent).toContain('请先刷新状态')
      expect(dialogButton('删除')).toBeUndefined()
      expect(vi.mocked(deleteWorkflowTriggerSource)).not.toHaveBeenCalled()
    } finally {
      wrapper.unmount()
    }
  })
})
