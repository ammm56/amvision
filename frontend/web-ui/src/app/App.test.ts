import { flushPromises, mount } from '@vue/test-utils'
import { expect, it, vi } from 'vitest'
import { defineComponent, h } from 'vue'
import { createPinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'

import { i18n } from '@/platform/i18n'
import PageLoading from '@/shared/ui/feedback/PageLoading.vue'
import App from './App.vue'

vi.mock('@/shells/auth/AuthShell.vue', () => ({ default: { template: '<main><slot /></main>' } }))
vi.mock('@/shells/workbench/WorkbenchShell.vue', () => ({ default: { template: '<main><slot /></main>' } }))

it('shows the first page after startup and reserves skeletons for in-app page changes', async () => {
  const startup = defineComponent(() => () => h('section', { class: 'startup-view' }))
  const firstPage = defineComponent(() => () => [h(PageLoading), h('p', 'First page')])
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', component: startup, meta: { shell: 'blank' } },
      { path: '/first', component: firstPage },
      { path: '/next', component: PageLoading },
    ],
  })
  await router.push('/')
  const wrapper = mount(App, {
    global: {
      plugins: [i18n, router, createPinia()],
      stubs: { ToastHost: true },
    },
  })
  try {
    expect(wrapper.find('.startup-view').exists()).toBe(true)
    await router.replace('/first')
    await flushPromises()
    expect(wrapper.find('.startup-view').exists()).toBe(false)
    expect(wrapper.find('.page-loading__skeleton').exists()).toBe(false)
    expect(wrapper.text()).toContain('First page')

    await router.replace('/first?tab=versions')
    await flushPromises()
    expect(wrapper.find('.page-loading__skeleton').exists()).toBe(false)

    await router.push('/next')
    await flushPromises()
    expect(wrapper.find('.page-loading__skeleton').exists()).toBe(false)
    await vi.waitFor(() => expect(wrapper.find('.page-loading__skeleton').exists()).toBe(true))
    expect(wrapper.find('.page-loading__skeleton').exists()).toBe(true)
  } finally {
    wrapper.unmount()
  }
})

it.each([
  { skipRouteProgress: true, cancel: false },
  { skipRouteProgress: false, cancel: false },
  { skipRouteProgress: false, cancel: true },
])('keeps the page visible while loading code and clears progress for %o', async ({ skipRouteProgress, cancel }) => {
  const firstPage = defineComponent(() => () => h('p', 'First page'))
  const nextPage = defineComponent(() => () => h('p', 'Next page'))
  let resolveSlow!: (component: typeof nextPage) => void
  const slowPage = new Promise<typeof nextPage>(resolve => { resolveSlow = resolve })
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/first', component: firstPage },
      { path: '/slow', component: () => slowPage, meta: { skipRouteProgress } },
      { path: '/next', component: nextPage },
    ],
  })
  await router.push('/first')
  const wrapper = mount(App, { global: { plugins: [i18n, router, createPinia()], stubs: { ToastHost: true } } })
  try {
    const pending = router.push('/slow')
    if (skipRouteProgress) {
      await new Promise(resolve => setTimeout(resolve, 175))
      expect(wrapper.find('.route-progress').exists()).toBe(false)
    } else {
      await vi.waitFor(() => expect(wrapper.find('.route-progress').exists()).toBe(true))
    }
    expect(wrapper.text()).toContain('First page')
    if (cancel) {
      await router.replace('/first')
      await flushPromises()
      expect(wrapper.find('.route-progress').exists()).toBe(false)
    } else await router.push('/next')
    resolveSlow(nextPage)
    await pending
    await flushPromises()
    expect(wrapper.text()).toContain(cancel ? 'First page' : 'Next page')
    expect(wrapper.find('.route-progress').exists()).toBe(false)
  } finally {
    wrapper.unmount()
  }
})
