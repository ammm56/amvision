import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, expect, it, vi } from 'vitest'
import { flushPromises } from '@vue/test-utils'
import { useWorkflowPreviewSession } from './useWorkflowPreviewSession'
import { PreviewSubmissionUncertainError } from '../services/preview-review'
import { useSessionStore } from '@/app/stores/session.store'
import type { WorkflowPreviewRunActionInput } from '../actions/useWorkflowEditorActions'

const io = vi.hoisted(() => ({ options: null as any, create: vi.fn(), submit: vi.fn(), release: vi.fn(), cancel: vi.fn(), upload: vi.fn(), close: vi.fn(), revision: '', pendingResources: 0, snapshot: null as any, connectError: '' }))
vi.mock('@/platform/extensions/runtime', () => ({
  extensionCatalog: { value: { nodes: [{ node_type_id: 'measure', node_pack_id: 'gauge', output_ports: [{ name: 'reading' }] }] } },
  resolveContribution: () => ({ packId: 'gauge', backendDigest: 'active' }),
}))
vi.mock('../services/workflow-preview-session.service', () => ({
  PREVIEW_FORMAT: 'amvision.workflow-preview-session.v1',
  createPreviewSession: io.create, submitPreviewSession: io.submit, releasePreviewSession: io.release, cancelPreviewSession: io.cancel,
  PreviewSessionConnection: class {
    constructor(public identity: any, options: any) { io.options = options }
    async connect() {
      if (io.connectError) { io.options.onConnection(false, io.connectError, true); throw new Error(io.connectError) }
      io.options.onEvent(event('session.snapshot', io.snapshot ?? { watermark: 0, run: null, nodes: [], displays: [] }, 0))
    }
    upload = io.upload
    close = io.close
    readBlob = vi.fn()
    resourceStatus = () => ({ pending: io.pendingResources, errors: [] })
  },
}))
const identity = { format_id: 'amvision.workflow-preview-session.v1', session_id: 'session', epoch: 'epoch', memory_limit_bytes: 1 }
const input = { projectId: 'p', application: { application_id: 'a' }, template: {}, inputBindings: {} } as WorkflowPreviewRunActionInput
function event(type: string, payload: object, seq: number) {
  return { ...identity, run_id: seq ? 'run' : null, document_revision: seq ? io.revision : null, type, payload, seq }
}
beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
  io.pendingResources = 0
  io.snapshot = null
  io.connectError = ''
  sessionStorage.clear()
  useSessionStore().currentUser = { principal_id: 'u' } as any
  io.create.mockResolvedValue(identity)
  io.release.mockResolvedValue(undefined)
  io.submit.mockImplementation(async (_sid, body) => {
    io.revision = body.document_revision
    io.options.onEvent(event('run.accepted', { run_id: 'run', document_revision: io.revision, state: 'accepted' }, 1))
    return { ...identity, run_id: 'run', state: 'accepted' }
  })
})

it('simulates only the selected entry, its downstream and required shared upstream', async () => {
  const session = useWorkflowPreviewSession()
  const nodes = ['detect', 'count', 'shared', 'left', 'right'].map(node_id => ({
    node_id, node_type_id: ['detect', 'count'].includes(node_id) ? 'core.event.trigger' : 'core.logic.delay',
    enabled: true, parameters: node_id === 'detect' ? { target_node_id: 'left' } : {},
  }))
  const edges = [['count', 'right'], ['shared', 'left'], ['shared', 'right']]
    .map(([source_node_id, target_node_id]) => ({ source_node_id, target_node_id }))
  const template = { ...input.template, nodes, edges } as WorkflowPreviewRunActionInput['template']
  await session.execute({ ...input, template, executionScope: { kind: 'entry-v1', entryId: 'detect' } },
    session.begin({ projectId: 'p', applicationId: 'a' }))
  expect(io.submit.mock.calls[0]![1].execution_scope).toEqual({ kind: 'entry-v1', entry_id: 'detect' })
  expect(nodes.filter(node => session.inScope(node.node_id)).map(node => node.node_id)).toEqual(['detect', 'shared', 'left'])
  session.reset()
})

