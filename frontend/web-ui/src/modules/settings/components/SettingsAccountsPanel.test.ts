import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia, type Pinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { useSessionStore } from '@/app/stores/session.store'
import { i18n, setI18nLocale } from '@/platform/i18n'
import ResourceMenu from '@/shared/ui/components/ResourceMenu.vue'
import { createLocalAuthUser, createLocalAuthUserToken, listLocalAuthUsers, listLocalAuthUserTokens, resetLocalAuthUserPassword, updateLocalAuthUser } from '../services/local-auth-management.service'
import SettingsAccountsPanel from './SettingsAccountsPanel.vue'

vi.mock('vue-router', () => ({ useRouter: () => ({ replace: vi.fn() }) }))

vi.mock('../services/local-auth-management.service', () => ({
  createLocalAuthUser: vi.fn(),
  createLocalAuthUserToken: vi.fn(),
  deleteLocalAuthUser: vi.fn(),
  listLocalAuthUserTokens: vi.fn().mockResolvedValue([]),
  listLocalAuthUsers: vi.fn().mockResolvedValue([
    {
      user_id: 'user-amvar',
      provider_kind: 'local',
      username: 'amvar',
      display_name: 'amvar',
      principal_type: 'user',
      project_ids: [],
      scopes: ['*'],
      is_active: true,
      created_at: '2026-08-02T00:00:00Z',
      updated_at: '2026-08-02T00:00:00Z',
      last_login_at: null,
    },
  ]),
  resetLocalAuthUserPassword: vi.fn(),
  revokeLocalAuthUserToken: vi.fn(),
  updateLocalAuthUser: vi.fn(),
}))

