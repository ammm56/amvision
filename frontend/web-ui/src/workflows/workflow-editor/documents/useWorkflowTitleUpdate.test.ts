import { effectScope, ref } from 'vue'
import { expect, it, vi } from 'vitest'
import { updateWorkflowApplicationMetadata } from '../services/workflow-application.service'
import type { WorkflowAppDocument } from '../services/workflow-app.service'
import { useWorkflowTitleUpdate } from './useWorkflowTitleUpdate'

vi.mock('../services/workflow-application.service', () => ({ updateWorkflowApplicationMetadata: vi.fn() }))

const request = vi.mocked(updateWorkflowApplicationMetadata)
function document(id: string) {
  return { applicationDocument: {
    project_id: 'project', application_id: id, application: { application_id: id, display_name: id },
  } } as WorkflowAppDocument
}
function setup() {
  const scope = effectScope()
  const options = {
    app: ref(document('a')), project: ref('project'), routeId: ref('a'),
    saved: vi.fn(), close: vi.fn(), failed: vi.fn(),
  }
  const update = scope.run(() => useWorkflowTitleUpdate(options))!
  return { ...options, ...update, scope }
}

it('keeps the same preview document and unsaved fields after renaming', async () => {
  const editor = setup()
  const original = editor.app.value
  original.applicationDocument.application.description = 'draft'
  request.mockResolvedValueOnce(document('a').applicationDocument)
  await editor.save('title')
  expect(editor.app.value).toBe(original)
  expect(original.applicationDocument.application).toMatchObject({ display_name: 'title', description: 'draft' })
  expect(editor.saved).toHaveBeenCalledOnce()
  editor.scope.stop()
})

it.each(['success', 'error'])('ignores late %s after switching apps, including during another rename', async outcome => {
  const editor = setup()
  type Reply = WorkflowAppDocument['applicationDocument']
  let first!: (reply: Reply) => void, reject!: (error: Error) => void, second!: (reply: Reply) => void
  request.mockImplementationOnce(() => new Promise((resolve, fail) => { first = resolve; reject = fail }))
    .mockImplementationOnce(() => new Promise(resolve => { second = resolve }))
  const late = editor.save('late')
  const signal = request.mock.calls.at(-1)![3]!
  editor.routeId.value = 'b'
  editor.app.value = document('b')
  const pending = editor.save('current')
  expect(signal.aborted).toBe(true)
  if (outcome === 'success') first(document('a').applicationDocument)
  else reject(new Error('offline'))
  await late
  expect(editor.app.value.applicationDocument.application.display_name).toBe('b')
  expect(editor.saved).not.toHaveBeenCalled()
  expect(editor.failed).not.toHaveBeenCalled()
  expect(editor.saving.value).toBe(true)
  second(document('b').applicationDocument)
  await pending
  expect(editor.app.value.applicationDocument.application.display_name).toBe('current')
  expect(editor.saving.value).toBe(false)
  editor.scope.stop()
})
