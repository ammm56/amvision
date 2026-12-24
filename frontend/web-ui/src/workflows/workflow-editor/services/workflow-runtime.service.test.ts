import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ApiError } from '@/shared/api/error'
import { apiRequest, apiRequestWithHeaders } from '@/shared/api/http-client'
import {
  createWorkflowAppRuntime,
  sendWorkflowWidgetEvent,
  invokeWorkflowAppRuntime,
  listWorkflowAppRuntimes,
  getWorkflowRun,
  getWorkflowAppRuntimeHealth,
  selectWorkflowAppRuntimeVersion,
} from './workflow-runtime.service'

vi.mock('@/shared/api/http-client', () => ({
  apiRequest: vi.fn(),
  apiRequestWithHeaders: vi.fn(),
}))

describe('workflow Preview runtime service', () => {
  const target = { workflow_app_version_id: 'v2', runtime_generation: 3, worker_instance_id: 'worker-a' }
  it('控件携带实例代次，序号冲突后只校正下一次人工操作', async () => {
    const last = Date.now() * 1000 + 1_000_000_000
    const error = new ApiError(409, { message: '冲突', details: { reason: 'event_sequence_consumed', last_sequence: last } })
    vi.mocked(apiRequest).mockClear().mockRejectedValueOnce(error).mockResolvedValueOnce({})
    await expect(sendWorkflowWidgetEvent('rt', target, 'A B', 1)).rejects.toBe(error)
    expect(apiRequest).toHaveBeenCalledTimes(1)
    await sendWorkflowWidgetEvent('rt', target, 'A B', 0)
    expect(apiRequest).toHaveBeenLastCalledWith('/workflows/app-runtimes/rt/entries/A%20B/events', {
      method: 'POST',
      headers: { 'X-Amvision-Expected-App-Version': 'v2', 'X-Amvision-Expected-Runtime-Generation': '3',
        'X-Amvision-Expected-Group-Worker': 'worker-a' },
      body: { sequence: last + 1, value: 0 },
    })
  })

  it('将只读快照的取消信号传递给 HTTP 层，保留原有地址和响应模式', async () => {
    const { signal } = new AbortController()
    await getWorkflowRun('run/1', signal)
    expect(apiRequest).toHaveBeenLastCalledWith('/workflows/runs/run%2F1', { signal, query: { response_mode: 'run' } })
    await getWorkflowAppRuntimeHealth('runtime/1', signal)
    expect(apiRequest).toHaveBeenLastCalledWith('/workflows/app-runtimes/runtime%2F1/health', { signal })
  })
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(apiRequest).mockResolvedValue({} as never)
    vi.mocked(apiRequestWithHeaders).mockResolvedValue({
      payload: [],
      headers: new Headers({
        'x-offset': '0',
        'x-limit': '100',
        'x-total-count': '0',
        'x-has-more': 'false',
      }),
    } as never)
  })

  it('invokes a Runtime with public file bindings through its existing multipart endpoint', async () => {
    const imageFile = new File(['png-bytes'], 'tray.png', { type: 'image/png' })

    await invokeWorkflowAppRuntime('runtime-1', {
      target,
      inputBindings: { request_json: { value: { station: 2 } } },
      fileUploads: [{ bindingId: 'request_image_ref', file: imageFile }],
      executionMetadata: { workflow_run_record_mode: 'none' },
      timeoutSeconds: 30,
    })

    const [path, options] = vi.mocked(apiRequest).mock.calls[0]
    expect(path).toBe('/workflows/app-runtimes/runtime-1/invoke/upload')
    expect(options?.query).toEqual({ response_mode: 'run' })
    expect(options?.body).toBeInstanceOf(FormData)
    expect(options?.headers).toMatchObject({ 'X-Amvision-Expected-Group-Worker': 'worker-a' })
    const form = options?.body as FormData
    expect(JSON.parse(String(form.get('input_bindings_json')))).toEqual({ request_json: { value: { station: 2 } } })
    expect(JSON.parse(String(form.get('execution_metadata_json')))).toEqual({ workflow_run_record_mode: 'none' })
    expect(form.get('timeout_seconds')).toBe('30')
    expect((form.get('request_image_ref') as File).name).toBe('tray.png')
  })

  it.each([null, 120])('creates an immutable-version runtime with explicit or service-default timeout: %s', async (timeout) => {
    await createWorkflowAppRuntime({
      projectId: 'project-1',
      workflowAppVersionId: 'workflow-app-version-v2',
      displayName: 'Stable runtime',
      requestTimeoutSeconds: timeout,
    })

    const [path, options] = vi.mocked(apiRequest).mock.calls[0]
    expect(path).toBe('/workflows/app-runtimes')
    expect(options?.body).toMatchObject({
      project_id: 'project-1',
      application_id: null,
      workflow_app_version_id: 'workflow-app-version-v2',
      display_name: 'Stable runtime',
      request_timeout_seconds: timeout,
    })
  })

  it('passes the exact application filter to the Runtime list endpoint', async () => {
    await listWorkflowAppRuntimes({
      projectId: 'project one',
      applicationId: 'app/one',
      offset: 100,
      limit: 50,
    })

    expect(vi.mocked(apiRequestWithHeaders)).toHaveBeenCalledWith('/workflows/app-runtimes', {
      query: {
        project_id: 'project one',
        application_id: 'app/one',
        offset: 100,
        limit: 50,
      },
    })
  })

  it('passes an application id set to the Runtime list endpoint', async () => {
    await listWorkflowAppRuntimes({
      projectId: 'project-1',
      applicationIds: ['app-1', 'app-2'],
      offset: 0,
      limit: 100,
    })

    expect(vi.mocked(apiRequestWithHeaders)).toHaveBeenCalledWith('/workflows/app-runtimes', {
      query: {
        project_id: 'project-1',
        application_ids: 'app-1,app-2',
        offset: 0,
        limit: 100,
      },
    })
  })

  it('selects a stopped runtime version with generation CAS and explicit breaking reason', async () => {
    await selectWorkflowAppRuntimeVersion('runtime-stable', {
      workflowAppVersionId: 'workflow-app-version-v3',
      expectedGeneration: 2,
      allowBreakingContract: true,
      breakingChangeReason: 'external client migration approved',
    })

    const [path, options] = vi.mocked(apiRequest).mock.calls[0]
    expect(path).toBe('/workflows/app-runtimes/runtime-stable/select-version')
    expect(options?.body).toEqual({
      workflow_app_version_id: 'workflow-app-version-v3',
      expected_generation: 2,
      allow_breaking_contract: true,
      breaking_change_reason: 'external client migration approved',
    })
  })
})
