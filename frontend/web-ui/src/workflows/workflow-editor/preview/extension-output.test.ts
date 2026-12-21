import { mount } from '@vue/test-utils'
import { expect, it, vi } from 'vitest'
import { i18n } from '@/platform/i18n'
import WorkflowNodePreviewDisplay from '../components/WorkflowNodePreviewDisplay.vue'
import WorkflowPreviewNodeValues from '../components/WorkflowPreviewNodeValues.vue'
import type { WorkflowPreviewRun } from '../types'
import { useWorkflowPreviewDisplays } from './useWorkflowPreviewDisplays'
import { inlineOutput } from './extension-output'

vi.mock('@/platform/extensions/runtime', () => ({
  extensionCatalog: { value: { nodes: [{ node_type_id: 'measure', node_pack_id: 'gauge', output_ports: [{ name: 'reading' }] }] } },
  resolveContribution: (kind: string, nodeType: string) =>
    nodeType === 'measure' ? { kind, nodeType, packId: 'gauge', backendDigest: 'active' } : null,
}))
vi.mock('@/platform/extensions/ExtensionOutlet.vue', () => ({
  default: { props: ['snapshot', 'binding'], template: '<output :data-kind="binding.kind" :data-run="snapshot.runId">{{ snapshot.payload.value.mm }}</output>' },
}))

const source = { package_digests: { gauge: 'active' } }
const value = { kind: 'inline', value: { mm: 21.25, bias_mm: 1.25 } }
const item = { node_id: 'n', node_type_id: 'measure', output_port: 'reading', value }
const global = { plugins: [i18n] }

it('shows the selected result with raw JSON and drops it if its execution has no matching digest', async () => {
  const run = { ...source, preview_run_id: 'r', values: [item] } as unknown as WorkflowPreviewRun
  const wrapper = mount(WorkflowPreviewNodeValues, { props: { run, nodeId: 'n' }, global })
  expect(wrapper.get('[data-kind=resultView]').text()).toBe('21.25')
  await wrapper.setProps({ run: { ...run, package_digests: { gauge: 'old' } } })
  expect(wrapper.find('output').exists()).toBe(false)
  expect(wrapper.get('pre').text()).toContain('21.25')
  wrapper.unmount()
})

it.each([
  [{}, item], [{ package_digests: { other: 'active' } }, item],
  [source, { ...item, output_port: 'unknown' }], [source, { ...item, stale: true }],
  [source, { ...item, value: { kind: 'json', blob_id: 'blob' } }],
  [source, { ...item, value: { ...value, reference_scope: 'execution' } }],
] as const)('never issues an unowned, stale or referenced result to a script', (run, output) => {
  expect(inlineOutput(run, output, true)).toBeNull()
})

it('dispatches a matched output to the preview canvas or the matching live worker result', async () => {
  const displays = useWorkflowPreviewDisplays()
  const output = { nodeId: 'n', nodeTypeId: 'measure', outputName: 'reading', payload: { type: 'value-preview', value: value.value } }
  await displays.refreshDisplayOutputs({ ...source, project_id: 'p', preview_run_id: 'preview' }, [output])
  const display = () => displays.getPreviewNodeDisplay('n')!
  const wrapper = mount(WorkflowNodePreviewDisplay, { props: { display: display(), tooltip: '', fallbackTitle: '' }, global })
  expect(wrapper.get('[data-kind=previewDisplay][data-run=preview]').text()).toBe('21.25')
  await displays.refreshDisplayOutputs({ ...source, project_id: 'p', workflow_run_id: 'live' }, [output])
  await wrapper.setProps({ display: display() })
  expect(wrapper.get('[data-kind=resultView][data-run=live]').text()).toBe('21.25')
  await displays.refreshDisplayOutputs({ project_id: 'p' }, [output])
  await wrapper.setProps({ display: display() })
  expect(wrapper.find('output').exists()).toBe(false)
  expect(wrapper.get('pre').text()).toContain('21.25')
  wrapper.unmount()
  displays.revokePreviewImageObjectUrls()
})
