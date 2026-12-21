import { beforeEach, describe, expect, it, vi } from 'vitest'
import { apiRequest, apiV2Request } from '@/shared/api/http-client'
import { ApiError } from '@/shared/api/error'
import { submitPreviewSession } from './workflow-preview-session.service'
import type { PreviewSubmission } from './preview-review'

vi.mock('@/shared/api/http-client', () => ({ apiRequest: vi.fn(), apiV2Request: vi.fn() }))

const review = {
  required: true, review_digest: 'fixed', nodes: { upstream: 'sample.test' },
  execution: { packages: { sample: { content_sha256: 'backend' } } }, ui: { sample: 'ui' },
}

function setup() {
  const run = {
    request_id: 'unique', document_revision: 'r', template: { nodes: [{ node_id: 'upstream', parameters: { count: 1 } }] },
    application: {}, input_bindings: {}, input_ids: { image: ['uploaded'] },
    execution_scope: { kind: 'node-input', target_node_id: 'downstream', input_port: 'image' },
  } as unknown as PreviewSubmission
  const context = { confirm: vi.fn().mockResolvedValue(true), signal: new AbortController().signal, isCurrent: vi.fn(() => true) }
  return { run, context }
}

describe('server preview review', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    vi.mocked(apiRequest).mockResolvedValue({ session_id: 'sid', run_id: 'run' })
  })
  it('keeps an unanswered run distinct from refusal and never replays the write', async () => {
    const { run, context } = setup()
    vi.mocked(apiV2Request).mockResolvedValue({ required: false, nodes: {} })
    vi.mocked(apiRequest).mockRejectedValueOnce(new TypeError('network lost'))
    await expect(submitPreviewSession('sid', run, context)).rejects.toMatchObject({ requestId: 'unique' })
    expect(apiRequest).toHaveBeenCalledExactlyOnceWith(expect.stringMatching(/\/runs$/), expect.objectContaining({
      retryOnUnauthorized: false, redirect: 'error', signal: expect.any(AbortSignal),
    }))
    const rejected = new ApiError(409, { message: 'expired' })
    vi.mocked(apiRequest).mockRejectedValueOnce(rejected)
    await expect(submitPreviewSession('sid', run, context)).rejects.toBe(rejected)
    expect(apiRequest).toHaveBeenCalledTimes(2)
  })
  it('uses one snapshot after upload and only sends the token to the run endpoint', async () => {
    const { run, context } = setup()
    const original = structuredClone(run)
    vi.mocked(apiV2Request).mockResolvedValueOnce(review).mockResolvedValueOnce({ ...review, token: 'secret', expires_in: 90 })
    context.confirm.mockImplementation(async () => { run.template.nodes[0]!.parameters.count = 2; return true })
    await submitPreviewSession('sid', run, context)
    expect(context.confirm).toHaveBeenCalledWith(review, original, context.signal)
    expect(apiV2Request).toHaveBeenCalledTimes(2)
    for (const [i, [, options]] of vi.mocked(apiV2Request).mock.calls.entries()) {
      expect(options?.body).toEqual({ session_id: 'sid', run: original, ...(i ? { confirm_digest: 'fixed' } : {}) })
    }
    expect(apiRequest).toHaveBeenCalledExactlyOnceWith('/workflows/preview-sessions/sid/runs', expect.objectContaining({
      body: original, headers: { 'X-Preview-Review': 'secret' }, retryOnUnauthorized: false,
    }))
  })
  it('never starts an extension-owned run without explicit review of its target', async () => {
    const { run, context } = setup()
    vi.mocked(apiV2Request).mockResolvedValueOnce(review)
    await expect(submitPreviewSession('sid', run, { ...context, requiredNodeId: 'downstream' })).rejects.toThrow('请求节点')
    expect(apiRequest).not.toHaveBeenCalled()
  })
  it('does not prompt when no protected nodes were selected by the server', async () => {
    const { run, context } = setup()
    vi.mocked(apiV2Request).mockResolvedValueOnce({ required: false, nodes: {} })
    await submitPreviewSession('sid', run, context)
    expect(context.confirm).not.toHaveBeenCalled()
    expect(apiRequest).toHaveBeenCalledExactlyOnceWith(expect.any(String), expect.objectContaining({ headers: undefined }))
  })
  it.each(['cancel', 'stale', 'missing token', 'digest changed'])('blocks execution on %s', async reason => {
    const { run, context } = setup()
    vi.mocked(apiV2Request).mockResolvedValueOnce(review).mockResolvedValueOnce({
      ...review, token: reason === 'missing token' ? '' : 'token', expires_in: 90,
      review_digest: reason === 'digest changed' ? 'other' : 'fixed',
    })
    if (reason === 'cancel') context.confirm.mockResolvedValue(false)
    if (reason === 'stale') context.isCurrent.mockReturnValueOnce(true).mockReturnValueOnce(true).mockReturnValue(false)
    const execution = submitPreviewSession('sid', run, context)
    if (reason === 'cancel' || reason === 'stale') expect(await execution).toBeNull()
    else await expect(execution).rejects.toThrow('凭证')
    expect(apiRequest).not.toHaveBeenCalled()
  })
})