describe('SettingsAccountsPanel', () => {
  let pinia: Pinia

  beforeEach(() => {
    pinia = createPinia()
    setActivePinia(pinia)
    setI18nLocale('zh-CN')
    useSessionStore().$patch({
      accessToken: 'test-token',
      currentUser: {
        principal_id: 'user-amvar',
        principal_type: 'user',
        project_ids: [],
        scopes: ['*'],
        username: 'amvar',
        display_name: 'amvar',
      },
    })
  })

  it('keeps refresh available and protects the only amvar user', async () => {
    const wrapper = mount(SettingsAccountsPanel, { global: { plugins: [pinia, i18n] } })
    await flushPromises()

    const buttons = wrapper.findAll('button')
    const refreshButton = buttons.find((button) => button.text().trim() === '刷新')
    const actions = wrapper.getComponent(ResourceMenu).props('items')

    expect(refreshButton?.attributes('disabled')).toBeUndefined()
    expect(actions).toEqual([expect.objectContaining({ id: 'toggle', disabled: true }), expect.objectContaining({ id: 'delete', disabled: true, danger: true })])
    expect(wrapper.text()).not.toContain('唯一的 amvar 用户不能禁用或删除')

    wrapper.unmount()
  })

  it('creates a user with only the selected projects, including selections hidden by search', async () => {
    useSessionStore().bootstrap = { visible_projects: [
      { project_id: 'project-a', display_name: '测试项目' }, { project_id: 'project-b', display_name: '测试项目' },
    ] } as NonNullable<ReturnType<typeof useSessionStore>['bootstrap']>
    const [admin] = await listLocalAuthUsers()
    vi.mocked(createLocalAuthUser).mockResolvedValueOnce({ user: { ...admin!, user_id: 'new-user', project_ids: ['project-a'] } })
    const wrapper = mount(SettingsAccountsPanel, { global: { plugins: [pinia, i18n] } })
    await flushPromises()
    await wrapper.findAll('button').find(button => button.text().trim() === '创建用户')!.trigger('click')
    await wrapper.get('.settings-account-form input').setValue('test-user')
    const confirm = wrapper.get('.confirm-dialog__actions .ui-button--primary')
    expect(confirm.attributes('disabled')).toBeDefined()
    const projectPicker = wrapper.get('.access-projects')
    expect(projectPicker.text()).toContain('project-a')
    await projectPicker.get('input[value="project-a"]').setValue(true)
    await projectPicker.get('input[type=search]').setValue('not found')
    expect(projectPicker.text()).toContain('没有匹配的项目')
    expect(projectPicker.text()).toContain('已选 1 个项目')
    await projectPicker.findAll('input[type=radio]')[1]!.setValue(true)
    expect(projectPicker.find('input[type=search]').exists()).toBe(false)
    await projectPicker.findAll('input[type=radio]')[0]!.setValue(true)
    await projectPicker.get('button[aria-label="清除项目搜索"]').trigger('click')
    expect(projectPicker.get<HTMLInputElement>('input[value="project-a"]').element.checked).toBe(true)
    expect(confirm.attributes('disabled')).toBeDefined()
    await wrapper.get('.settings-account-form input[type=password]').setValue('q')
    expect(confirm.attributes('disabled')).toBeUndefined()
    await confirm.trigger('click')
    await flushPromises()
    expect(createLocalAuthUser).toHaveBeenCalledWith(expect.objectContaining({ project_ids: ['project-a'], password: 'q' }))
    wrapper.unmount()
  })

  it('keeps previously assigned projects in edit mode even if they are absent from the visible catalog', async () => {
    const [admin] = await listLocalAuthUsers()
    const existing = { ...admin!, user_id: 'existing-user', username: 'existing-user', project_ids: ['project-missing'] }
    vi.mocked(listLocalAuthUsers).mockResolvedValueOnce([existing]).mockResolvedValueOnce([existing])
    vi.mocked(updateLocalAuthUser).mockResolvedValueOnce(existing)
    const wrapper = mount(SettingsAccountsPanel, { global: { plugins: [pinia, i18n] } })
    await flushPromises()
    await wrapper.findAll('button').find(button => button.text().trim() === '编辑权限')!.trigger('click')
    const project = wrapper.get<HTMLInputElement>('.access-projects input[value="project-missing"]')
    const confirm = wrapper.get('.confirm-dialog__actions .ui-button--primary')
    expect(project.element.checked).toBe(true)
    await project.setValue(false)
    expect(confirm.attributes('disabled')).toBeDefined()
    await wrapper.findAll('.access-projects input[type=radio]')[1]!.setValue(true)
    await confirm.trigger('click')
    await flushPromises()
    expect(updateLocalAuthUser).toHaveBeenCalledWith(existing.user_id, expect.objectContaining({ project_ids: [] }), existing.updated_at)
    wrapper.unmount()
  })

  it('shows expired tokens and disables mutations for a read-only account', async () => {
    const session = useSessionStore()
    session.currentUser = { ...session.currentUser!, scopes: ['auth:read'] }
    vi.mocked(listLocalAuthUserTokens).mockResolvedValueOnce([{
      token_id: 'token-1', user_id: 'user-amvar', token_name: 'old token',
      expires_at: '2025-01-01T00:00:00Z', created_at: '2024-01-01T00:00:00Z',
    }])
    const wrapper = mount(SettingsAccountsPanel, { global: { plugins: [pinia, i18n] } })
    await flushPromises()

    expect(wrapper.text()).toContain('当前账号只有查看权限')
    expect(wrapper.get('.settings-account-token-table').text()).toContain('已过期')
    expect(wrapper.get('.settings-account-token-table .ui-button--row-danger').attributes('disabled')).toBeDefined()
    expect(wrapper.get('.settings-account-password button').attributes('disabled')).toBeDefined()
    wrapper.unmount()
  })

  it('reads back an unconfirmed token request and prevents an automatic second write', async () => {
    vi.mocked(createLocalAuthUserToken).mockRejectedValueOnce(new TypeError('Connection lost'))
    vi.mocked(listLocalAuthUserTokens).mockClear()
    const wrapper = mount(SettingsAccountsPanel, { global: { plugins: [pinia, i18n] } })
    await flushPromises()
    await wrapper.get('.settings-account-section button').trigger('click')
    await wrapper.get('.confirm-dialog__actions .ui-button--primary').trigger('click')
    await flushPromises()

    expect(createLocalAuthUserToken).toHaveBeenCalledTimes(1)
    expect(listLocalAuthUserTokens).toHaveBeenCalledTimes(3)
    expect(wrapper.get('.settings-result-warning').text()).toContain('Token 明文无法回查')
    expect(wrapper.get('.settings-account-section button').attributes('disabled')).toBeDefined()
    wrapper.unmount()
  })

  it('copies the value of the matching authenticated user token only', async () => {
    const session = useSessionStore()
    session.$patch({
      loginState: 'auto-authenticated',
      credentialKind: 'user-token',
      currentUser: { auth_token_id: 'token-matching' },
    })
    const token = {
      token_id: 'token-matching', user_id: 'user-amvar', token_name: 'default',
      created_at: '2026-01-01T00:00:00Z',
    }
    vi.mocked(listLocalAuthUserTokens).mockResolvedValueOnce([
      token,
      { ...token, token_id: 'token-other' },
    ])
    const clipboard = Object.getOwnPropertyDescriptor(navigator, 'clipboard')
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText } })
    const wrapper = mount(SettingsAccountsPanel, { global: { plugins: [pinia, i18n] } })
    try {
      await flushPromises()
      const [matching, other] = wrapper.findAll<HTMLButtonElement>('.settings-account-token-name button')
      expect(matching!.element.disabled).toBe(false)
      expect(other!.element.disabled).toBe(true)
      await matching!.trigger('click')
      await flushPromises()
      expect(writeText).toHaveBeenCalledExactlyOnceWith('test-token')

      session.loginState = 'checking'
      await wrapper.vm.$nextTick()
      expect(matching!.element.disabled).toBe(true)
    } finally {
      wrapper.unmount()
      if (clipboard) Object.defineProperty(navigator, 'clipboard', clipboard)
      else Reflect.deleteProperty(navigator, 'clipboard')
    }
  })

  it('clears a cancelled password draft and sends reset only from the dialog', async () => {
    const [admin] = await listLocalAuthUsers()
    vi.mocked(resetLocalAuthUserPassword).mockClear().mockResolvedValueOnce(admin!)
    const wrapper = mount(SettingsAccountsPanel, { global: { plugins: [pinia, i18n] } })
    await flushPromises()
    const open = wrapper.get('.settings-account-password button')
    await open.trigger('click')
    await wrapper.get('.confirm-dialog input[type=password]').setValue('discard-this')
    await wrapper.get('[data-confirm-cancel]').trigger('click')
    expect(resetLocalAuthUserPassword).not.toHaveBeenCalled()

    await open.trigger('click')
    const password = wrapper.get<HTMLInputElement>('.confirm-dialog input[type=password]')
    const confirm = wrapper.get('.confirm-dialog__actions .ui-button--primary')
    expect(password.element.value).toBe('')
    expect(confirm.attributes('disabled')).toBeDefined()
    await password.setValue('p')
    expect(confirm.attributes('disabled')).toBeUndefined()
    await confirm.trigger('click')
    await flushPromises()
    expect(resetLocalAuthUserPassword).toHaveBeenCalledExactlyOnceWith('user-amvar', {
      new_password: 'p', revoke_sessions: true, revoke_user_tokens: false,
    })
    wrapper.unmount()
  })
})