it('clears old values and marks old displays stale on HTTP acceptance before WebSocket delivery', async () => {
  const session = useWorkflowPreviewSession(), feedback = vi.fn()
  const begin = () => session.begin({ projectId: 'p', applicationId: 'a' })
  session.setFeedback(feedback)
  await session.execute(input, begin())
  const old = { run_id: 'run', document_revision: io.revision, state: 'succeeded' }
  const snapshot = {
    watermark: 2, run: old, nodes: [{ invocation_id: 'n', node_id: 'n' }],
    values: [{ node_id: 'n', output_port: 'reading', value: { kind: 'inline', value: 10 } }],
    displays: [{ node_id: 'n', output_port: 'body', payload: { type: 'value-preview', value: 10 } }],
  }
  io.options.onEvent(event('session.snapshot', snapshot, 2))
  await flushPromises()
  expect(session.lastPreviewRun.value?.values).toHaveLength(1)
  feedback.mockClear()
  io.submit.mockImplementationOnce(async (_sid, body) => {
    io.revision = body.document_revision
    return { ...identity, run_id: 'second', state: 'accepted' }
  })
  const result = await session.execute(input, begin())
  expect(result).toMatchObject({ preview_run_id: 'second', state: 'accepted', node_records: [], values: [] })
  expect(feedback).toHaveBeenCalledExactlyOnceWith(result, expect.objectContaining({ markStale: true }))
  expect(sessionStorage.length).toBe(1)
  io.options.onEvent({ ...event('session.snapshot', snapshot, 2), document_revision: null })
  expect(session.lastPreviewRun.value?.preview_run_id).toBe('second')
  await session.retry()
  expect(feedback.mock.calls.at(-1)![0].node_records[0].stale).toBe(true)
  const accepted = { run_id: 'second', document_revision: io.revision, state: 'accepted', package_digests: { gauge: 'active' } }
  io.options.onEvent({ ...event('run.accepted', accepted, 3), run_id: 'second' })
  expect(session.lastPreviewRun.value?.package_digests).toEqual({ gauge: 'active' })
  expect(feedback.mock.calls.filter(([, options]) => options.markStale)).toHaveLength(1)
  const finished = { ...event('run.finished', { status: 'succeeded' }, 4), run_id: 'second' }
  io.options.onEvent(finished)
  expect(session.lastPreviewRun.value?.state).toBe('succeeded')
  session.reset()
})

it('uses matching terminal events after a lost HTTP response and never reuses an earlier run', async () => {
  const session = useWorkflowPreviewSession()
  const begin = () => session.begin({ projectId: 'p', applicationId: 'a' })
  const lost = new PreviewSubmissionUncertainError('request')
  io.submit.mockImplementationOnce(async (_sid, body) => {
    io.revision = body.document_revision
    io.options.onEvent(event('run.accepted', { run_id: 'run', document_revision: io.revision, state: 'accepted' }, 1))
    io.options.onEvent(event('run.finished', { status: 'succeeded' }, 2))
    throw lost
  }).mockRejectedValueOnce(lost)
  expect((await session.execute(input, begin()))?.state).toBe('succeeded')
  await expect(session.execute(input, begin())).rejects.toBe(lost)
  expect(io.submit).toHaveBeenCalledTimes(2)
  session.reset()
})

it('delivers regular inline outputs after completion only for the package that ran', async () => {
  const session = useWorkflowPreviewSession(), feedback = vi.fn()
  session.setFeedback(feedback)
  const reading = { mm: 21.25, bias_mm: 1.25 }
  const item = { node_id: 'n', node_type_id: 'measure', output_port: 'reading', value: { kind: 'inline', value: reading } }
  await session.execute(input, session.begin({ projectId: 'p', applicationId: 'a' }))
  feedback.mockClear()
  io.options.onEvent(event('value.updated', item, 2))
  expect(feedback).not.toHaveBeenCalled()
  const run = { run_id: 'run', document_revision: io.revision, state: 'succeeded', package_digests: { gauge: 'active' } }
  io.options.onEvent(event('session.snapshot', { watermark: 3, run, nodes: [], values: [item], displays: [] }, 3))
  await flushPromises()
  expect(feedback).toHaveBeenCalledOnce()
  io.options.onEvent(event('value.updated', item, 4))
  await flushPromises()
  expect(feedback).toHaveBeenCalledTimes(2)
  expect(feedback.mock.calls[1]![0].node_records[0].outputs.reading).toEqual({ type: 'value-preview', value: reading })
  session.reset()
})

it('shows node display before the graph finishes and ignores duplicate events', async () => {
  const session = useWorkflowPreviewSession(), feedback = vi.fn()
  session.setFeedback(feedback)
  await session.execute(input, session.begin({ projectId: 'p', applicationId: 'a' }))
  io.options.onEvent(event('run.started', {}, 2))
  const display = event('display.updated', { node_id: 'n', node_type_id: 'core.value-preview', output_port: 'preview', payload: { type: 'value-preview', value: 0 } }, 3)
  io.options.onEvent(display)
  io.options.onEvent(display)
  await flushPromises()
  expect(session.previewing.value).toBe(true)
  const updates = feedback.mock.calls.filter(call => !call[1]?.markStale)
  expect(updates).toHaveLength(1)
  expect(updates[0]![0].node_records[0].outputs.preview.value).toBe(0)
  expect(updates[0]![1].incremental).toBe(true)
  session.reset()
})
it('sends the local display only in the explicit input scope',async()=>{
  const session=useWorkflowPreviewSession(),inputDisplay={region:{roi_id:'area',rois:[]}}
  await session.execute({...input,executionScope:{kind:'node-input',targetNodeId:'fit',inputPort:'cloud',inputDisplay}},session.begin({projectId:'p',applicationId:'a'}))
  expect(io.submit.mock.calls[0]![1].execution_scope).toEqual({kind:'node-input',target_node_id:'fit',input_port:'cloud',input_display:inputDisplay})
  session.reset()
})

