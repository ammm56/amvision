import { mount } from '@vue/test-utils'
import { expect, it } from 'vitest'

import SearchField from './SearchField.vue'

it('passes search attributes to the input and restores focus when clearing', async () => {
  const wrapper = mount(SearchField, {
    attachTo: document.body,
    attrs: { class: 'list-search', 'aria-label': 'Search names', maxlength: 200 },
    props: {
      modelValue: '',
      clearLabel: 'Clear search',
      'onUpdate:modelValue': value => { void wrapper.setProps({ modelValue: value }) },
    },
  })

  const input = wrapper.get<HTMLInputElement>('input[type="search"]')
  expect(wrapper.classes()).toContain('list-search')
  expect(input.attributes('aria-label')).toBe('Search names')
  expect(input.attributes('maxlength')).toBe('200')

  await input.setValue('model')
  await wrapper.get('button[aria-label="Clear search"]').trigger('click')
  expect(input.element.value).toBe('')
  expect(document.activeElement).toBe(input.element)
  expect(wrapper.emitted('update:modelValue')).toEqual([['model'], ['']])
  wrapper.unmount()
})
