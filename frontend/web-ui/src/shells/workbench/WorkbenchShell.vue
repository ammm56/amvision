<template>
  <main v-if="!admitted" class="startup-wait" role="status">
    <section>
      <strong>{{ t('startup.preparing') }}</strong>
      <progress
        v-if="startup?.required?.total"
        :max="startup.required.total"
        :value="startup.required.ready"
        :aria-label="t('startup.preparing')"
      />
      <progress v-else :aria-label="t('startup.connecting')" />
      <p>{{ startup?.required?.total ? t('startup.readyCount', { ...startup.required }) : t('startup.connecting') }}</p>
      <p v-if="startup?.phase === 'failed'">{{ t('startup.recoveryFailed') }}</p>
      <p v-else-if="recoveryFinished">{{ t('startup.blocked') }}</p>
      <RecoveryStatus v-else-if="recoveryRows.length" preparing :rows="recoveryRows" />
    </section>
  </main>
  <main v-else class="workbench-shell" :class="{ 'workbench-shell--sidebar-collapsed': effectiveSidebarCollapsed }">
    <AppSidebar :collapsed="effectiveSidebarCollapsed" @toggle-collapsed="toggleSidebarCollapsed">
      <template #status>
        <RecoveryStatus
          v-if="startup && (!recoveryFinished || recoveryIssue)"
          :compact="effectiveSidebarCollapsed"
          :rows="recoveryRows"
          :issue="recoveryIssue"
        />
      </template>
    </AppSidebar>
    <section
      class="workbench-shell__main"
      :data-amvar-workbench-ready="projectStore.directoryLoaded && !projectStore.loading && !projectStore.error ? 'v1' : undefined"
    >
      <div class="workbench-shell__content" :class="{ 'workbench-shell__content--full-bleed': isFullBleed }">
        <slot />
      </div>
    </section>
  </main>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { apiRequest } from '@/shared/api/http-client'

import AppSidebar from './components/AppSidebar.vue'
import RecoveryStatus from './components/RecoveryStatus.vue'
import { useProjectStore } from '@/app/stores/project.store'
import { useSessionStore } from '@/app/stores/session.store'
import { readStorageValue, writeStorageValue } from '@/platform/storage/browser-storage'

const SIDEBAR_COLLAPSED_STORAGE_KEY = 'amvision.web-ui.sidebarCollapsed'
const SIDEBAR_AUTO_COLLAPSE_MEDIA = '(max-width: 899px)'

type StartupProgress = {
  phase: string
  workspace_ready: boolean
  required: { ready: number; total: number }
  daemon_ready: boolean
  triggers_checked: boolean
  workflows: { completed: number; total: number }
  triggers: { ready: number; total: number; failed: number }
  deployments: { ready: number; total: number }
}
const { t } = useI18n()
const startup = ref<StartupProgress>()
const admitted = ref(false)
const controller = new AbortController()
let refreshTimer: number | undefined
const recoveryFinished = computed(() => {
  const value = startup.value
  return value?.phase === 'ready' && value.daemon_ready && value.triggers_checked
})
const recoveryIssue = computed(() => {
  const value = startup.value
  if (value?.phase === 'failed') return t('startup.recoveryFailed')
  if (recoveryFinished.value && value?.triggers.failed) {
    return t('startup.triggerBlocked', { count: value.triggers.failed })
  }
  return ''
})
const recoveryRows = computed(() => {
  const value = startup.value
  if (!value) return []
  return [
    { label: t('startup.workflows'), count: value.workflows.completed, total: value.workflows.total },
    { label: t('startup.deployments'), count: value.deployments.ready, total: value.deployments.total },
    { label: t('startup.triggers'), count: value.triggers.ready, total: value.triggers.total },
  ].filter(row => row.total > 0)
})

