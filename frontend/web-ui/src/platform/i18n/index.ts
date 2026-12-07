import type { App } from 'vue'
import { createI18n } from 'vue-i18n'

import { defaultLocale, type SupportedLocale } from './locales'
import type { MessageSchema } from './messages'
import defaultMessages from './messages/zh-CN.json'

export const i18n = createI18n({
  legacy: false,
  locale: defaultLocale,
  fallbackLocale: defaultLocale,
  messages: { [defaultLocale]: defaultMessages } as Record<string, MessageSchema>,
})

const localeLoads = new Map<SupportedLocale, Promise<void>>()
const localeLoaders: Record<SupportedLocale, () => Promise<MessageSchema>> = {
  'zh-CN': async () => defaultMessages,
  'en-US': () => import('./messages/en-US.json').then(module => module.default),
  'ja-JP': () => import('./messages/ja-JP.json').then(module => module.default),
  'ko-KR': () => import('./messages/ko-KR.json').then(module => module.default),
}

/** 本地资源按语言加载；并发切换共享加载，失败不污染当前语言。 */
export function loadI18nLocale(locale: SupportedLocale): Promise<void> {
  if (i18n.global.availableLocales.includes(locale)) return Promise.resolve()
  const pending = localeLoads.get(locale)
  if (pending) return pending
  const load = localeLoaders[locale]().then(messages => {
    i18n.global.setLocaleMessage(locale, messages)
  }).finally(() => localeLoads.delete(locale))
  localeLoads.set(locale, load)
  return load
}

export function installI18n(app: App): void {
  app.use(i18n)
}

export function setI18nLocale(locale: SupportedLocale): void {
  const globalScope = i18n.global as unknown as { locale: SupportedLocale | { value: SupportedLocale } }
  if (typeof globalScope.locale === 'string') {
    globalScope.locale = locale
    return
  }
  globalScope.locale.value = locale
}

export function translate(key: string, params?: Record<string, string | number>): string {
  return params ? i18n.global.t(key, params) : i18n.global.t(key)
}

export function useTranslation(): {
  t: (key: string, params?: Record<string, string | number>) => string
} {
  return {
    t(key, params) {
      void i18n.global.locale.value
      return translate(key, params)
    },
  }
}

export { defaultLocale, isSupportedLocale, supportedLocaleOptions, type SupportedLocale } from './locales'
