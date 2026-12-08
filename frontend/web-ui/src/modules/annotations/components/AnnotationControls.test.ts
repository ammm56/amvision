import { mount } from '@vue/test-utils'
import { afterEach, describe, expect, it } from 'vitest'
import { i18n } from '@/platform/i18n'
import AnnotationColorPicker from './AnnotationColorPicker.vue'
import AnnotationRangeSlider from './AnnotationRangeSlider.vue'

let wrapper: ReturnType<typeof mount> | undefined

afterEach(() => {
  wrapper?.unmount()
  wrapper = undefined
})

describe('AnnotationRangeSlider', () => {
  it('renders label, unit, track gradient percentage, and emits numeric value', async () => {
    wrapper = mount(AnnotationRangeSlider, {
      props: {
        modelValue: 20,
        min: 0,
        max: 100,
        step: 5,
        label: '画笔半径',
        unit: 'px',
      },
      global: { plugins: [i18n] },
    })

    expect(wrapper.text()).toContain('画笔半径')
    expect(wrapper.text()).toContain('20px')

    const input = wrapper.get('input[type="range"]')
    expect(input.attributes('style')).toContain('20%')
    expect(input.attributes('disabled')).toBeUndefined()

    await input.setValue('65')
    expect(wrapper.emitted('update:modelValue')).toEqual([[65]])
  })

  it('disables input when disabled is true', () => {
    wrapper = mount(AnnotationRangeSlider, {
      props: {
        modelValue: 50,
        min: 0,
        max: 100,
        label: '透明度',
        disabled: true,
      },
      global: { plugins: [i18n] },
    })

    expect(wrapper.get('input[type="range"]').attributes('disabled')).toBeDefined()
    expect(wrapper.classes()).toContain('is-disabled')
  })
})

describe('AnnotationColorPicker', () => {
  it('renders uppercase hex, opens preset popover, emits preset hex, and supports custom native input', async () => {
    wrapper = mount(AnnotationColorPicker, {
      props: {
        modelValue: '#00d992',
        ariaLabel: '类别颜色',
      },
      global: { plugins: [i18n] },
    })

    const trigger = wrapper.get('button.ann-color-trigger')
    expect(trigger.text()).toContain('#00D992')
    expect(document.body.querySelector('.ann-color-popover')).toBeNull()

    await trigger.trigger('click')
    const popover = document.body.querySelector('.ann-color-popover')
    expect(popover).not.toBeNull()
    expect(popover?.getAttribute('style')).toContain('top:')

    ;(popover?.querySelector('button[aria-label="#3385FF"]') as HTMLButtonElement | null)?.click()
    await wrapper.vm.$nextTick()
    expect(wrapper.emitted('update:modelValue')?.[0]).toEqual(['#3385FF'])
    expect(document.body.querySelector('.ann-color-popover')).toBeNull()

    await trigger.trigger('click')
    const nativeInput = document.body.querySelector('.ann-color-popover input[type="color"]') as HTMLInputElement
    nativeInput.value = '#ff00aa'
    nativeInput.dispatchEvent(new Event('input', { bubbles: true }))
    await wrapper.vm.$nextTick()
    expect(wrapper.emitted('update:modelValue')?.[1]).toEqual(['#ff00aa'])
  })
})
