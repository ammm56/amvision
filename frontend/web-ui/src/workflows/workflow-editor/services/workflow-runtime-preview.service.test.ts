import { beforeEach, expect, it, vi } from 'vitest'

import { apiRequest } from '@/shared/api/http-client'
import { getWorkflowRuntimePreviewSnapshot } from './workflow-runtime-preview.service'

vi.mock('@/shared/api/http-client', () => ({ apiRequest: vi.fn() }))
beforeEach(() => vi.resetAllMocks())

it('forwards cancellation without changing the preview endpoint or response', async () => {
  const controller = new AbortController()
  const snapshot = { snapshot_fingerprint: 'preview-1' }
  vi.mocked(apiRequest).mockResolvedValue(snapshot)
  expect(await getWorkflowRuntimePreviewSnapshot('runtime/1', controller.signal)).toBe(snapshot)
  expect(apiRequest).toHaveBeenCalledWith('/workflows/app-runtimes/runtime%2F1/preview-snapshot', { signal: controller.signal })
})

it('preserves calls without a cancellation signal', async () => {
  await getWorkflowRuntimePreviewSnapshot('runtime-1')
  expect(apiRequest).toHaveBeenCalledWith('/workflows/app-runtimes/runtime-1/preview-snapshot')
})
