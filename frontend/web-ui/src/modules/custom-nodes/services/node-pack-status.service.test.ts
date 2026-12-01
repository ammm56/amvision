import { beforeEach, describe, expect, it, vi } from 'vitest'

import { apiRequest, apiRequestWithHeaders } from '@/shared/api/http-client'
import {
  getNodePackAudit,
  getNodePackAuditPage,
  getNodePackOperation,
  getNodePackVersions,
  installNodePack,
  previewNodePackChange,
  previewNodePackInstall,
  rollbackNodePack,
} from './node-pack-status.service'

vi.mock('@/shared/api/http-client', () => ({ apiRequest: vi.fn(), apiRequestWithHeaders: vi.fn() }))

describe('node pack lifecycle service', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(apiRequest).mockResolvedValue({} as never)
  })

  it('uploads the ZIP and explicit enabled state as multipart form data', async () => {
    const packageFile = new File(['node-pack'], 'demo-nodes.zip', { type: 'application/zip' })

    await installNodePack(packageFile, false)

    const [path, options] = vi.mocked(apiRequest).mock.calls[0]
    expect(path).toBe('/workflows/node-packs/install')
    expect(options?.method).toBe('POST')
    expect(options?.body).toBeInstanceOf(FormData)
    const body = options?.body as FormData
    expect(body.get('package')).toBe(packageFile)
    expect(body.get('enabled')).toBe('false')
  })

  it('encodes node pack ids and versions in lifecycle paths', async () => {
    await getNodePackVersions('vendor/demo.nodes')
    await rollbackNodePack('vendor/demo.nodes', '2.0.0+cuda/12')

    expect(vi.mocked(apiRequest).mock.calls[0][0]).toBe(
      '/workflows/node-packs/vendor%2Fdemo.nodes/versions',
    )
    expect(vi.mocked(apiRequest).mock.calls[1][0]).toBe(
      '/workflows/node-packs/vendor%2Fdemo.nodes/rollback/2.0.0%2Bcuda%2F12',
    )
    expect(vi.mocked(apiRequest).mock.calls[1][1]?.method).toBe('POST')
  })

  it('uses query parameters for filtered audit reads', async () => {
    await getNodePackAudit('demo.nodes')

    expect(vi.mocked(apiRequest)).toHaveBeenCalledWith('/workflows/node-packs/audit', {
      query: { node_pack_id: 'demo.nodes', limit: 200 },
    })
  })

  it('uses the filtered total from the server rather than the current page length', async () => {
    vi.mocked(apiRequestWithHeaders).mockResolvedValue({
      payload: [{ event_id: 'record-11' }],
      headers: new Headers({ 'x-total-count': '23' }),
    })
    const signal = new AbortController().signal
    const filters = { offset: 10, limit: 10, action: 'rollback', status: 'succeeded' }
    await expect(getNodePackAuditPage('demo.nodes', filters, signal)).resolves.toEqual({
      items: [{ event_id: 'record-11' }], total: 23,
    })
    expect(apiRequestWithHeaders).toHaveBeenCalledWith('/workflows/node-packs/audit', {
      query: { node_pack_id: 'demo.nodes', ...filters }, signal,
    })
  })

  it('previews the ZIP separately and submits its confirmation and operation id', async () => {
    const file = new File(['pack'], 'demo.zip', { type: 'application/zip' })
    await previewNodePackInstall(file)
    const [path, options] = vi.mocked(apiRequest).mock.calls[0]
    expect(path).toBe('/workflows/node-packs/install/preview')
    expect((options?.body as FormData).get('package')).toBe(file)
    expect((options?.body as FormData).has('trusted_source')).toBe(false)

    const confirmation = { operation_id: 'attempt', expected_revision: 'review', archive_sha256: 'digest' }
    await installNodePack(file, false, confirmation)
    const [installPath, install] = vi.mocked(apiRequest).mock.calls[1]
    expect(installPath).toBe('/workflows/node-packs/install')
    expect(install?.query).toEqual(confirmation)
    expect((install?.body as FormData).get('trusted_source')).toBe('true')
    expect((install?.body as FormData).get('enabled')).toBe('false')
  })

  it('uses a scoped preview and reads the operation without replaying the mutation', async () => {
    const change = { action: 'rollback', node_pack_id: 'demo.nodes', target_version: '1.0.0' } as const
    await previewNodePackChange(change)
    await getNodePackOperation('attempt')
    expect(vi.mocked(apiRequest)).toHaveBeenNthCalledWith(1, '/workflows/node-packs/change-preview', { method: 'POST', body: change })
    expect(vi.mocked(apiRequest)).toHaveBeenNthCalledWith(2, '/workflows/node-packs/operations/attempt')
  })
})
