import { expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

it('initializes only Chinese, shares locale loading and preserves every dictionary', async () => {
  vi.resetModules()
  const { i18n, loadI18nLocale } = await import('./index')
  expect(i18n.global.availableLocales).toEqual(['zh-CN'])
  const pending = loadI18nLocale('en-US')
  expect(loadI18nLocale('en-US')).toBe(pending)
  await pending
  expect(i18n.global.availableLocales).toEqual(['en-US', 'zh-CN'])
  const { messages } = await import('./messages')
  for (const locale of ['zh-CN', 'en-US', 'ja-JP', 'ko-KR'] as const) {
    await loadI18nLocale(locale)
    expect(i18n.global.getLocaleMessage(locale)).toEqual(messages[locale])
  }
})

it('keeps the most recent language choice when earlier loading completes later', async () => {
  vi.resetModules()
  setActivePinia(createPinia())
  const { usePreferencesStore } = await import('@/app/stores/preferences.store')
  const { i18n } = await import('./index')
  const store = usePreferencesStore()
  await Promise.all([store.setLocale('ja-JP'), store.setLocale('zh-CN')])
  expect(store.locale).toBe('zh-CN')
  expect(i18n.global.locale.value).toBe('zh-CN')
  expect(document.documentElement.lang).toBe('zh-CN')
  expect(localStorage.getItem('amvision.web-ui.locale')).toBe('zh-CN')
})

it('preserves current preferences on a failed load and permits retry', async () => {
  vi.resetModules()
  setActivePinia(createPinia())
  const { usePreferencesStore } = await import('@/app/stores/preferences.store')
  const { i18n } = await import('./index')
  const store = usePreferencesStore()
  await store.setLocale('zh-CN')
  const original = i18n.global.setLocaleMessage.bind(i18n.global)
  const install = vi.spyOn(i18n.global, 'setLocaleMessage')
    .mockImplementationOnce(() => { throw new Error('locale unavailable') })
    .mockImplementation(original)
  await expect(store.setLocale('ko-KR')).rejects.toThrow('locale unavailable')
  expect(store.locale).toBe('zh-CN')
  expect(localStorage.getItem('amvision.web-ui.locale')).toBe('zh-CN')
  await store.setLocale('ko-KR')
  expect(store.locale).toBe('ko-KR')
  install.mockRestore()
})

it('restores the saved language without rewriting browser storage', async () => {
  vi.resetModules()
  setActivePinia(createPinia())
  localStorage.setItem('amvision.web-ui.locale', 'en-US')
  const write = vi.spyOn(Storage.prototype, 'setItem')
  const { usePreferencesStore } = await import('@/app/stores/preferences.store')
  const store = usePreferencesStore()
  await store.initializePreferences()
  expect(store.locale).toBe('en-US')
  expect(document.documentElement.lang).toBe('en-US')
  expect(write).not.toHaveBeenCalled()
  write.mockRestore()
})
