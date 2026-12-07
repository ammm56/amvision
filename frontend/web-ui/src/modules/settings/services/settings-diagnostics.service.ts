import { apiRequest } from '@/shared/api/http-client'

export interface SystemDiagnosticsResponse {
  generated_at: string
  request_id: string
  about: Record<string, unknown>
  system: Record<string, unknown>
  python_runtime: Record<string, unknown>
  devices: Record<string, unknown>
  services: Record<string, unknown>
}

export const readinessKinds = ['deployments', 'runtimes', 'triggers'] as const
export interface ServiceReadiness {
  ready: boolean
  state: 'starting' | 'ready' | 'degraded' | 'unavailable' | 'stopping'
  checked_at: string | null
  summary: Record<string, { expected: number; ready: number }> | null
  blockers: { kind: string; code: string }[]
}

export async function getSystemDiagnostics(options: {
  probeImports?: boolean
  includeDevices?: boolean
  signal?: AbortSignal
} = {}): Promise<SystemDiagnosticsResponse> {
  return apiRequest<SystemDiagnosticsResponse>('/system/diagnostics', {
    query: {
      probe_imports: options.probeImports ? true : undefined,
      include_devices: options.includeDevices === false ? false : undefined,
    },
    signal: options.signal,
    retryTransientRead: false,
  })
}

export async function getServiceReadiness(): Promise<ServiceReadiness> {
  const result = await apiRequest<ServiceReadiness>('/system/status', {
    acceptStatus: [503],
    retryTransientRead: false,
    skipAuth: true,
  })
  if (typeof result?.ready !== 'boolean'
    || !['starting', 'ready', 'degraded', 'unavailable', 'stopping'].includes(result.state)
    || !Array.isArray(result.blockers)) {
    throw new Error('Invalid service status response')
  }
  return result
}
