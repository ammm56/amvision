import { BlobWriter, TextReader, ZipWriter } from '@zip.js/zip.js'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { apiV2Request } from '@/shared/api/http-client'
import { inspectArchive } from './node-pack-change'
import {
  commitNodePackChange, getNodePackOperation, getNodePackStatus, getNodePackZip, listInstances,
  previewNodePackChange, submitServiceCommand, type NodePackChange,
} from './node-pack-status.service'

vi.mock('@/shared/api/http-client', () => ({ apiV2Request: vi.fn() }))

describe('node pack v2 client', () => {
  beforeEach(() => vi.clearAllMocks())
  it('uses the same multipart payload and original file plus confirmation fields for commit', async () => {
    const change: NodePackChange = { node_pack_id: 'gauge', action: 'install', parts: ['ui'], enabled: false }
    const zip = new File(['zip'], 'pack.zip')
    await previewNodePackChange(change, zip)
    await commitNodePackChange(change, 'op', 'rev', zip)
    const calls = vi.mocked(apiV2Request).mock.calls
    expect(calls.map(call => call[0])).toEqual(['/workflows/node-packs/changes/preview', '/workflows/node-packs/changes'])
    for (const [, options] of calls) {
      const body = options!.body as FormData
      expect(body.get('package')).toBe(zip)
      expect(JSON.parse(String(body.get('change')))).toEqual(change)
    }
    const body = calls[1][1]!.body as FormData
    expect(body.get('operation_id')).toBe('op')
    expect(body.get('expected_revision')).toBe('rev')
    expect(calls[1][1]?.retryOnUnauthorized).toBe(false)
    await previewNodePackChange({ action: 'rollback', node_pack_id: 'gauge', parts: ['backend'], versions: { backend: '1' } })
    expect((calls[2][1]!.body as FormData).has('package')).toBe(false)
  })

  it('fetches fresh status, original release and private receipt', async () => {
    const signal = new AbortController().signal
    await getNodePackStatus()
    await getNodePackZip('example', 'release-1', signal)
    await getNodePackOperation('abc')
    expect(apiV2Request).toHaveBeenCalledWith('/workflows/node-packs/status', { cache: 'no-store' })
    expect(apiV2Request).toHaveBeenCalledWith('/workflows/node-packs/example/releases/release-1/download',
      { responseType: 'blob', signal, retryTransientRead: false })
    expect(apiV2Request).toHaveBeenCalledWith('/workflows/node-packs/operations/abc', { cache: 'no-store' })
  })

  it('limits services to the project and never retries a write after authentication', async () => {
    await listInstances('project')
    await submitServiceCommand({ project_id: 'project', operation_id: 'x', action: 'stop', expected_version: 2, config_revision: 1 }, 'instance')
    expect(apiV2Request).toHaveBeenCalledWith('/workflows/node-pack-services', { cache: 'no-store', query: { project_id: 'project' } })
    expect(apiV2Request).toHaveBeenCalledWith('/workflows/node-pack-services/instance/operations',
      expect.objectContaining({ method: 'POST', retryOnUnauthorized: false }))
  })
})

describe('inspectArchive', () => {
  it('reads only the v2 distribution identity and rejects legacy packages', async () => {
    const data = { format_id: 'amvision.node-pack-distribution.v1', id: 'test', publisherId: 'me', releaseId: '2026', ui: { version: '2' } }
    for (const name of ['distribution.json', 'manifest.json']) {
      const writer = new ZipWriter(new BlobWriter(), { useWebWorkers: false })
      await writer.add(name, new TextReader(JSON.stringify(data)), { level: 0 })
      const file = new File([await writer.close()], 'test.zip')
      if (name === 'distribution.json') await expect(inspectArchive(file)).resolves.toEqual(data)
      else await expect(inspectArchive(file)).rejects.toThrow()
    }
  })
})
