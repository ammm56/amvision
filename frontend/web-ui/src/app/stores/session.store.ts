import { defineStore } from 'pinia'

import { useAppStore } from './app.store'
import { usePreferencesStore } from './preferences.store'
import { useProjectStore } from './project.store'
import { ApiError } from '@/shared/api/error'
import { apiRequest } from '@/shared/api/http-client'
import { invalidateWorkbenchSnapshots } from '@/shared/api/workbench-snapshot'
import type { AuthLoginResponse, CurrentUser, LocalAuthUser, SystemBootstrapResponse } from '@/shared/contracts'
import { getRuntimeConfig } from '@/platform/runtime/runtime-config'
import { readStorageValue, removeStorageValue, writeStorageValue } from '@/platform/storage/browser-storage'
import { translate } from '@/platform/i18n'
import { useTaskStore } from '@/modules/tasks/stores/task.store'

type CredentialKind = 'session' | 'user-token' | 'static-bearer' | null
type LoginState = 'checking' | 'auto-authenticated' | 'authenticated' | 'manual-login-required' | 'offline' | 'failed'

const SESSION_TOKEN_KEY = 'amvision.web-ui.session-token'
const REFRESH_TOKEN_KEY = 'amvision.web-ui.refresh-token'
const TOKEN_EXPIRES_AT_KEY = 'amvision.web-ui.token-expires-at'
const REFRESH_EXPIRES_AT_KEY = 'amvision.web-ui.refresh-expires-at'
const USER_TOKEN_KEY = 'amvision.web-ui.user-token'
const PERMISSIONS_REFRESH_INTERVAL_MS = 10_000
const SESSION_REFRESH_TIMEOUT_MS = 30_000

function samePermissions(left: readonly string[] | null | undefined, right: readonly string[] | null | undefined): boolean {
  if (left == null || right == null) return left == null && right == null
  return left.length === right.length && left.every(value => right.includes(value))
}

function sameAccess(user: CurrentUser, current: CurrentUser | null): boolean {
  return current !== null && user.principal_id === current.principal_id
    && samePermissions(user.project_ids, current.project_ids)
    && samePermissions(user.scopes, current.scopes)
    && samePermissions(user.allowed_pages, current.allowed_pages)
}

interface LoginInput {
  username: string
  password: string
  providerId?: string
}

function getManualLoginRequired(): boolean {
  const runtimeConfig = getRuntimeConfig()
  return readStorageValue(runtimeConfig.auth.manualLoginRequiredKey, runtimeConfig.storage.manualLoginStorage) === 'true'
}

function isLocalWorkbench(apiBaseUrl: string): boolean {
  const local = (url: URL) => ['http:', 'https:'].includes(url.protocol)
    && ['localhost', '127.0.0.1', '[::1]'].includes(url.hostname)
  try {
    const page = new URL(window.location.href)
    return local(page) && local(new URL(apiBaseUrl, page))
  } catch {
    return false
  }
}

function setManualLoginRequired(required: boolean): void {
  const runtimeConfig = getRuntimeConfig()
  if (required) {
    writeStorageValue(runtimeConfig.auth.manualLoginRequiredKey, 'true', runtimeConfig.storage.manualLoginStorage)
    return
  }
  removeStorageValue(runtimeConfig.auth.manualLoginRequiredKey, runtimeConfig.storage.manualLoginStorage)
}

function writeOptionalStorageValue(
  key: string,
  value: string | null,
  storageKind: 'localStorage' | 'sessionStorage' | 'memory',
): void {
  if (value === null) {
    removeStorageValue(key, storageKind)
    return
  }
  writeStorageValue(key, value, storageKind)
}

function normalizeLoginUser(user: LocalAuthUser): CurrentUser {
  return {
    principal_id: user.user_id,
    principal_type: user.principal_type,
    project_ids: user.project_ids,
    scopes: user.scopes,
    allowed_pages: user.allowed_pages ?? null,
    username: user.username,
    display_name: user.display_name,
    auth_provider_kind: user.provider_kind,
    auth_credential_kind: 'session',
  }
}

