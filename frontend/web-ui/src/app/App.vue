<template>
  <component :is="shellComponent">
    <RouterView />
    <PageLoading v-if="pendingPage" />
  </component>
  <ToastHost />
</template>

<script setup lang="ts">
import { computed, onUnmounted, provide, ref, shallowRef } from 'vue'
import { RouterView, useRoute, useRouter, type RouteLocationNormalized } from 'vue-router'

import AuthShell from '@/shells/auth/AuthShell.vue'
import BlankShell from '@/shells/blank/BlankShell.vue'
import WorkbenchShell from '@/shells/workbench/WorkbenchShell.vue'
import PageLoading from '@/shared/ui/feedback/PageLoading.vue'
import { pageSkeletonEnabledKey } from '@/shared/ui/feedback/page-loading-context'
import ToastHost from '@/shared/ui/feedback/ToastHost.vue'

const route = useRoute()
const router = useRouter()
const pendingPage = shallowRef<RouteLocationNormalized | null>(null)
const pageSkeletonEnabled = ref(false)
provide(pageSkeletonEnabledKey, pageSkeletonEnabled)

const removeStart = router.beforeEach((to, from) => {
  if (from.meta.shell !== 'blank' && from.meta.shell !== 'auth') {
    const switchingPage = to.path !== from.path
    if (switchingPage) pageSkeletonEnabled.value = true
    pendingPage.value = switchingPage ? to : null
  }
})

function finishNavigation(to: RouteLocationNormalized): void {
  if (pendingPage.value === to) pendingPage.value = null
}

const removeFinish = router.afterEach(finishNavigation)
const removeError = router.onError((_, to) => finishNavigation(to))
onUnmounted(() => {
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
