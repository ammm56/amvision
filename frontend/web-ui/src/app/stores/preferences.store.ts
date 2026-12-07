import { defineStore } from 'pinia'

import { defaultLocale, isSupportedLocale, loadI18nLocale, setI18nLocale, type SupportedLocale } from '@/platform/i18n'
import { readStorageValue, writeStorageValue } from '@/platform/storage/browser-storage'
import { canAccessPage } from '@/platform/auth/page-access'
import type { CurrentUser } from '@/shared/contracts'
import { STARTUP_PAGE_STORAGE_KEY, startupStorageKey } from '../startup/startup-page-preference'
import type { BrowserStorageKind } from '@/shared/contracts'
import {
  createDefaultStartupPagePreference,
  readStartupPagePreference,
  type StartupPagePreference,
  writeStartupPagePreference,
} from '../startup/startup-page-preference'

export type ThemeMode = 'light' | 'dark'

const LOCALE_STORAGE_KEY = 'amvision.web-ui.locale'
const THEME_STORAGE_KEY = 'amvision.web-ui.theme'
const PREFERENCE_STORAGE_KIND: BrowserStorageKind = 'localStorage'

function readStoredValue(key: string): string | null {
  return readStorageValue(key, PREFERENCE_STORAGE_KIND)
}

function writeStoredValue(key: string, value: string): void {
  writeStorageValue(key, value, PREFERENCE_STORAGE_KIND)
}

function isThemeMode(value: string | null): value is ThemeMode {
  return value === 'light' || value === 'dark'
}

function applyDocumentLocale(locale: SupportedLocale): void {
  if (typeof document === 'undefined') return
  document.documentElement.lang = locale
}

function applyDocumentTheme(theme: ThemeMode): void {
  if (typeof document === 'undefined') return
  document.documentElement.dataset.theme = theme
  document.documentElement.style.colorScheme = theme
}

export const usePreferencesStore = defineStore('preferences', {
  state: () => ({
    locale: defaultLocale as SupportedLocale,
    theme: 'light' as ThemeMode,
    startupPage: createDefaultStartupPagePreference(),
    startupPrincipalId: null as string | null,
    localeRequest: 0,
  }),
  actions: {
    async initializePreferences(): Promise<void> {
      const storedLocale = readStoredValue(LOCALE_STORAGE_KEY)
      const storedTheme = readStoredValue(THEME_STORAGE_KEY)
      this.theme = isThemeMode(storedTheme) ? storedTheme : 'light'
      this.startupPage = createDefaultStartupPagePreference()
      applyDocumentTheme(this.theme)
      const locale = isSupportedLocale(storedLocale) ? storedLocale : defaultLocale
      try {
        await this.setLocale(locale, false)
      } catch {
        // 旧发行资源失效时仍允许启动；保留存储偏好供下次重试。
        this.locale = defaultLocale
        setI18nLocale(defaultLocale)
        applyDocumentLocale(defaultLocale)
      }
    },
    async setLocale(locale: SupportedLocale, persist = true): Promise<void> {
      const request = ++this.localeRequest
      try {
        await loadI18nLocale(locale)
      } catch (error) {
        if (request !== this.localeRequest) return
        throw error
      }
      if (request !== this.localeRequest) return
      if (persist) writeStoredValue(LOCALE_STORAGE_KEY, locale)
      this.locale = locale
      setI18nLocale(locale)
      applyDocumentLocale(locale)
    },
    setTheme(theme: ThemeMode): void {
      writeStoredValue(THEME_STORAGE_KEY, theme)
      this.theme = theme
      applyDocumentTheme(theme)
    },
    setStartupPrincipal(user: CurrentUser | null): void {
      if (this.startupPrincipalId === (user?.principal_id ?? null)) return
      this.startupPrincipalId = user?.principal_id ?? null
      this.startupPage = createDefaultStartupPagePreference()
      if (!user) return
      this.startupPage = readStartupPagePreference(user.principal_id)
      const key = startupStorageKey(user.principal_id)
      // 只在第一次遇到该账号时迁移合法旧配置；标记避免恢复默认后重复迁移。
      if (!readStorageValue(`${key}.migrated`, 'localStorage')) {
        if (!readStorageValue(key, 'localStorage') && readStorageValue(STARTUP_PAGE_STORAGE_KEY, 'localStorage')) {
          const old = readStartupPagePreference()
          if (old.mode === 'projects' && canAccessPage(user, 'projects') || old.mode === 'workflow-runtime-app-mode' && canAccessPage(user, 'workflow-app-mode') && (!user.project_ids.length || user.project_ids.includes(old.projectId))) {
            this.startupPage = old
            writeStartupPagePreference(old, user.principal_id)
          }
        }
        writeStorageValue(`${key}.migrated`, 'true', 'localStorage')
      }
    },
    setStartupPage(preference: StartupPagePreference): void {
      if (this.startupPrincipalId) writeStartupPagePreference(preference, this.startupPrincipalId)
      this.startupPage = preference
    },
    resetStartupPage(): void {
      this.setStartupPage(createDefaultStartupPagePreference())
    },
  },
})
