<template>
  <aside class="app-sidebar" :class="{ 'is-collapsed': collapsed }">
    <header class="app-sidebar__header">
      <template v-if="collapsed">
        <button
          class="app-sidebar__collapsed-expand"
          type="button"
          :title="t('navigation.expandSidebarTitle')"
          :aria-label="t('navigation.expandSidebarTitle')"
          @click="emit('toggleCollapsed')"
        >
          <img class="brand-mark app-sidebar__collapsed-brand" :src="brandIconUrl" alt="" aria-hidden="true" />
          <PanelLeftOpen class="app-sidebar__collapsed-expand-icon" :size="18" aria-hidden="true" />
        </button>
      </template>
      <template v-else>
        <AppSidebarBrand />
        <button
          class="app-sidebar__header-collapse"
          type="button"
          :title="t('navigation.collapseSidebarTitle')"
          :aria-label="t('navigation.collapseSidebarTitle')"
          @click="emit('toggleCollapsed')"
        >
          <PanelLeftClose :size="18" aria-hidden="true" />
        </button>
      </template>
    </header>
    <nav class="app-sidebar__nav">
      <RouterLink
        v-for="item in visibleItems"
        :key="item.path"
        class="app-sidebar__link"
        :class="{ 'is-active': isActive(item) }"
        :to="item.path"
        :title="collapsed ? t(item.labelKey) : undefined"
        @pointerenter="schedulePreload(item)"
        @pointerleave="cancelPreload"
        @focus="schedulePreload(item)"
        @blur="cancelPreload"
      >
        <component :is="iconMap[item.icon]" :size="18" />
        <span class="app-sidebar__link-label">{{ t(item.labelKey) }}</span>
      </RouterLink>
      <RouterLink
        v-for="page in pages"
        :key="page.path"
        class="app-sidebar__link app-sidebar__extension"
        :class="{ 'is-active': route.path === page.path }"
        :to="page.path"
        :title="page.label"
        :aria-label="page.label"
      >
        <Puzzle :size="18" aria-hidden="true" />
        <span class="app-sidebar__link-label">{{ page.title }}</span>
      </RouterLink>
    </nav>
    <footer class="app-sidebar__footer">
      <slot name="status" />
      <UserMenu :compact="collapsed" />
    </footer>
  </aside>
</template>

<script setup lang="ts">
import { computed, onUnmounted } from 'vue'
import { loadRouteLocation, RouterLink, useRoute, useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import {
  Activity,
  Blocks,
  Cable,
  Cpu,
  Database,
  FolderKanban,
  ListChecks,
  Tags,
  PanelLeftClose,
  PanelLeftOpen,
  Puzzle,
  Rocket,
  Settings,
  Workflow,
} from '@lucide/vue'

import { navigationItems, type NavigationItem } from '@/config/navigation.config'
import { canAccessPath, settingsPath } from '@/platform/auth/page-access'
import { useSessionStore } from '@/app/stores/session.store'
import { visibleExtensionPages } from '@/platform/extensions/page-access'
import UserMenu from './UserMenu.vue'
import AppSidebarBrand from './AppSidebarBrand.vue'

const route = useRoute()
const router = useRouter()
const { t } = useI18n()
const sessionStore = useSessionStore()
const brandIconUrl = '/favicon.svg'
const pages = computed(() => visibleExtensionPages(sessionStore.currentUser).map(page => ({
  title: page.title,
  label: [page.group, page.title, page.packId].filter(Boolean).join(' · '),
  path: `/extensions/${page.packId}/${page.id}`,
})))

defineProps<{
  collapsed: boolean
}>()

const emit = defineEmits<{
  toggleCollapsed: []
}>()

const iconMap = {
  Tags,
  Activity,
  FolderKanban,
  ListChecks,
  Database,
  Cpu,
  Rocket,
  Workflow,
  Cable,
  Blocks,
  Settings,
}

const visibleItems = computed(() =>
  navigationItems.map((item) => item.path === '/settings' ? { ...item, path: settingsPath(sessionStore.currentUser) ?? '/settings' } : item).filter((item) => canAccessPath(sessionStore.currentUser, item.path)),
)

function isActive(item: NavigationItem): boolean {
  const path = item.path.split('?')[0]
  return route.path === path || route.path.startsWith(`${path}/`)
}

let preloadTimer: ReturnType<typeof setTimeout> | undefined
let preloading = false
function cancelPreload(): void {
  clearTimeout(preloadTimer)
}
function schedulePreload(item: NavigationItem): void {
  cancelPreload()
  if (isActive(item)) return
  preloadTimer = setTimeout(async () => {
    if (preloading || !router || !sessionStore.isAuthenticated || !canAccessPath(sessionStore.currentUser, item.path)) return
    const target = router.resolve(item.path)
    if (!target.matched.some(record => typeof record.components?.default === 'function')) return
    preloading = true
    try {
      await loadRouteLocation(target)
    } catch {
      // A later click can retry the route chunk.
    } finally {
      preloading = false
    }
  }, 80)
}
onUnmounted(cancelPreload)
</script>

<style scoped>
.app-sidebar__extension { min-width: 0; }
.app-sidebar__extension .app-sidebar__link-label { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.app-sidebar__extension svg { flex: none; }
</style>
