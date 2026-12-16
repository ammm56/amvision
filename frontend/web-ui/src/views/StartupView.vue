<template>
  <section class="startup-view">
    <img class="brand-mark brand-mark--large" src="/favicon.svg" alt="AM" />
    <h1>{{ t('common.appName') }}</h1>
    <div class="startup-view__status" role="status">
      <Loader2 v-if="!failure" class="spin" :size="20" />
      <span>{{ t(`startup.${phase}`) }}</span>
    </div>
    <template v-if="failure">
      <InlineError :message="failure" />
      <p>{{ t('startup.recovery') }}</p>
      <Button variant="primary" @click="reload">
        <RotateCcw :size="16" />
        {{ t('startup.reload') }}
      </Button>
    </template>
  </section>
</template>

<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { Loader2, RotateCcw } from '@lucide/vue'
import { useI18n } from 'vue-i18n'

import { useProjectStore } from '@/app/stores/project.store'
import { useFeedbackStore } from '@/app/stores/feedback.store'
import { usePreferencesStore } from '@/app/stores/preferences.store'
import { useSessionStore } from '@/app/stores/session.store'
import { resolvePostAuthenticationRoute } from '@/app/startup/startup-route'
import Button from '@/shared/ui/components/Button.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'

const route = useRoute()
const router = useRouter()
const sessionStore = useSessionStore()
const projectStore = useProjectStore()
const preferencesStore = usePreferencesStore()
const feedbackStore = useFeedbackStore()
const { t } = useI18n()
const phase = ref<'checkingSession' | 'loadingProjects' | 'resolvingPage' | 'openingPage'>('checkingSession')
const failure = ref('')
const retryKey = 'amvision.web-ui.startup-asset-retry'
let timer: ReturnType<typeof setTimeout>
let disposed = false

function reload(): void {
  window.location.reload()
}

function enter(next: typeof phase.value): void {
  phase.value = next
  clearTimeout(timer)
  // 只提供恢复入口。慢请求仍可正常完成，不缩短启动器等待服务的时间。
  timer = setTimeout(() => { failure.value = t('startup.timedOut') }, 15_000)
  failure.value = ''
}

function retryAssetOnce(): boolean {
  // 浏览器会缓存失败的模块导入。只允许自动重载一次，防止发行文件缺失时循环刷新。
  try {
    if (sessionStorage.getItem(retryKey)) return false
    sessionStorage.setItem(retryKey, '1')
    reload()
    return true
  } catch {
    return false
  }
}

async function start(): Promise<void> {
  try {
    enter('checkingSession')
    await sessionStore.initializeSession()
    if (disposed) return
    let path = '/login'
    if (sessionStore.isAuthenticated) {
      enter('loadingProjects')
      if (!projectStore.initializeFromBootstrap()) await projectStore.loadProjects({ includeSummary: false })
      if (disposed) return
      enter('resolvingPage')
      const destination = await resolvePostAuthenticationRoute({
        user: sessionStore.currentUser,
        explicitRedirect: route.query.redirect,
        preference: preferencesStore.startupPage,
      })
      if (disposed) return
      if (destination.resetPreference) {
        preferencesStore.resetStartupPage()
        feedbackStore.warning(t('startupPage.targetReset'))
      }
      path = destination.path
    } else if (sessionStore.loginState === 'offline') {
      failure.value = sessionStore.lastAuthError || t('auth.backendConnectionFailed')
      return
    }
    enter('openingPage')
    const blocked = await router.replace(path)
    if (blocked && router.currentRoute.value.path === '/') {
      failure.value = t('startup.failed')
      return
    }
    try { sessionStorage.removeItem(retryKey) } catch { /* 存储不可用时仍可进入工作台。 */ }
  } catch (error) {
    if (disposed) return
    const message = error instanceof Error ? error.message : ''
    const asset = message.match(/(?:^|\/)assets\/([\w.-]+\.(?:m?js|css))\b/i)?.[1]
    if (phase.value === 'openingPage' && asset && retryAssetOnce()) return
    failure.value = [t('startup.failed'), asset].filter(Boolean).join(' · ')
    console.error('Workbench startup failed', phase.value, error)
  } finally {
    clearTimeout(timer)
  }
}

onUnmounted(() => {
  disposed = true
  clearTimeout(timer)
})

onMounted(() => {
  void start()
})
</script>
