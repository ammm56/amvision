import { createPinia } from 'pinia'
import { flushPromises } from '@vue/test-utils'
import { expect, it, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'
import type { CurrentUser } from '@/shared/contracts'
import { registerRouterGuards } from './guards'
import { useSessionStore } from '../stores/session.store'

it('opens a permitted page while permission revalidation is pending and redirects on revocation', async () => {
  const pinia = createPinia()
  const session = useSessionStore(pinia)
  session.isInitialized = true
  session.accessToken = 'active-session'
  session.currentUser = {
    principal_id: 'operator',
    principal_type: 'user',
    scopes: ['models:read', 'tasks:read'],
    project_ids: ['project-1'],
    allowed_pages: ['projects', 'models', 'tasks'],
  } as CurrentUser
  const component = { template: '<div />' }
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/projects', component },
      { path: '/models', component, meta: { requiredScopes: ['tasks:read'] } },
      { path: '/forbidden', component, meta: { requiresAuth: false } },
      { path: '/login', component, meta: { requiresAuth: false } },
    ],
  })
  let finishRefresh!: () => void
  const refresh = vi.spyOn(session, 'refreshPermissions').mockImplementation(() =>
    new Promise<void>(resolve => {
      finishRefresh = () => {
        session.currentUser = { ...session.currentUser!, scopes: ['models:read'] }
        resolve()
      }
    }))
  await router.push('/projects')
  registerRouterGuards(router, pinia)
  await router.push('/models')
  expect(router.currentRoute.value.path).toBe('/models')
  expect(refresh).toHaveBeenCalledWith({ background: true })
  finishRefresh()
  await flushPromises()
  expect(router.currentRoute.value.path).toBe('/forbidden')

  await router.push('/projects')
  session.clearForAuthFailure()
  await flushPromises()
  expect(router.currentRoute.value.path).toBe('/login')
})
