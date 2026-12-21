import { mount } from '@vue/test-utils'
import { defineComponent, h, inject, ref } from 'vue'
import { expect, it, vi } from 'vitest'
import { controlPreviewNode } from '../services/workflow-preview-session.service'
import { PreviewSubmissionUncertainError } from '../services/preview-review'
import { extensionPreviewKey, useExtensionPreview, validControl } from './useExtensionPreview'
import type { WorkflowNodeParameterView } from '../parameters/useWorkflowNodeParameters'
import type { ExtensionEditorContext } from '../parameters/extension-edit'
import type { WorkflowPreviewRun } from '../types'

vi.mock('@/app/stores/session.store', () => ({ useSessionStore: () => ({ hasScopes: () => true }) }))
vi.mock('@/platform/extensions/runtime', () => ({ resolveContribution: () => ({ packId: 'demo' }) }))
vi.mock('../services/workflow-preview-session.service', () => ({ controlPreviewNode: vi.fn() }))

it('accepts only explicitly allowed scalar controls', () => {
  expect(validControl([], {})).toBe(false)
  expect(validControl(['a'], { a: 0 })).toBe(true)
  for (const value of [null, {}, [], NaN, Infinity, 't'.repeat(129)]) expect(validControl(['a'], { a: value })).toBe(false)
  expect(validControl(['a'], { b: 2 })).toBe(false)
})

it('pins controls to the reviewed view and run, then revokes pending replies on a draft change', async () => {
  const run = { session_id: 'sid', preview_run_id: 'rid', document_revision: 'doc', state: 'running' } as WorkflowPreviewRun
  const view = {
    node: { node_id: 'node', node_type_id: 'demo.node', enabled: true, parameters: { value: 2 } },
    definition: { node_pack_id: 'demo', metadata: { requires_preview_review: true, preview_control_fields: ['gain'] } },
  } as unknown as WorkflowNodeParameterView
  const editor = { revision: 'doc', readonly: false } as ExtensionEditorContext
  const revision = ref(1)
  const start = vi.fn().mockResolvedValue(run)
  const cancel = vi.fn()
  const read = () => inject(extensionPreviewKey)!
  let api!: ReturnType<typeof read>
  const child = defineComponent({ setup() { api = read(); return () => null } })
  const wrapper = mount(defineComponent({ setup() {
    useExtensionPreview({ run: () => run, start, display: () => null, disabled: () => false,
      cancelling: () => false, cancel, reset: vi.fn(), revision: () => revision.value, report: vi.fn() })
    return () => h(child)
  } }))
  const key = Symbol()
  const call = (name: string, payload: unknown, owner = key) => api.action(owner, view, editor, undefined, name, payload)
  expect(await call('preview.start', { expected: 'other' })).toEqual({ status: 'conflict' })
  expect(await call('preview.start', { expected: 'doc' })).toEqual({ status: 'accepted', runId: 'rid' })
  expect(start).toHaveBeenCalledWith(expect.objectContaining({ targetNodeId: 'node', nodePreviewParameters: { value: 2 } }))
  const body = { runId: 'rid', revision: 1, parameters: { gain: 4 } }
  expect(await call('preview.control', body, Symbol())).toEqual({ status: 'conflict' })
  expect(await call('preview.control', { ...body, runId: 'stale' })).toEqual({ status: 'conflict' })
  expect(await call('preview.control', { ...body, parameters: { unknown: true } })).toEqual({ status: 'invalid' })
  vi.mocked(controlPreviewNode).mockResolvedValueOnce({ revision: 1 }).mockResolvedValueOnce({ revision: 2 })
  expect(await call('preview.control', body)).toEqual({ status: 'accepted', revision: 1 })
  expect(await call('preview.control', body)).toEqual({ status: 'invalid' })
  const late = call('preview.control', { ...body, revision: 2 })
  revision.value++
  expect(await late).toEqual({ status: 'conflict' })
  expect(cancel).toHaveBeenCalledOnce()
  expect(api.snapshot(key)).toBeNull()
  start.mockRejectedValueOnce(new PreviewSubmissionUncertainError('pending'))
  expect(await call('preview.start', { expected: 'doc' })).toEqual({ status: 'unknown', requestId: 'pending' })
  expect(api.snapshot(key)).toBeNull()
  wrapper.unmount()
})
