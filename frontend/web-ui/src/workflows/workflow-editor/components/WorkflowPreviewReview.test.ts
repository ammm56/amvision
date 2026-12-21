import { mount } from '@vue/test-utils'
import { nextTick } from 'vue'
import { describe, it, expect, vi } from 'vitest'
import type { PreviewSubmission } from '../services/preview-review'
import WorkflowPreviewReview from './WorkflowPreviewReview.vue'

vi.mock('@/platform/extensions/runtime', () => ({
  extensionCatalog: { value: null },
  resolveContribution: (_: string, type: string) => type === 'sample' ?
    { packId: 'pack', uiDigest: 'ui', backendDigest: 'backend' } : null,
}))
vi.mock('@/platform/i18n', () => ({ useTranslation: () => ({ t: (key: string) => key }) }))
vi.mock('@/platform/extensions/ExtensionOutlet.vue', () => ({ default: {
  name: 'ExtensionOutlet', props: ['binding', 'snapshot'], emits: ['ready', 'error'], render: () => null,
} }))
vi.mock('@/shared/ui/components/ConfirmDialog.vue', () => ({ default: {
  name: 'ConfirmDialog', props: ['confirmDisabled'], emits: ['confirm', 'cancel'],
  setup: (_: unknown, { slots }: { slots: Record<string, () => unknown> }) => () => slots.default?.(),
} }))

const run = {
  template: { nodes: ['first', 'second'].map(node_id => ({ node_id, node_type_id: 'sample', parameters: { count: 6 } })) },
  execution_scope: { kind: 'node', target_node_id: 'second' },
} as unknown as PreviewSubmission
const review = {
  nodes: { first: 'sample', second: 'sample' }, required: true, review_digest: 'review',
  execution: { packages: { pack: { content_sha256: 'backend' } } }, ui: { pack: 'ui' },
}
describe('preview approval', () => {
  it('requires every upstream view to load and a separate human confirmation', async () => {
    const wrapper = mount(WorkflowPreviewReview, { props: { review, run } })
    const dialog = wrapper.findComponent({ name: 'ConfirmDialog' })
    const [first, second] = wrapper.findAllComponents({ name: 'ExtensionOutlet' })
    first!.vm.$emit('ready')
    await nextTick()
    expect(dialog.props('confirmDisabled')).toBe(true)
    dialog.vm.$emit('confirm')
    expect(wrapper.emitted('finish')).toBeUndefined()
    second!.vm.$emit('ready')
    await nextTick()
    expect(dialog.props('confirmDisabled')).toBe(false)
    expect(wrapper.emitted('finish')).toBeUndefined()
    dialog.vm.$emit('confirm')
    expect(wrapper.emitted('finish')).toEqual([[true]])
    first!.vm.$emit('error', 'revoked')
    await nextTick()
    expect(dialog.props('confirmDisabled')).toBe(true)
    wrapper.unmount()
  })
  it('rejects mismatched UI identity before loading any code', () => {
    const wrapper = mount(WorkflowPreviewReview, { props: { review: { ...review, ui: { pack: 'changed' } }, run } })
    expect(wrapper.findAllComponents({ name: 'ExtensionOutlet' })).toHaveLength(0)
    expect(wrapper.find('[role="alert"]').exists()).toBe(true)
    wrapper.unmount()
  })
})
