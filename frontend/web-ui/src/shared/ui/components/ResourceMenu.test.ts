import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { afterEach, expect, it } from 'vitest'
import { DropdownMenuPortal } from 'reka-ui'
import ResourceMenu from './ResourceMenu.vue'

let wrapper: VueWrapper | undefined
afterEach(() => { wrapper?.unmount(); wrapper = undefined })

function renderMenu(disabled = false) {
  wrapper = mount(ResourceMenu, { attachTo: document.body, props: {
    label: '更多', disabled,
    items: [{ id: 'view', label: '查看' }, { id: 'delete', label: '删除', disabled: true, danger: true }],
  } })
  return wrapper
}

it('does not instantiate unopened menu containers, then opens by keyboard and restores focus', async () => {
  const menu = renderMenu()
  expect(menu.findComponent(DropdownMenuPortal).exists()).toBe(false)
  const trigger = menu.get('button')
  await trigger.trigger('keydown', { key: 'ArrowDown' })
  await flushPromises()
  expect(document.querySelector('[role="menu"]')).not.toBeNull()
  expect(trigger.attributes('aria-expanded')).toBe('true')
  document.querySelector('[role="menu"]')!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
  await flushPromises()
  expect(document.querySelector('[role="menu"]')).toBeNull()
  expect(trigger.attributes('aria-expanded')).toBe('false')
  expect(menu.emitted('action')).toBeUndefined()
})

it('emits the selected action once after closing, and can reopen with updated items', async () => {
  const menu = renderMenu()
  await menu.get('button').trigger('click')
  await flushPromises()
  const items = document.querySelectorAll<HTMLElement>('[role="menuitem"]')
  expect(items[1].getAttribute('data-disabled')).not.toBeNull()
  items[1].click()
  await flushPromises()
  expect(menu.emitted('action')).toBeUndefined()
  items[0].click()
  await flushPromises()
  expect(menu.emitted('action')).toEqual([['view']])
  expect(document.activeElement).toBe(menu.get('button').element)
  await menu.setProps({ items: [{ id: 'edit', label: '编辑' }] })
  await menu.get('button').trigger('click')
  await flushPromises()
  expect(document.querySelector('[role="menuitem"]')?.textContent).toBe('编辑')
  document.querySelector<HTMLElement>('[role="menuitem"]')!.click()
  await flushPromises()
  expect(menu.emitted('action')).toEqual([['view'], ['edit']])
})

it('keeps disabled triggers inactive', async () => {
  const menu = renderMenu(true)
  await menu.get('button').trigger('keydown', { key: 'ArrowDown' })
  await flushPromises()
  expect(menu.findComponent(DropdownMenuPortal).exists()).toBe(false)
  expect(menu.emitted('action')).toBeUndefined()
})
