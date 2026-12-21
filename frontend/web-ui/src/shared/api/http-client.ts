import { buildBearerAuthHeader } from './auth-header'
import { ApiError } from './error'
import { invalidateWorkbenchSnapshots } from './workbench-snapshot'
import { translate } from '@/platform/i18n'
import { getRuntimeConfig } from '@/platform/runtime/runtime-config'

type ResponseType = 'json' | 'text' | 'blob' | 'void'

export interface ApiRequestOptions extends Omit<RequestInit, 'body'> {
  body?: BodyInit | object | null
  query?: Record<string, string | number | boolean | null | undefined>
  skipAuth?: boolean
  retryOnUnauthorized?: boolean
  /** 是否对幂等只读请求执行短暂故障重试。 */
  retryTransientRead?: boolean
  /** 只读请求的最大重试次数。 */
  transientRetryCount?: number
  /** 只读请求重试的基础退避时间，单位为毫秒。 */
  transientRetryBaseDelayMs?: number
  responseType?: ResponseType
  /** 明确以结构化正文表达业务状态的非 2xx 响应。 */
  acceptStatus?: readonly number[]
}

const TRANSIENT_READ_STATUSES = new Set([429, 502, 503, 504])
const DEFAULT_TRANSIENT_RETRY_COUNT = 2
const DEFAULT_TRANSIENT_RETRY_BASE_DELAY_MS = 150
const MAX_TRANSIENT_RETRY_DELAY_MS = 2_000

interface HttpClientHooks {
  getAccessToken: () => string | null
  refreshAccessToken: () => Promise<boolean>
  onUnauthorized: () => void
  onForbidden?: () => void
}

let hooks: HttpClientHooks = {
  getAccessToken: () => null,
  refreshAccessToken: async () => false,
  onUnauthorized: () => undefined,
}

export function configureHttpClient(nextHooks: HttpClientHooks): void {
  hooks = nextHooks
}

function buildUrl(path: string, query?: ApiRequestOptions['query'], version: 1 | 2 = 1): string {
  let baseUrl = getRuntimeConfig().apiBaseUrl.replace(/\/$/, '')
  if (version === 2) {
    // 保留反向代理前缀，避免在 v1 基址之后拼接第二段 /api/v2。
    if (!/\/v1$/.test(baseUrl) || !/^\/(?!\/)/.test(path)) throw new Error('工作台 API 地址无效')
    baseUrl = baseUrl.replace(/\/v1$/, '/v2')
  }
  const normalizedPath = path.startsWith('/') ? path : `/${path}`
  const url = new URL(`${baseUrl}${normalizedPath}`)
  if (query) {
    for (const [key, value] of Object.entries(query)) {
      if (value !== null && value !== undefined) {
        url.searchParams.set(key, String(value))
      }
    }
  }
  return url.toString()
}

function recheckForbidden(response: Response, path: string, token: string | null): void {
  if (response.status === 403 && token && token === hooks.getAccessToken() && !/^\/?(?:auth\/|system\/(?:me|bootstrap)$)/.test(path)) {
    invalidateWorkbenchSnapshots()
    hooks.onForbidden?.()
  }
}

function isPlainJsonBody(body: unknown): body is object {
  return (
    typeof body === 'object' &&
    body !== null &&
    !(body instanceof FormData) &&
    !(body instanceof Blob) &&
    !(body instanceof URLSearchParams) &&
    !(body instanceof ArrayBuffer)
  )
}

async function parseErrorPayload(response: Response): Promise<{ message: string; code?: string; details?: unknown }> {
  try {
    const payload = (await response.json()) as Record<string, unknown>
    const errorPayload = payload.error
    if (errorPayload && typeof errorPayload === 'object') {
      const errorRecord = errorPayload as Record<string, unknown>
      return {
        message: String(errorRecord.message ?? payload.message ?? response.statusText),
        code: typeof errorRecord.code === 'string' ? errorRecord.code : undefined,
        details: errorRecord.details,
      }
    }
    return { message: response.statusText || translate('errors.requestFailed') }
  } catch {
    return { message: response.statusText || translate('errors.requestFailed') }
  }
}

async function handleResponse<T>(response: Response, responseType: ResponseType, acceptStatus?: readonly number[]): Promise<T> {
  if (!response.ok && !acceptStatus?.includes(response.status)) {
    const payload = await parseErrorPayload(response)
    throw new ApiError(response.status, {
      ...payload,
      requestId: response.headers.get('x-request-id'),
    })
  }

  if (responseType === 'void' || response.status === 204 || response.status === 304) {
    return undefined as T
  }
  if (responseType === 'blob') {
    return (await response.blob()) as T
  }
  if (responseType === 'text') {
    return (await response.text()) as T
  }
  return (await response.json()) as T
}

