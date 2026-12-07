import type { RouteRecordRaw } from 'vue-router'

const SettingsDiagnosticsPage = async () => {
  const [page] = await Promise.all([import('./pages/SettingsDiagnosticsPage.vue'), import('./settings.css')])
  return page
}

export const settingsRoutes: RouteRecordRaw[] = [
  {
    path: '/settings',
    component: SettingsDiagnosticsPage,
    meta: { requiredScopes: [], fullBleed: true },
  },
]
