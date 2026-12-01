import { flushPromises, mount } from '@vue/test-utils'
import { expect, it, vi } from 'vitest'
import { defineComponent, h } from 'vue'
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
      plugins: [i18n, router],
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
    expect(wrapper.find('.page-loading__skeleton').exists()).toBe(true)
  } finally {
    wrapper.unmount()
  }
})
