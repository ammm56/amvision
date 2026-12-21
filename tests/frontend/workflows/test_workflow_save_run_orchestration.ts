import { computed, ref } from 'vue'
import { describe, expect, it, vi } from 'vitest'
import { useWorkflowSaveRunOrchestration } from '@/workflows/workflow-editor/actions/useWorkflowSaveRunOrchestration'
import type { WorkflowAppSaveResult } from '@/workflows/workflow-editor/services/workflow-app.service'
function setup() {
  const result = { applicationDocument: { draft_fingerprint: 'saved-fingerprint' }, graphDocument: {} } as WorkflowAppSaveResult
  const options = { workflowApp: ref({ id: 'source' }), isNewApp: computed(() => false), selectedProjectId: computed(() => 'p'), readNewWorkflowAppSaveBlocker: () => null, buildCurrentTemplate: () => ({}) as never, buildCurrentApplication: () => ({}) as never, runWorkflowPreflight: () => null, applyWorkflowValidationIssue: vi.fn(), buildPreviewInputBindings: vi.fn().mockResolvedValue({ inputBindings: {}, fileUploads: [] }), saveWorkflowDocument: vi.fn().mockResolvedValue(result), runWorkflowPreview: vi.fn(), applyWorkflowSaveFeedback: vi.fn().mockResolvedValue(undefined), applyPreviewRunFeedback: vi.fn(), clearActionMessages: vi.fn(), revokePreviewImageObjectUrls: vi.fn(), setActionError: vi.fn(), clearContextMenu: vi.fn(), commitParameterDrafts: vi.fn(() => true) }
  return { result, options, actions: useWorkflowSaveRunOrchestration(options) }
}
describe('save and preview orchestration', () => {
  it('reviews the actual upstream scope and does not dispatch on cancellation or document change', async () => {
    const { options } = setup()
    const template = { nodes: [{ node_id: 'shot' }, { node_id: 'view' }], template_inputs: [],
      edges: [{ source_node_id: 'shot', target_node_id: 'view', target_port: 'image' }] }
    const reviewPreview = vi.fn().mockResolvedValue(false)
    const actions = useWorkflowSaveRunOrchestration({ ...options, reviewPreview,
      buildCurrentTemplate: () => template as never, buildCurrentApplication: () => ({ bindings: [] }) as never })
    await actions.runPreview({ targetNodeId: 'view', inputPort: 'image' })
    expect(reviewPreview).toHaveBeenCalledWith(template, 'shot')
    expect(options.runWorkflowPreview).not.toHaveBeenCalled()
    reviewPreview.mockImplementation(async () => { options.workflowApp.value = { id: 'another' }; return true })
    await actions.runPreview()
    expect(options.runWorkflowPreview).not.toHaveBeenCalled()
  })
  it('executes an isolated node parameter snapshot and validates that snapshot without committing drafts',async()=>{
    const {options}=setup()
    const template={nodes:[{node_id:'raster',parameters:{settings:{kind:'file',file_format:'npy'}}}],edges:[],template_inputs:[{input_id:'file',target_node_id:'raster',target_port:'file'}]}
    const original=structuredClone(template),binding={direction:'input',template_port_id:'file'}
    const preflight=vi.fn((..._args:unknown[])=>null),parameters={settings:{kind:'file',file_format:'tiff'}}
    const actions=useWorkflowSaveRunOrchestration({...options,buildCurrentTemplate:()=>template as never,buildCurrentApplication:()=>({bindings:[binding]}) as never,runWorkflowPreflight:preflight})
    await actions.runPreview({targetNodeId:'raster',nodePreviewParameters:parameters})
    const submitted=options.runWorkflowPreview.mock.calls[0]![0]
    expect(submitted.executionScope).toEqual({kind:'node',targetNodeId:'raster'})
    expect(submitted.template.nodes[0].parameters).toEqual(parameters)
    expect(preflight.mock.calls[0]![0]).toBe(submitted.template)
    parameters.settings.file_format='png'
    expect(submitted.template.nodes[0].parameters.settings.file_format).toBe('tiff')
    expect(template).toEqual(original);expect(options.commitParameterDrafts).not.toHaveBeenCalled();expect(options.saveWorkflowDocument).not.toHaveBeenCalled()
  })
  it('does not start a temporary preview after its editor closes during input preparation',async()=>{
    const {options}=setup()
    let current=true,finish!:(value:unknown)=>void
    options.buildPreviewInputBindings.mockImplementation(()=>new Promise(resolve=>{finish=resolve}))
    const actions=useWorkflowSaveRunOrchestration({...options,buildCurrentTemplate:()=>({nodes:[{node_id:'raster'}],edges:[],template_inputs:[]}) as never,buildCurrentApplication:()=>({bindings:[]}) as never})
    const pending=actions.runPreview({targetNodeId:'raster',nodePreviewParameters:{settings:{}},isCurrent:()=>current})
    current=false;finish({inputBindings:{},fileUploads:[]});await pending
    expect(options.runWorkflowPreview).not.toHaveBeenCalled()
  })
  it('keeps the save lock through feedback and rejects a second save', async () => {
    const { options, actions } = setup()
    let finish!: () => void
    options.applyWorkflowSaveFeedback.mockImplementation(() => new Promise<void>(resolve => { finish = resolve }))
    const first = actions.saveCurrentWorkflowApp()
    await Promise.resolve()
    expect(actions.saveInProgress.value).toBe(true)
    expect(await actions.saveCurrentWorkflowApp()).toBeNull()
    expect(options.saveWorkflowDocument).toHaveBeenCalledOnce()
    finish()
    await first
    expect(actions.saveInProgress.value).toBe(false)
  })
  it('does not replace a different document with late save feedback', async () => {
    const { result, options, actions } = setup()
    let finish!: (result: WorkflowAppSaveResult) => void
    options.saveWorkflowDocument.mockImplementation(() => new Promise(resolve => { finish = resolve }))
    const first = actions.saveCurrentWorkflowApp()
    options.workflowApp.value = { id: 'other' }
    finish(result)
    expect(await first).toEqual({ result })
    expect(options.applyWorkflowSaveFeedback).not.toHaveBeenCalled()
  })
  it('blocks save and preview while another document operation is pending', async () => {
    const { options } = setup()
    const actions = useWorkflowSaveRunOrchestration({ ...options, isDocumentBusy: () => true })
    expect(await actions.saveCurrentWorkflowApp()).toBeNull()
    await actions.runPreview()
    expect(options.saveWorkflowDocument).not.toHaveBeenCalled()
    expect(options.buildPreviewInputBindings).not.toHaveBeenCalled()
  })
  it('returns the successful write even if the subsequent page refresh fails', async () => {
    const { result, options, actions } = setup()
    const failure = new Error('read failed')
    options.applyWorkflowSaveFeedback.mockRejectedValue(failure)
    expect(await actions.saveCurrentWorkflowApp()).toEqual({ result, refreshError: failure })
    expect(options.saveWorkflowDocument).toHaveBeenCalledOnce()
  })
  it('does not save invalid pending JSON parameter text', async () => {
    const { options, actions } = setup()
    options.commitParameterDrafts.mockReturnValue(false)
    expect(await actions.saveCurrentWorkflowApp()).toBeNull()
    expect(options.saveWorkflowDocument).not.toHaveBeenCalled()
  })
  it('does not report a rejected write as saved or refresh its state', async () => {
    const { options, actions } = setup()
    options.saveWorkflowDocument.mockResolvedValue(null)
    expect(await actions.saveCurrentWorkflowApp()).toBeNull()
    expect(options.applyWorkflowSaveFeedback).not.toHaveBeenCalled()
  })
  it('ignores pending preview input preparation after the document is replaced', async () => {
    const { options, actions } = setup()
    let resolve!: (value: unknown) => void
    options.buildPreviewInputBindings.mockImplementation(() => new Promise(done => { resolve = done }))
    const request = actions.runPreview()
    options.workflowApp.value = { id: 'replacement' }
    resolve({ inputBindings: {}, fileUploads: [] })
    await request
    expect(options.runWorkflowPreview).not.toHaveBeenCalled()
  })
  it('previews the connected input without applying drafts or validating unrelated downstream nodes', async () => {
    const { options } = setup()
    const binding = { direction: 'input', template_port_id: 'file' }
    const template = { nodes: [{ node_id: 'read' }, { node_id: 'fit' }, { node_id: 'other' }], edges: [{ source_node_id: 'read', source_port: 'cloud', target_node_id: 'fit', target_port: 'cloud' }], template_inputs: [{ input_id: 'file', target_node_id: 'read' }, { input_id: 'other', target_node_id: 'other' }] }
    const preflight = vi.fn()
    const actions = useWorkflowSaveRunOrchestration({ ...options, buildCurrentTemplate: () => template as never, buildCurrentApplication: () => ({ bindings: [binding, { direction: 'input', template_port_id: 'other' }] }) as never, runWorkflowPreflight: preflight })
    options.commitParameterDrafts.mockReturnValue(false)
    await actions.runPreview({ targetNodeId: 'fit', inputPort: 'cloud' })
    expect(options.commitParameterDrafts).not.toHaveBeenCalled()
    expect(preflight).not.toHaveBeenCalled()
    expect(options.buildPreviewInputBindings).toHaveBeenCalledWith([binding])
    expect(options.runWorkflowPreview).toHaveBeenCalledWith(expect.objectContaining({ executionScope: { kind: 'node-input', targetNodeId: 'fit', inputPort: 'cloud' }, template }))
    expect(options.saveWorkflowDocument).not.toHaveBeenCalled()
  })
  it('rejects ambiguous input connections before preparing files', async () => {
    const { options } = setup()
    const edge = { source_node_id: 'read', target_node_id: 'fit', target_port: 'cloud' }
    const actions = useWorkflowSaveRunOrchestration({ ...options, buildCurrentTemplate: () => ({ edges: [edge, edge] }) as never })
    await actions.runPreview({ targetNodeId: 'fit', inputPort: 'cloud' })
    expect(options.setActionError).toHaveBeenCalled()
    expect(options.buildPreviewInputBindings).not.toHaveBeenCalled()
  })
  it('transports a local display scope without replacing node parameters or saving',async()=>{
    const {options}=setup()
    const template={nodes:[{node_id:'read',parameters:{}},{node_id:'fit',parameters:{support:{kind:'cloud'}}}],edges:[{source_node_id:'read',source_port:'cloud',target_node_id:'fit',target_port:'cloud'}],template_inputs:[]}
    const original=structuredClone(template),inputDisplay={region:{roi_id:'area',rois:[]}}
    const actions=useWorkflowSaveRunOrchestration({...options,buildCurrentTemplate:()=>template as never,buildCurrentApplication:()=>({bindings:[]}) as never})
    await actions.runPreview({targetNodeId:'fit',inputPort:'cloud',inputDisplay})
    expect(options.runWorkflowPreview).toHaveBeenCalledWith(expect.objectContaining({template,executionScope:{kind:'node-input',targetNodeId:'fit',inputPort:'cloud',inputDisplay}}))
    inputDisplay.region.roi_id='changed'
    expect(options.runWorkflowPreview.mock.calls[0]![0].executionScope.inputDisplay.region.roi_id).toBe('area')
    expect(template).toEqual(original);expect(options.commitParameterDrafts).not.toHaveBeenCalled();expect(options.saveWorkflowDocument).not.toHaveBeenCalled()
  })
  it('checks a direct file binding with isolated current-format parameters and no unrelated uploads',async()=>{
    const {options}=setup()
    const template={nodes:[{node_id:'raster',parameters:{settings:{kind:'file',file_format:'npy'}}}],edges:[],template_inputs:[{input_id:'file',target_node_id:'raster',target_port:'file'},{input_id:'other',target_node_id:'raster',target_port:'other'}]}
    const binding={direction:'input',template_port_id:'file'},other={direction:'input',template_port_id:'other'}
    const original=structuredClone(template),parameters={settings:{kind:'file',file_format:'tiff'}}
    const actions=useWorkflowSaveRunOrchestration({...options,buildCurrentTemplate:()=>template as never,buildCurrentApplication:()=>({bindings:[binding,other]}) as never})
    await actions.runPreview({targetNodeId:'raster',inputPort:'file',inputInspectionParameters:parameters})
    expect(options.buildPreviewInputBindings).toHaveBeenCalledWith([binding])
    expect(options.runWorkflowPreview.mock.calls[0]![0].template.nodes[0].parameters).toEqual(parameters)
    parameters.settings.file_format='png'
    expect(options.runWorkflowPreview.mock.calls[0]![0].template.nodes[0].parameters.settings.file_format).toBe('tiff')
    expect(template).toEqual(original)
    expect(options.commitParameterDrafts).not.toHaveBeenCalled()
    expect(options.saveWorkflowDocument).not.toHaveBeenCalled()
  })
  it('rejects a direct input also connected by an edge',async()=>{
    const {options}=setup()
    const actions=useWorkflowSaveRunOrchestration({...options,buildCurrentTemplate:()=>({edges:[{source_node_id:'read',target_node_id:'raster',target_port:'file'}],template_inputs:[{input_id:'file',target_node_id:'raster',target_port:'file'}]}) as never})
    await actions.runPreview({targetNodeId:'raster',inputPort:'file'})
    expect(options.setActionError).toHaveBeenCalled()
    expect(options.buildPreviewInputBindings).not.toHaveBeenCalled()
  })
})