it('keeps successful execution separate from display loading failures', async () => {
  const session = useWorkflowPreviewSession(), feedback = vi.fn().mockImplementation((_run, options) => options?.markStale ? Promise.resolve() : Promise.reject(new Error('decode')))
  session.setFeedback(feedback)
  await session.execute(input, session.begin({ projectId: 'p', applicationId: 'a' }))
  io.options.onEvent(event('display.updated', { node_id: 'n', output_port: 'preview', payload: { type: 'value-preview', value: false } }, 2))
  await flushPromises()
  io.options.onEvent(event('run.finished', { status: 'succeeded' }, 3))
  await flushPromises()
  expect(session.lastPreviewRun.value?.state).toBe('succeeded')
  expect(session.previewing.value).toBe(false)
  expect(session.displayError.value).toBe('decode')
  session.reset()
})

it('ignores events from the previous app after switching and releases its session', async () => {
  const session = useWorkflowPreviewSession(), feedback = vi.fn()
  session.setFeedback(feedback)
  await session.execute(input, session.begin({ projectId: 'p', applicationId: 'a' }))
  feedback.mockClear()
  const previous = io.options
  session.begin({ projectId: 'p', applicationId: 'b' })
  previous.onEvent(event('run.finished', { status: 'succeeded' }, 2))
  expect(session.lastPreviewRun.value).toBeNull()
  expect(io.release).toHaveBeenCalledWith('session')
  expect(feedback).not.toHaveBeenCalled()
  session.reset()
})

it('cancelling only requests cancellation and waits for the real terminal event', async () => {
  const session = useWorkflowPreviewSession()
  await session.execute(input, session.begin({ projectId: 'p', applicationId: 'a' }))
  await session.cancel()
  expect(io.cancel).toHaveBeenCalledWith('session', 'run')
  expect(session.previewing.value).toBe(true)
  io.options.onEvent(event('run.finished', { status: 'cancelled' }, 2))
  expect(session.previewing.value).toBe(false)
  session.reset()
})

it('records full delivery only after current-run resources complete', async () => {
  const session = useWorkflowPreviewSession()
  await session.execute(input, session.begin({ projectId: 'p', applicationId: 'a' }))
  io.pendingResources = 1
  io.options.onEvent(event('run.finished', { status: 'succeeded', delivery_state: 'pending' }, 2))
  io.options.onEvent(event('run.outputs', { delivery_state: 'ready' }, 3))
  await flushPromises()
  expect(sessionStorage.length).toBe(1)
  expect(session.lastPreviewRun.value?.timings?.client_total_ms).toBeUndefined()
  io.pendingResources = 0
  io.options.onResources()
  await flushPromises()
  expect(session.lastPreviewRun.value?.timings?.client_total_ms).toBeGreaterThanOrEqual(0)
  expect(sessionStorage.length).toBe(0)
  const previousView = session.lastPreviewRun.value
  session.begin({ projectId: 'p', applicationId: 'a' })
  io.options.onResources()
  await flushPromises()
  // 上轮 Blob 的迟到回调不得把尚未上传的新运行标记为完整交付。
  expect(session.lastPreviewRun.value).toBe(previousView)
  session.reset()
})

it('keeps an existing application preview intact while a transient tool runs and closes', async () => {
  const key = 'amvision.preview-session.v1:["u","p","a"]'
  const saved = JSON.stringify({ ...identity, session_id: 'application' })
  sessionStorage.setItem(key, saved)
  const tool = useWorkflowPreviewSession({ transient: true })
  await tool.restore('p', 'a')
  expect(tool.lastPreviewRun.value).toBeNull()
  await tool.execute(input, tool.begin({ projectId: 'p', applicationId: 'a' }))
  expect(sessionStorage.getItem(key)).toBe(saved)
  tool.reset()
  expect(io.release).toHaveBeenCalledWith(identity.session_id)
  expect(sessionStorage.getItem(key)).toBe(saved)
})

it('restores partial history once without treating released resources as execution errors', async () => {
  const session = useWorkflowPreviewSession()
  sessionStorage.setItem('amvision.preview-session.v1:["u","p","a"]', JSON.stringify(identity))
  io.snapshot = { watermark: 0, run: { run_id: 'run', state: 'succeeded', delivery_state: 'ready' }, nodes: [], displays: [], values: [], expired_resources: 3 }
  await session.restore('p', 'a')
  await flushPromises()
  expect(session.resultsExpired.value).toBe(true)
  expect(session.displayError.value).toBeNull()
  expect(session.queryError.value).toBeNull()
  expect(sessionStorage.length).toBe(0)
  session.begin({ projectId: 'p', applicationId: 'a' })
  expect(session.resultsExpired.value).toBe(false)
  session.reset()
})

it('removes an expired stored identity instead of retrying it after every reload', async () => {
  const session = useWorkflowPreviewSession()
  sessionStorage.setItem('amvision.preview-session.v1:["u","p","a"]', JSON.stringify(identity))
  io.connectError = 'preview_session_expired'
  await session.restore('p', 'a')
  expect(session.queryError.value).toBeNull()
  expect(session.resultsExpired.value).toBe(true)
  expect(sessionStorage.length).toBe(0)
  expect(session.previewing.value).toBe(false)
  session.reset()
})
