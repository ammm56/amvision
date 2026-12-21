import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { defineComponent } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'
import { afterEach, expect, it, vi } from 'vitest'
import { registerRouterGuards } from '@/app/router/guards'
import { resolvePostAuthenticationRoute } from '@/app/startup/startup-route'
import { useProjectStore } from '@/app/stores/project.store'
import { useSessionStore } from '@/app/stores/session.store'
import { canAccessPath } from '@/platform/auth/page-access'
import { i18n } from '@/platform/i18n'
import AppSidebar from '@/shells/workbench/components/AppSidebar.vue'
import ExtensionPage from './ExtensionPage.vue'
import { extensionPages, refreshExtensions } from './runtime'

vi.mock('./runtime', async () => {
  const { ref } = await import('vue')
  return {
    extensionPages: ref([]),
    extensionError: ref(''),
    refreshExtensions: vi.fn().mockResolvedValue(true),
    resolvePage: (packId: string, pageId: string) => ({
      key: packId + '.' + pageId, page: pageId === 'picker' ? { panel: 'deployments.select' } : {},
    }),
  }
})
vi.mock('./ExtensionOutlet.vue', () => ({
  default: {
    props: ['snapshot', 'binding'],
    emits: ['dirty'],
    template: '<button class="mounted" @click="$emit(\'dirty\', true)">{{snapshot.pageId}} / {{snapshot.projectId}}</button>',
  },
}))

const target = '/extensions/example.test/first'
async function setup() {
  const pinia = createPinia()
  const session = useSessionStore(pinia)
  session.$patch({
    accessToken: 'active', isInitialized: true,
    currentUser: {
      principal_id: 'u', principal_type: 'user', scopes: ['workflows:read', 'models:read'],
      project_ids: ['p', 'q'], allowed_pages: ['custom-nodes', 'projects'],
    },
  })
  useProjectStore(pinia).$patch({ selectedProjectId: 'p', projects: [{ project_id: 'p' }, { project_id: 'q' }] })
  vi.spyOn(session, 'refreshPermissions').mockResolvedValue()
  const pages = extensionPages.value
  pages.splice(0, pages.length,
    { packId: 'example.test', id: 'first', title: 'First', scopes: ['models:read'] },
    { packId: 'example.test', id: 'second', title: 'Second', scopes: [] },
    { packId: 'example.test', id: 'picker', title: 'Picker', scopes: ['models:read'] },
    { packId: 'example.test', id: 'hidden', title: 'Hidden', scopes: ['tasks:read'] })
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/extensions/:packId/:pageId', name: 'extension-page', component: ExtensionPage },
      { path: '/projects', component: { template: '<span />' } },
      { path: '/forbidden', component: { template: '<span />' }, meta: { requiresAuth: false } },
    ],
  })
  registerRouterGuards(router, pinia)
  await router.push(target)
  const wrapper = mount(defineComponent({
    components: { AppSidebar }, template: '<AppSidebar :collapsed="false" /><router-view />',
  }), { global: { plugins: [pinia, i18n, router], stubs: { UserMenu: true } } })
  await flushPromises()
  return { session, router, wrapper, pages }
}

afterEach(() => vi.restoreAllMocks())

it('checks the refreshed catalog on direct access and filters navigation by page and scopes', async () => {
  const { session, router, wrapper } = await setup()
  expect(refreshExtensions).toHaveBeenCalled()
  expect(wrapper.get('.extension-page .page-header h1').text()).toBe('First')
  expect(wrapper.get('.mounted').text()).toBe('first / p')
  expect(wrapper.get('a[href="' + target + '"]').text()).toContain('First')
  expect(wrapper.text()).not.toContain('Hidden')
  expect(wrapper.text()).not.toContain('Picker')
  await router.push('/extensions/example.test/picker')
  expect(router.currentRoute.value.path).toBe('/forbidden')
  expect((await resolvePostAuthenticationRoute({
    explicitRedirect: target, user: session.currentUser, preference: { mode: 'projects' },
  })).path).toBe(target)
  expect(canAccessPath(session.currentUser, '/extensions/example.test/a%2Fb')).toBe(false)
  await router.push('/extensions/example.test/hidden')
  expect(router.currentRoute.value.path).toBe('/forbidden')
  await router.push('/extensions/unknown/absent')
  expect(router.currentRoute.value.path).toBe('/forbidden')
  session.currentUser!.allowed_pages = ['projects']
  await router.push(target)
  expect(router.currentRoute.value.path).toBe('/forbidden')
  wrapper.unmount()
})

it('guards unsaved page changes and unmounts on revocation without requiring consent', async () => {
  const { wrapper, router, pages } = await setup()
  const ask = vi.spyOn(window, 'confirm').mockReturnValue(false)
  await wrapper.get('.mounted').trigger('click')
  const unload = new Event('beforeunload', { cancelable: true })
  window.dispatchEvent(unload)
  expect(unload.defaultPrevented).toBe(true)
  await wrapper.get('.ui-select__button').trigger('click')
  await wrapper.findAll('.ui-select__option').find(item => item.text() === 'q')!.trigger('click')
  expect(wrapper.get('.mounted').text()).toBe('first / p')
  expect(ask).toHaveBeenCalledOnce()
  await router.push('/extensions/example.test/second')
  expect(router.currentRoute.value.path).toBe(target)
  await router.push('/projects')
  expect(router.currentRoute.value.path).toBe(target)
  ask.mockReturnValue(true)
  await router.push('/extensions/example.test/second')
  expect(wrapper.get('.mounted').text()).toBe('second / p')
  await wrapper.get('.mounted').trigger('click')
  pages.splice(0)
  await flushPromises()
  expect(wrapper.find('.mounted').exists()).toBe(false)
  ask.mockReturnValue(false)
  await router.push('/projects')
  expect(router.currentRoute.value.path).toBe('/projects')
  wrapper.unmount()
  expect(window.dispatchEvent(new Event('beforeunload', { cancelable: true }))).toBe(true)
})

it('removes both menu and page after losing a required business scope', async () => {
  const { session, wrapper } = await setup()
  session.currentUser!.scopes = ['workflows:read']
  await flushPromises()
  expect(wrapper.find('.mounted').exists()).toBe(false)
  expect(wrapper.find('a[href="' + target + '"]').exists()).toBe(false)
  expect(wrapper.text()).toContain('Second')
  wrapper.unmount()
})
