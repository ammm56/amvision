import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import FilePicker from '@/shared/ui/components/FilePicker.vue'
import { messages } from '@/platform/i18n/messages'

function picker(accept: string) {
  return mount(FilePicker, {
    props: { label: 'Input', accept },
    global: { plugins: [createI18n({ legacy: false, locale: 'en-US', messages, missingWarn: false, fallbackWarn: false })] },
  })
}

describe('binary file selection', () => {
  it('shows type rejection without replacing the current file, then clears on successful retry',async()=>{
    const w=picker('application/octet-stream')
    try{
      const original=new File(['old'],'original.npy')
      await w.setProps({modelValue:original})
      const input=w.get('input[type=file]')
      Object.defineProperty(input.element,'files',{configurable:true,value:[new File(['tiff'],'depth.tiff',{type:'image/tiff'})]})
      await input.trigger('change')
      expect(w.get('[role=alert]').text()).toContain('depth.tiff')
      expect(w.get('[role=alert]').text()).toContain('application/octet-stream')
      expect(w.get('[role=alert]').text()).toContain('selection is unchanged')
      expect(input.attributes('aria-invalid')).toBe('true')
      expect(w.emitted('rejected')).toHaveLength(1)
      expect(w.emitted('change')).toBeUndefined()
      expect(w.text()).toContain('original.npy')
      const next=new File(['new'],'next.npy')
      Object.defineProperty(input.element,'files',{configurable:true,value:[next]})
      await input.trigger('change')
      expect(w.find('[role=alert]').exists()).toBe(false)
      expect(w.emitted('change')).toEqual([[next]])
    }finally{w.unmount()}
  })
  it('clears obsolete rejection on binding rule or value change and ignores disabled input',async()=>{
    const w=picker('application/octet-stream')
    const file=new File(['tiff'],'depth.tiff',{type:'image/tiff'})
    try{
      await w.trigger('drop',{dataTransfer:{files:[file]}})
      expect(w.find('[role=alert]').exists()).toBe(true)
      await w.setProps({accept:'image/tiff'})
      expect(w.find('[role=alert]').exists()).toBe(false)
      await w.setProps({disabled:true})
      await w.trigger('drop',{dataTransfer:{files:[file]}})
      expect(w.emitted('change')).toBeUndefined()
      await w.setProps({disabled:false,accept:'application/octet-stream'})
      await w.trigger('drop',{dataTransfer:{files:[file]}})
      await w.setProps({modelValue:new File(['next'],'next.npy')})
      expect(w.find('[role=alert]').exists()).toBe(false)
    }finally{w.unmount()}
  })
  it.each(['cloud.ply', 'cloud.pcd', 'cloud.xyz'])('accepts unclassified %s consistently with the upload MIME', async name => {
    const wrapper = picker('application/octet-stream')
    try {
      const file = new File(['data'], name)
      const input = wrapper.get('input[type=file]')
      expect(input.attributes('accept')).toBe('')
      Object.defineProperty(input.element, 'files', { value: [file] })
      await input.trigger('change')
      expect(wrapper.emitted('update:modelValue')).toEqual([[file]])
      expect(wrapper.emitted('change')).toEqual([[file]])
    } finally { wrapper.unmount() }
  })

  it.each([
    ['application/octet-stream', 'image/png', 'cloud.png', false],
    ['image/*', '', 'cloud.ply', false],
    ['image/*', 'image/png', 'cloud.png', true],
    ['.ply', '', 'cloud.PLY', true],
    ['.pcd', '', 'cloud.ply', false],
  ] as const)('keeps explicit filter %s for %s / %s', async (accept, type, name, allowed) => {
    const wrapper = picker(accept)
    try {
      const file = new File(['data'], name, { type })
      await wrapper.trigger('drop', { dataTransfer: { files: [file] } })
      expect(Boolean(wrapper.emitted('change'))).toBe(allowed)
    } finally { wrapper.unmount() }
  })
})
