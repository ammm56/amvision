<template>
  <component :is="shellComponent">
    <RouterView
      v-if="route.meta.requiresAuth === false || sessionStore.isAuthenticated || !sessionStore.isInitialized"
      :key="route.meta.requiresAuth === false ? 0 : sessionStore.accessRevision"
    />
    <div v-if="showRouteProgress" class="route-progress" role="status">
      <span class="visually-hidden">{{ t('common.loadingPage') }}</span>
    </div>
  </component>
  <ToastHost />
</template>

<script setup lang="ts">
import { computed, onUnmounted, provide, ref, shallowRef } from 'vue'
import { isNavigationFailure, NavigationFailureType, RouterView, useRoute, useRouter, type RouteLocationNormalized } from 'vue-router'

import AuthShell from '@/shells/auth/AuthShell.vue'
import BlankShell from '@/shells/blank/BlankShell.vue'
import WorkbenchShell from '@/shells/workbench/WorkbenchShell.vue'
import { useTranslation } from '@/platform/i18n'
import { pageSkeletonEnabledKey } from '@/shared/ui/feedback/page-loading-context'
import ToastHost from '@/shared/ui/feedback/ToastHost.vue'
import { useSessionStore } from './stores/session.store'

const route = useRoute()
const router = useRouter()
const sessionStore = useSessionStore()
const { t } = useTranslation()
const pendingPage = shallowRef<RouteLocationNormalized | null>(null)
const showRouteProgress = ref(false)
const pageSkeletonEnabled = ref(false)
let progressTimer: ReturnType<typeof setTimeout> | undefined
provide(pageSkeletonEnabledKey, pageSkeletonEnabled)

const removeStart = router.beforeEach((to, from) => {
  resetProgress()
  if (from.matched.length && from.meta.shell !== 'blank' && from.meta.shell !== 'auth') {
    pageSkeletonEnabled.value = true
    if (to.path === from.path || to.meta.skipRouteProgress === true) return
    pendingPage.value = to
    progressTimer = setTimeout(() => { showRouteProgress.value = true }, 150)
  }
})

function resetProgress(): void {
  clearTimeout(progressTimer)
  showRouteProgress.value = false
  pendingPage.value = null
}

function finishNavigation(to: RouteLocationNormalized): void {
  if (pendingPage.value === to) resetProgress()
}

const removeFinish = router.afterEach((to, _from, failure) => {
  // 重新定位到当前地址会撤销未完成的异步导航，不会再次进入 beforeEach。
  if (isNavigationFailure(failure, NavigationFailureType.duplicated)) resetProgress()
  else finishNavigation(to)
})
const removeError = router.onError((_, to) => finishNavigation(to))
onUnmounted(() => {
  resetProgress()
  removeStart()
  removeFinish()
  removeError()
})

const shellComponent = computed(() => {
  if (route.meta.shell === 'auth') {
    return AuthShell
  }
  if (route.meta.shell === 'blank') {
    return BlankShell
  }
  return WorkbenchShell
})
</script>

<style scoped>
.route-progress {
  position: absolute;
  z-index: 2;
  inset: 0 0 auto;
  block-size: 2px;
  overflow: hidden;
  pointer-events: none;
}

.route-progress::before {
  content: '';
  display: block;
  inline-size: 28%;
  block-size: 100%;
  background: var(--am-brand-primary);
  animation: route-progress 1.2s ease-in-out infinite;
}

@keyframes route-progress {
  from { transform: translateX(-100%); }
  to { transform: translateX(360%); }
}

@media (prefers-reduced-motion: reduce) {
  .route-progress::before { animation: none; }
}
</style>