/** 取消只结束当前调用的等待。共享续期有独立的期限，其他请求仍然可以复用。 */
async function waitForRequest<T>(signal: AbortSignal | null | undefined, request: () => Promise<T>): Promise<T> {
  if (!signal) return request()
  signal.throwIfAborted()
  let cancel!: () => void
  const aborted = new Promise<never>((_, reject) => {
    cancel = () => reject(signal.reason)
    signal.addEventListener('abort', cancel, { once: true })
  })
  try {
    return await Promise.race([request(), aborted])
  } finally {
    signal.removeEventListener('abort', cancel)
  }
}

/** multipart 上传需要浏览器提供字节进度，同时沿用普通接口的身份与错误处理。 */
export async function uploadForm<T>(
  path: string, form: FormData, signal: AbortSignal,
  onProgress: (fraction: number) => void, retryAuth = true,
): Promise<T> {
  signal.throwIfAborted()
  const token = hooks.getAccessToken()
  const response = await new Promise<Response>((resolve, reject) => {
    const request = new XMLHttpRequest()
    request.open('POST', buildUrl(path))
    for (const [key, value] of Object.entries(buildBearerAuthHeader(token))) {
      request.setRequestHeader(key, value)
    }
    request.upload.onprogress = event => {
      if (event.lengthComputable && event.total) onProgress(event.loaded / event.total)
    }
    const abort = () => request.abort()
    signal.addEventListener('abort', abort, { once: true })
    request.onloadend = () => signal.removeEventListener('abort', abort)
    request.onabort = () => reject(new DOMException('Aborted', 'AbortError'))
    request.onerror = () => reject(new TypeError(translate('errors.requestFailed')))
    request.onload = () => resolve(new Response(request.responseText, {
      status: request.status, statusText: request.statusText,
      headers: { 'x-request-id': request.getResponseHeader('x-request-id') || '' },
    }))
    request.send(form)
  })
  if (response.status === 401 && retryAuth && token === hooks.getAccessToken()) {
    const refreshed = await waitForRequest(signal, () => hooks.refreshAccessToken())
    signal.throwIfAborted()
    if (refreshed) return uploadForm<T>(path, form, signal, onProgress, false)
    if (token === hooks.getAccessToken()) hooks.onUnauthorized()
  }
  recheckForbidden(response, path, token)
  if (response.ok) invalidateWorkbenchSnapshots()
  return handleResponse<T>(response, 'json')
}

async function sendRequest(path: string, options: ApiRequestOptions, version: 1 | 2): Promise<Response> {
  const {
    body,
    query,
    skipAuth,
    retryOnUnauthorized = true,
    retryTransientRead,
    transientRetryCount,
    transientRetryBaseDelayMs,
    responseType: _responseType,
    acceptStatus,
    ...requestInit
  } = options
  const headers = new Headers(requestInit.headers)
  const token = skipAuth ? null : hooks.getAccessToken()
  if (!skipAuth) {
    for (const [key, value] of Object.entries(buildBearerAuthHeader(token))) {
      headers.set(key, value)
    }
  }

  let requestBody: BodyInit | undefined
  if (body !== null && body !== undefined) {
    if (isPlainJsonBody(body)) {
      headers.set('Content-Type', 'application/json')
      requestBody = JSON.stringify(body)
    } else {
      requestBody = body as BodyInit
    }
  }

  const response = await fetchWithTransientReadRetry(
    buildUrl(path, query, version),
    {
      ...requestInit,
      headers,
      body: requestBody,
    },
    { retryTransientRead, transientRetryCount, transientRetryBaseDelayMs },
  )

  requestInit.signal?.throwIfAborted()
  if (response.status === 401 && !skipAuth && retryOnUnauthorized && token === hooks.getAccessToken()) {
    const refreshed = await waitForRequest(requestInit.signal, () => hooks.refreshAccessToken())
    requestInit.signal?.throwIfAborted()
    if (refreshed) {
      return sendRequest(path, { ...options, retryOnUnauthorized: false }, version)
    }
    if (token === hooks.getAccessToken()) hooks.onUnauthorized()
  }

  recheckForbidden(response, path, token)
  if (response.ok && !isReadMethod(requestInit.method) && !skipAuth) invalidateWorkbenchSnapshots()
  if (!response.ok && !acceptStatus?.includes(response.status)) await handleResponse<void>(response, 'void')
  return response
}

export async function apiRequest<T>(path: string, options: ApiRequestOptions = {}): Promise<T> {
  return waitForRequest(options.signal, async () =>
    handleResponse<T>(await sendRequest(path, options, 1), options.responseType ?? 'json', options.acceptStatus))
}

/** v2 禁止重定向。带副作用的请求即使在身份续期后也只能通过操作号对账。 */
export function apiV2Response(path: string, options: ApiRequestOptions = {}): Promise<Response> {
  return sendRequest(path, {
    ...options,
    redirect: 'error',
    retryOnUnauthorized: isReadMethod(options.method) && options.retryOnUnauthorized !== false,
  }, 2)
}

