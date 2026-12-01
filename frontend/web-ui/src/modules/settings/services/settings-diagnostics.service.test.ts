import { afterEach, describe, expect, it, vi } from 'vitest'

import { getServiceReadiness } from './settings-diagnostics.service'

vi.mock('@/platform/runtime/runtime-config', () => ({
  getRuntimeConfig: () => ({ apiBaseUrl: 'http://127.0.0.1:5600/api/v1' }),
}))

describe('settings service readiness', () => {
  afterEach(() => vi.unstubAllGlobals())

  it('reads a structured 503 without retrying it', async () => {
    const result = {
      ready: false, state: 'starting', checked_at: null, summary: null, blockers: [],
    }
    const fetch = vi.fn().mockResolvedValue(Response.json(result, { status: 503 }))
    vi.stubGlobal('fetch', fetch)

    await expect(getServiceReadiness()).resolves.toEqual(result)
    expect(fetch).toHaveBeenCalledTimes(1)
  })

  it('rejects an error response without a readiness snapshot', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json({ error: {} }, { status: 503 })))

    await expect(getServiceReadiness()).rejects.toThrow()
  })
})
