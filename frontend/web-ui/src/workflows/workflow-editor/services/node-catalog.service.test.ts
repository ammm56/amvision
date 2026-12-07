import { describe, expect, it, vi } from 'vitest'

import { apiRequest } from '@/shared/api/http-client'
import { getWorkflowNodeCatalog } from './node-catalog.service'

vi.mock('@/shared/api/http-client', () => ({ apiRequest: vi.fn() }))

describe('node catalog transfer', () => {
  it('requests definitions once while preserving filters, parameter UI and cancellation', async () => {
    const signal = new AbortController().signal
    const response = { node_definitions: [], palette_groups: [], payload_contracts: [], node_pack_manifests: [] }
    vi.mocked(apiRequest).mockResolvedValue(response)
    await expect(getWorkflowNodeCatalog({ category: 'core', keyword: 'image', resolveParameterUi: false }, signal)).resolves.toBe(response)
    expect(apiRequest).toHaveBeenCalledWith('/workflows/node-catalog', {
      signal,
      query: { category: 'core', node_pack_id: undefined, payload_type_id: undefined, q: 'image',
        resolve_parameter_ui: false, include_palette_definitions: false },
    })
    await getWorkflowNodeCatalog()
    expect(apiRequest).toHaveBeenLastCalledWith('/workflows/node-catalog', {
      query: { category: undefined, node_pack_id: undefined, payload_type_id: undefined, q: undefined,
        resolve_parameter_ui: undefined, include_palette_definitions: false },
    })
  })
})
