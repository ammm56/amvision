import type { Pinia } from 'pinia'
import { watch } from 'vue'
import type { Router, RouteLocationNormalized } from 'vue-router'

import { useSessionStore } from '../stores/session.store'
import { canAccessPath, firstAccessiblePath, settingsPath } from '@/platform/auth/page-access'
import { findExtensionPage } from '@/platform/extensions/page-access'
import { refreshExtensions } from '@/platform/extensions/runtime'

export function registerRouterGuards(router: Router, pinia: Pinia): void {
  const sessionStore = useSessionStore(pinia)

  function checkAccess(to: RouteLocationNormalized) {
    const requiresAuth = to.meta.requiresAuth !== false

    if (!requiresAuth) {
      if (to.path === '/login' && sessionStore.isAuthenticated) {
        return { path: firstAccessiblePath(sessionStore.currentUser), replace: true }
      }
      return true
    }

    if (!sessionStore.isInitialized) {
      return { path: '/', replace: true, query: { redirect: to.fullPath } }
    }

    if (!sessionStore.isAuthenticated) {
      return { path: '/login', replace: true, query: { redirect: to.fullPath } }
    }

    if (to.path === '/settings' && !to.query.category && !canAccessPath(sessionStore.currentUser, to.fullPath)) {
      return { path: settingsPath(sessionStore.currentUser) ?? '/forbidden', replace: true }
    }
    if (!['/forbidden', '/not-found'].includes(to.path) && !canAccessPath(sessionStore.currentUser, to.fullPath)) {
      return { path: '/forbidden', replace: true }
    }
    const requiredScopes = to.meta.requiredScopes
    if (Array.isArray(requiredScopes) && requiredScopes.length > 0) {
      if (!sessionStore.hasScopes(requiredScopes)) {
        return { path: '/forbidden', replace: true }
      }
    }

    return true
  }

  router.beforeEach(checkAccess)
  router.beforeResolve(async to => {
    const result = checkAccess(to)
    if (result !== true || to.name !== 'extension-page') return result
    // 直达、刷新和历史导航也以重新鉴权的目录为准，失联时由页面提供重试。
    if (!await refreshExtensions()) return checkAccess(to)
    if (!findExtensionPage(sessionStore.currentUser, to.params.packId, to.params.pageId)) {
      return { path: '/forbidden', replace: true }
    }
    return checkAccess(to)
  })
  router.afterEach((to, from, failure) => {
    if (!failure && from.meta.requiresAuth !== false && to.meta.requiresAuth !== false) {
      void sessionStore.refreshPermissions({ background: true })
    }
  })

  watch(() => [sessionStore.currentUser, sessionStore.isAuthenticated], () => {
    const route = router.currentRoute.value
    if (!route.matched.length || route.meta.requiresAuth === false) return
    const redirect = checkAccess(route)
    if (redirect !== true) void router.replace(redirect).catch(() => undefined)
  })
}
