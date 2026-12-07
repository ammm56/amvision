import { createApp, nextTick } from 'vue'
import { createPinia } from 'pinia'

import App from './App.vue'
import { createAppRouter } from './router'
import { registerRouterGuards } from './router/guards'
import { usePreferencesStore } from './stores/preferences.store'
import { installLauncherThemeSync } from './launcher-theme'
import { useSessionStore } from './stores/session.store'
import { installI18n } from '@/platform/i18n'
import { configureHttpClient } from '@/shared/api/http-client'
import { loadRuntimeConfig } from '@/platform/runtime/runtime-config'
import {resultReasonLabelsKey} from '@/shared/ui/image-viewer/result-format'
import {connectorResultReasons} from '../../../../custom_nodes/connector_nodes/frontend/result-reasons'

export async function bootstrapApplication(): Promise<void> {
  await loadRuntimeConfig()

  const app = createApp(App)
  // 可信本地扩展的显示文本只在组合入口注册。
  app.provide(resultReasonLabelsKey,connectorResultReasons)
  const pinia = createPinia()
  const router = createAppRouter()

  app.use(pinia)
  await usePreferencesStore(pinia).initializePreferences()
  installLauncherThemeSync(usePreferencesStore(pinia))
  installI18n(app)

  configureHttpClient({
    getAccessToken: () => useSessionStore(pinia).accessToken,
    refreshAccessToken: () => useSessionStore(pinia).refreshAccessToken(),
    onUnauthorized: () => useSessionStore(pinia).clearForAuthFailure(),
    onForbidden: () => { void useSessionStore(pinia).refreshPermissions() },
  })

  registerRouterGuards(router, pinia)
  app.use(router)
  await router.isReady()
  app.mount('#app')
  await nextTick()
  document.documentElement.setAttribute('data-amvision-ui-ready', 'v1')
}