/** 将等待上限覆盖到登录续期和响应正文。超时只中断浏览器等待，写操作仍按操作编号核对。 */
export async function apiV2Request<T>(path: string, options: ApiRequestOptions = {}): Promise<T> {
  const transfer = options.body instanceof FormData || options.responseType === 'blob'
  const timeout = transfer ? 300_000 : isReadMethod(options.method) ? 20_000 : 120_000
  const controller = new AbortController()
  const signal = options.signal ? AbortSignal.any([controller.signal, options.signal]) : controller.signal
  const timer = setTimeout(() => {
    controller.abort(new DOMException(translate('errors.connectionFailed'), 'TimeoutError'))
  }, timeout)
  try {
    return await waitForRequest(signal, async () =>
      handleResponse<T>(await apiV2Response(path, { ...options, signal }), options.responseType ?? 'json', options.acceptStatus))
  } finally {
    clearTimeout(timer)
  }
}

export async function apiRequestWithHeaders<T>(
  path: string,
  options: ApiRequestOptions = {},
): Promise<{ payload: T; headers: Headers }> {
  const response = await sendRequest(path, { method: 'GET', retryOnUnauthorized: false, ...options }, 1)
  const payload = await handleResponse<T>(response, options.responseType ?? 'json', options.acceptStatus)
  return { payload, headers: response.headers }
}

function isReadMethod(method: string | undefined): boolean {
  const normalizedMethod = (method ?? 'GET').toUpperCase()
  return normalizedMethod === 'GET' || normalizedMethod === 'HEAD'
}

function isAbortError(error: unknown, signal: AbortSignal | null | undefined): boolean {
  return (
    signal?.aborted === true
    || (typeof error === 'object'
      && error !== null
      && 'name' in error
      && error.name === 'AbortError')
  )
}

function parseRetryAfterMs(response: Response): number | null {
  const value = response.headers.get('retry-after')
  if (!value) {
    return null
  }
  const seconds = Number(value)
  if (Number.isFinite(seconds) && seconds >= 0) {
    return Math.min(seconds * 1_000, MAX_TRANSIENT_RETRY_DELAY_MS)
  }
  const retryAt = Date.parse(value)
  if (Number.isNaN(retryAt)) {
    return null
  }
  return Math.min(Math.max(retryAt - Date.now(), 0), MAX_TRANSIENT_RETRY_DELAY_MS)
}

function waitForRetry(delayMs: number, signal: AbortSignal | null | undefined): Promise<void> {
  if (signal?.aborted) {
    return Promise.reject(signal.reason ?? new DOMException('Request aborted', 'AbortError'))
  }
  return new Promise((resolve, reject) => {
    const timeoutId = globalThis.setTimeout(() => {
      signal?.removeEventListener('abort', onAbort)
      resolve()
    }, delayMs)
    const onAbort = (): void => {
      globalThis.clearTimeout(timeoutId)
      reject(signal?.reason ?? new DOMException('Request aborted', 'AbortError'))
    }
    signal?.addEventListener('abort', onAbort, { once: true })
  })
}

async function discardResponseBody(response: Response): Promise<void> {
  try {
    await response.body?.cancel()
  } catch {
    // 重试前释放连接即可；部分测试或旧浏览器不支持取消空响应体。
  }
}

async function fetchWithTransientReadRetry(
  url: string,
  requestInit: RequestInit,
  options: Pick<
    ApiRequestOptions,
    'retryTransientRead' | 'transientRetryCount' | 'transientRetryBaseDelayMs'
  >,
): Promise<Response> {
  const retryEnabled = options.retryTransientRead !== false && isReadMethod(requestInit.method)
  const retryCount = retryEnabled
    ? Math.min(Math.max(Math.trunc(options.transientRetryCount ?? DEFAULT_TRANSIENT_RETRY_COUNT), 0), 5)
    : 0
  const baseDelayMs = Math.min(
    Math.max(Math.trunc(options.transientRetryBaseDelayMs ?? DEFAULT_TRANSIENT_RETRY_BASE_DELAY_MS), 0),
    MAX_TRANSIENT_RETRY_DELAY_MS,
  )

  for (let attempt = 0; ; attempt += 1) {
    try {
      const response = await fetch(url, requestInit)
      if (attempt >= retryCount || !TRANSIENT_READ_STATUSES.has(response.status)) {
        return response
      }
      const delayMs = parseRetryAfterMs(response) ?? Math.min(baseDelayMs * 2 ** attempt, MAX_TRANSIENT_RETRY_DELAY_MS)
      await discardResponseBody(response)
      await waitForRetry(delayMs, requestInit.signal)
    } catch (error) {
      if (isAbortError(error, requestInit.signal)) {
        throw error
      }
      if (attempt >= retryCount) {
        if (error instanceof TypeError) {
          throw new ApiError(0, {
            code: 'network_error',
            message: translate('errors.connectionFailed'),
            details: { original_message: error.message },
          })
        }
        throw error
      }
      const delayMs = Math.min(baseDelayMs * 2 ** attempt, MAX_TRANSIENT_RETRY_DELAY_MS)
      await waitForRetry(delayMs, requestInit.signal)
    }
  }
}

export function buildApiContentUrl(pathOrUrl: string): string {
  if (/^https?:\/\//.test(pathOrUrl)) {
    return pathOrUrl
  }
  return buildUrl(pathOrUrl)
}