export const useSessionStore = defineStore('session', {
  state: () => ({
    isInitialized: false,
    authMode: null as string | null,
    bearerAuthEnabled: false,
    websocketQueryTokenEnabled: false,
    currentUser: null as CurrentUser | null,
    credentialKind: null as CredentialKind,
    accessToken: null as string | null,
    refreshToken: null as string | null,
    tokenExpiresAt: null as string | null,
    refreshExpiresAt: null as string | null,
    manualLoginRequired: false,
    defaultAutoLoginAvailable: false,
    loginState: 'checking' as LoginState,
    lastAuthError: null as string | null,
    bootstrap: null as SystemBootstrapResponse | null,
    refreshPromise: null as Promise<boolean> | null,
    permissionsPromise: null as Promise<void> | null,
    permissionsToken: null as string | null,
    permissionsCheckedAt: 0,
    accessRevision: 0,
    deviceBootstrapPromise: null as Promise<SystemBootstrapResponse | null> | null,
    deviceBootstrapToken: null as string | null,
    deviceBootstrapRevision: -1,
  }),
  getters: {
    isAuthenticated: (state) => Boolean(state.currentUser && state.accessToken),
    displayName: (state) => state.currentUser?.display_name || state.currentUser?.username || state.currentUser?.principal_id || '',
  },
  actions: {
    async refreshPermissions(options: { background?: boolean; afterMutation?: boolean } = {}): Promise<void> {
      if (!this.isAuthenticated) return
      const token = this.accessToken
      if (this.permissionsPromise && this.permissionsToken === token) {
        await this.permissionsPromise
        if (options.afterMutation && token === this.accessToken) await this.refreshPermissions()
        return
      }
      if (options.background && this.permissionsToken === token && Date.now() - this.permissionsCheckedAt < PERMISSIONS_REFRESH_INTERVAL_MS) return
      const principalId = this.currentUser?.principal_id
      this.permissionsToken = token
      this.permissionsCheckedAt = Date.now()
      const pending = (async () => {
        try {
          const user = await apiRequest<CurrentUser>('/system/me', {
            signal: AbortSignal.timeout(3000), retryTransientRead: false,
          })
          if (this.currentUser?.principal_id !== principalId || this.accessToken !== token) return
          const projectRangeChanged = !samePermissions(user.project_ids, this.currentUser?.project_ids)
          const scopesChanged = !samePermissions(user.scopes, this.currentUser?.scopes)
          const principalChanged = user.principal_id !== this.currentUser?.principal_id
          if (!sameAccess(user, this.currentUser)) {
            invalidateWorkbenchSnapshots()
            useTaskStore().$reset()
            this.accessRevision++
          }
          if (JSON.stringify(user) !== JSON.stringify(this.currentUser)) this.currentUser = user
          if (principalChanged || projectRangeChanged || scopesChanged) {
            useProjectStore().$reset()
            await this.loadBootstrap({ includeDevices: false })
            if (this.accessToken === token) void useProjectStore().loadProjects()
          }
        } catch {
          // 导航和窗口重新获得焦点时刷新即可；短暂断网不清除登录，也不干预运行服务。
        }
      })()
      this.permissionsPromise = pending
      try {
        await pending
      } finally {
        if (this.permissionsPromise === pending) this.permissionsPromise = null
      }
    },
    async loadBootstrap(options: { skipAuth?: boolean; includeDevices?: boolean } = {}): Promise<SystemBootstrapResponse> {
      const token = this.accessToken
      const accessRevision = this.accessRevision
      const bootstrap = await apiRequest<SystemBootstrapResponse>('/system/bootstrap', {
        query: options.includeDevices === undefined ? undefined : { include_devices: options.includeDevices },
        skipAuth: options.skipAuth ?? false,
      })
      if (token !== this.accessToken || accessRevision !== this.accessRevision) return bootstrap
      if (
        options.includeDevices === false
        && this.bootstrap?.devices
        && Object.keys(this.bootstrap.devices).length > 0
        && Object.keys(bootstrap.devices ?? {}).length === 0
      ) {
        bootstrap.devices = this.bootstrap.devices
      }
      this.bootstrap = bootstrap
      this.authMode = bootstrap.auth_mode
      this.bearerAuthEnabled = bootstrap.bearer_auth_enabled
      this.websocketQueryTokenEnabled = bootstrap.websocket_query_token_enabled
      return bootstrap
    },
    async ensureDeviceBootstrap(): Promise<SystemBootstrapResponse | null> {
      const devices = this.bootstrap?.devices
      if (devices && Object.keys(devices).length > 0) {
        return this.bootstrap
      }
      const token = this.accessToken
      const revision = this.accessRevision
      if (this.deviceBootstrapPromise && this.deviceBootstrapToken === token && this.deviceBootstrapRevision === revision) {
        return this.deviceBootstrapPromise
      }
      // 多个向导和抽屉同时打开时共用探测；权限或会话变化后不得复用旧请求。
      const pending = this.loadBootstrap({ includeDevices: true })
        .then(bootstrap => token === this.accessToken && revision === this.accessRevision ? bootstrap : null)
        .catch(() => token === this.accessToken && revision === this.accessRevision ? this.bootstrap : null)
      this.deviceBootstrapPromise = pending
      this.deviceBootstrapToken = token
      this.deviceBootstrapRevision = revision
      try {
        return await pending
      } finally {
        // 失败不缓存；旧请求结束也不能清除新账号正在等待的请求。
        if (this.deviceBootstrapPromise === pending) {
          this.deviceBootstrapPromise = null
          this.deviceBootstrapToken = null
          this.deviceBootstrapRevision = -1
        }
      }
    },
    hasScopes(requiredScopes: string[]): boolean {
      const grantedScopes = this.currentUser?.scopes ?? []
      return requiredScopes.every((requiredScope) =>
        grantedScopes.some((grantedScope) => {
          if (grantedScope === '*' || grantedScope === requiredScope) {
            return true
          }
          return grantedScope.endsWith(':*') && requiredScope.startsWith(grantedScope.slice(0, -1))
        }),
      )
    },
    async initializeSession(): Promise<void> {
      this.loginState = 'checking'
      this.lastAuthError = null
      this.defaultAutoLoginAvailable = false
      this.manualLoginRequired = getManualLoginRequired()

      const storage = getRuntimeConfig().storage.sessionTokenStorage
      const restoredSessionToken = readStorageValue(SESSION_TOKEN_KEY, storage)
      if (!this.manualLoginRequired && restoredSessionToken) {
        this.accessToken = restoredSessionToken
        this.refreshToken = readStorageValue(REFRESH_TOKEN_KEY, storage)
        this.credentialKind = 'session'
        if (await this.loadCurrentUser('authenticated', { includeDevices: false })) {
          useAppStore().setBackendConnectionState('online')
          this.isInitialized = true
          return
        }
      }

      try {
        await this.loadBootstrap({ skipAuth: true, includeDevices: false })
        useAppStore().setBackendConnectionState('online')
      } catch (error) {
        this.isInitialized = true
        this.loginState = 'offline'
        this.lastAuthError = error instanceof Error ? error.message : translate('auth.backendConnectionFailed')
        useAppStore().setBackendConnectionState('offline')
        return
      }

      if (this.manualLoginRequired) {
        this.isInitialized = true
        this.loginState = 'manual-login-required'
        return
      }

      const storedUserToken = readStorageValue(USER_TOKEN_KEY, 'localStorage')
      const { auth, apiBaseUrl } = getRuntimeConfig()
      const defaultUserToken = auth.defaultUserToken
      const candidateUserToken = storedUserToken || defaultUserToken
      this.defaultAutoLoginAvailable = Boolean(defaultUserToken && auth.autoLoginEnabled === true
        && isLocalWorkbench(apiBaseUrl) && this.bootstrap?.default_auto_login_allowed === true)

      if (auth.autoLoginEnabled === true && candidateUserToken && (candidateUserToken !== defaultUserToken || this.defaultAutoLoginAvailable)) {
        this.accessToken = candidateUserToken
        this.refreshToken = null
        this.credentialKind = 'user-token'
        const validated = await this.loadCurrentUser('auto-authenticated', { includeDevices: false })
        if (validated) {
          this.isInitialized = true
          return
        }
      }

      this.isInitialized = true
      this.loginState = 'manual-login-required'
    },
    async loadCurrentUser(successState: LoginState, options: { includeDevices?: boolean } = {}): Promise<boolean> {
      try {
        const bootstrapOptions = { includeDevices: options.includeDevices ?? true }
        const bootstrap = await this.loadBootstrap(bootstrapOptions).catch(() => null)
        // 已认证的 bootstrap 使用与 /system/me 相同的主体契约。
        // 匿名结果继续走 /system/me，保留失效 Session 的刷新和鉴权错误处理。
        const currentUser = bootstrap?.current_user
          ? { ...bootstrap.current_user, auth_mode: bootstrap.auth_mode }
          : await apiRequest<CurrentUser>('/system/me')
        this.currentUser = currentUser
        usePreferencesStore().setStartupPrincipal(currentUser)
        this.credentialKind = (currentUser.auth_credential_kind ?? this.credentialKind) as CredentialKind
        if (!bootstrap?.current_user) {
          // 当前用户已完成鉴权，bootstrap 刷新失败时保留现有主体状态。
          await this.loadBootstrap(bootstrapOptions).catch(() => null)
        }
        this.loginState = successState
        this.lastAuthError = null
        return true
      } catch (error) {
        this.currentUser = null
        this.accessToken = null
        this.refreshToken = null
        this.credentialKind = null
        this.lastAuthError = error instanceof Error ? error.message : translate('auth.sessionValidationFailed')
        return false
      }
    },
    async login(input: LoginInput): Promise<void> {
      const response = await apiRequest<AuthLoginResponse>('/auth/login', {
        method: 'POST',
        skipAuth: true,
        body: {
          provider_id: input.providerId ?? 'local',
          username: input.username,
          password: input.password,
        },
      })
      this.applyLoginResponse(response)
      await this.loadBootstrap({ includeDevices: false })
      setManualLoginRequired(false)
      this.manualLoginRequired = false
      this.isInitialized = true
      this.loginState = 'authenticated'
    },
    applyLoginResponse(response: AuthLoginResponse): void {
      const previous = this.currentUser
      this.accessToken = response.access_token
      this.refreshToken = response.refresh_token
      this.tokenExpiresAt = response.expires_at
      this.refreshExpiresAt = response.refresh_expires_at
      const user = normalizeLoginUser(response.user)
      if (!sameAccess(user, previous)) {
        invalidateWorkbenchSnapshots()
        useTaskStore().$reset()
        this.accessRevision++
      }
      this.currentUser = user
      if (user.principal_id !== previous?.principal_id
        || !samePermissions(user.project_ids, previous.project_ids)
        || !samePermissions(user.scopes, previous.scopes)) useProjectStore().$reset()
      usePreferencesStore().setStartupPrincipal(this.currentUser)
      this.credentialKind = 'session'
      writeStorageValue(SESSION_TOKEN_KEY, response.access_token, getRuntimeConfig().storage.sessionTokenStorage)
      writeStorageValue(REFRESH_TOKEN_KEY, response.refresh_token, getRuntimeConfig().storage.sessionTokenStorage)
      writeOptionalStorageValue(TOKEN_EXPIRES_AT_KEY, response.expires_at, getRuntimeConfig().storage.sessionTokenStorage)
      writeOptionalStorageValue(REFRESH_EXPIRES_AT_KEY, response.refresh_expires_at, getRuntimeConfig().storage.sessionTokenStorage)
    },
    async refreshAccessToken(): Promise<boolean> {
      if (this.credentialKind !== 'session' || !this.refreshToken) {
        return false
      }
      if (this.refreshPromise) {
        return this.refreshPromise
      }
      const pending = this.performRefresh()
      this.refreshPromise = pending
      try {
        return await pending
      } finally {
        if (this.refreshPromise === pending) this.refreshPromise = null
      }
    },
    async performRefresh(): Promise<boolean> {
      const refreshToken = this.refreshToken
      const previousUser = this.currentUser
      // 续期会轮换凭据，单个等待者离开时仍应让其他请求取得新凭据。
      const controller = new AbortController()
      const timer = setTimeout(() => {
        controller.abort(new DOMException(translate('errors.connectionFailed'), 'TimeoutError'))
      }, SESSION_REFRESH_TIMEOUT_MS)
      try {
        const response = await apiRequest<AuthLoginResponse>('/auth/refresh', {
          method: 'POST',
          skipAuth: true,
          signal: controller.signal,
          body: { refresh_token: refreshToken },
        })
        if (this.refreshToken !== refreshToken) return false
        this.applyLoginResponse(response)
        const user = this.currentUser
        if (previousUser && user && !sameAccess(user, previousUser)) {
          void this.loadBootstrap({ includeDevices: false })
            .then(() => {
              if (this.accessToken === response.access_token) return useProjectStore().loadProjects()
            })
            .catch(() => undefined)
        }
        return true
      } catch (error) {
        // false 会触发调用方清理身份。断网、超时与服务故障应保留会话供下次请求续期。
        if (!(error instanceof ApiError) || error.status !== 401) throw error
        if (this.refreshToken === refreshToken) this.clearForAuthFailure()
        return false
      } finally {
        clearTimeout(timer)
      }
    },
    async logout(): Promise<void> {
      const serverLogout = this.credentialKind === 'session' && this.accessToken
        ? apiRequest<void>('/auth/logout', { method: 'POST', responseType: 'void', retryOnUnauthorized: false })
        : null
      this.clearCredentials()
      setManualLoginRequired(true)
      this.manualLoginRequired = true
      this.isInitialized = true
      this.loginState = 'manual-login-required'
      if (serverLogout) {
        try {
          await serverLogout
        } catch (error) {
          if (!(error instanceof ApiError) || error.status !== 401) {
            this.lastAuthError = error instanceof Error ? error.message : translate('auth.logoutFailed')
          }
        }
      }
      try {
        if (!this.isAuthenticated) await this.loadBootstrap({ skipAuth: true })
      } catch {
        // 登出后刷新匿名 bootstrap 失败不影响本地凭据清理。
      }
    },
    clearForAuthFailure(): void {
      this.clearCredentials()
      this.isInitialized = true
      this.loginState = 'manual-login-required'
    },
    clearCredentials(): void {
      invalidateWorkbenchSnapshots()
      this.defaultAutoLoginAvailable = false
      useTaskStore().$reset()
      this.accessRevision++
      this.permissionsToken = null
      this.permissionsCheckedAt = 0
      this.permissionsPromise = null
      this.refreshPromise = null
      this.deviceBootstrapPromise = null
      this.deviceBootstrapToken = null
      this.deviceBootstrapRevision = -1
      useProjectStore().forgetSelection()
      useProjectStore().$reset()
      this.bootstrap = null
      usePreferencesStore().setStartupPrincipal(null)
      this.currentUser = null
      this.accessToken = null
      this.refreshToken = null
      this.tokenExpiresAt = null
      this.refreshExpiresAt = null
      this.credentialKind = null
      removeStorageValue(SESSION_TOKEN_KEY, getRuntimeConfig().storage.sessionTokenStorage)
      removeStorageValue(REFRESH_TOKEN_KEY, getRuntimeConfig().storage.sessionTokenStorage)
      removeStorageValue(TOKEN_EXPIRES_AT_KEY, getRuntimeConfig().storage.sessionTokenStorage)
      removeStorageValue(REFRESH_EXPIRES_AT_KEY, getRuntimeConfig().storage.sessionTokenStorage)
    },
  },
})