async function checkStartup() {
  try {
    const result = await apiRequest<StartupProgress>('/system/startup', {
      signal: controller.signal, retryTransientRead: false,
    })
    startup.value = result
    if (result.workspace_ready) admitted.value = true
    if (admitted.value && recoveryFinished.value) return
  } catch {
    // 服务重启或暂时无法连接时保留等待页，继续核对本次启动状态。
  }
  if (!controller.signal.aborted) refreshTimer = window.setTimeout(checkStartup, admitted.value ? 1500 : 500)
}

const projectStore = useProjectStore()
const sessionStore = useSessionStore()
const route = useRoute()
function refreshPermissionsOnFocus(): void {
  void sessionStore.refreshPermissions()
}
const sidebarCollapsed = ref(readStorageValue(SIDEBAR_COLLAPSED_STORAGE_KEY, 'localStorage') === 'true')
const compactSidebar = computed(() => route.meta.compactSidebar === true)
const editorCollapsed = ref(true)
const effectiveSidebarCollapsed = computed(() => compactSidebar.value ? editorCollapsed.value : sidebarCollapsed.value)
watch(compactSidebar, () => { editorCollapsed.value = true })
let sidebarAutoCollapseMedia: MediaQueryList | null = null
let removeSidebarAutoCollapseListener: (() => void) | null = null

const isFullBleed = computed(() => route.meta.graphWorkbench === true || route.meta.fullBleed === true)

function setSidebarCollapsed(collapsed: boolean): void {
  sidebarCollapsed.value = collapsed
  writeStorageValue(SIDEBAR_COLLAPSED_STORAGE_KEY, String(sidebarCollapsed.value), 'localStorage')
}

function toggleSidebarCollapsed(): void {
  if (compactSidebar.value) editorCollapsed.value = !editorCollapsed.value
  else setSidebarCollapsed(!sidebarCollapsed.value)
}

function collapseSidebarWhenViewportIsNarrow(mediaQuery: MediaQueryList): void {
  if (mediaQuery.matches) {
    setSidebarCollapsed(true)
  }
}

onMounted(() => {
  void checkStartup()
  window.addEventListener('focus', refreshPermissionsOnFocus)
  if (sessionStore.isAuthenticated && !projectStore.directoryLoaded && projectStore.projects.length === 0) {
    void projectStore.loadProjects()
  }

  sidebarAutoCollapseMedia = window.matchMedia(SIDEBAR_AUTO_COLLAPSE_MEDIA)
  collapseSidebarWhenViewportIsNarrow(sidebarAutoCollapseMedia)

  const handleSidebarAutoCollapseChange = (event: MediaQueryListEvent): void => {
    if (event.matches) {
      setSidebarCollapsed(true)
    }
  }

  sidebarAutoCollapseMedia.addEventListener('change', handleSidebarAutoCollapseChange)
  removeSidebarAutoCollapseListener = () => {
    sidebarAutoCollapseMedia?.removeEventListener('change', handleSidebarAutoCollapseChange)
  }
})

onUnmounted(() => {
  controller.abort()
  window.clearTimeout(refreshTimer)
  window.removeEventListener('focus', refreshPermissionsOnFocus)
  removeSidebarAutoCollapseListener?.()
})
</script>

<style scoped>
.startup-wait { display: grid; min-height: 100dvh; place-items: center; text-align: center; }
.startup-wait section { width: min(460px, 90vw); }
.startup-wait strong { font-size: 19px; }
.startup-wait progress { display: block; width: 100%; height: 6px; margin-block: 20px 12px; accent-color: var(--am-progress-fill); }
.startup-wait progress[value] {
  appearance: none;
  border: 0;
  border-radius: 3px;
  overflow: hidden;
  background: var(--am-progress-track);
}
.startup-wait progress[value]::-webkit-progress-bar { background: var(--am-progress-track); }
.startup-wait progress[value]::-webkit-progress-value { background: var(--am-progress-fill); }
.startup-wait progress[value]::-moz-progress-bar { background: var(--am-progress-fill); }
.startup-wait p { margin: 6px 0; color: var(--am-text-muted); font-size: 13px; font-variant-numeric: tabular-nums; }
</style>
