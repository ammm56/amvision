<template>
  <section class="page-stack extension-page">
    <PageHeader :title="page?.title ?? (zh ? '扩展页面' : 'Extension')" :description="page?.packId">
      <template #actions>
        <ProjectSwitcher :aria-label="t('common.project')" :before-change="allowLeave" />
        <Button v-if="!binding" variant="secondary" @click="refreshExtensions()">{{ t('common.refresh') }}</Button>
        <Button variant="secondary" @click="router.push(firstAccessiblePath(session.currentUser))">{{ t('common.close') }}</Button>
      </template>
    </PageHeader>
    <ExtensionOutlet
      v-if="binding"
      :key="viewKey"
      :binding="binding"
      :snapshot="snapshot"
      @dirty="dirty = $event"
    />
    <InlineError v-else :message="unavailable" />
  </section>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { onBeforeRouteLeave, onBeforeRouteUpdate, useRoute, useRouter } from 'vue-router'
import { useProjectStore } from '@/app/stores/project.store'
import { useSessionStore } from '@/app/stores/session.store'
import ProjectSwitcher from '@/modules/projects/components/ProjectSwitcher.vue'
import { firstAccessiblePath, hasProjectAccess } from '@/platform/auth/page-access'
import Button from '@/shared/ui/components/Button.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import PageHeader from '@/shared/ui/layout/PageHeader.vue'
import ExtensionOutlet from './ExtensionOutlet.vue'
import { findExtensionPage } from './page-access'
import { extensionError, refreshExtensions, resolvePage } from './runtime'

const { t, locale } = useI18n()
const zh = computed(() => locale.value.startsWith('zh'))
const session = useSessionStore()
const projects = useProjectStore()
const route = useRoute()
const router = useRouter()
const dirty = ref(false)
const page = computed(() => findExtensionPage(session.currentUser, route.params.packId, route.params.pageId))
const authorized = computed(() => session.isAuthenticated && projects.selectedProject &&
  hasProjectAccess(session.currentUser, projects.selectedProjectId))
const binding = computed(() => page.value && authorized.value && !extensionError.value
  ? resolvePage(page.value.packId, page.value.id) : null)
const snapshot = computed(() => ({
  projectId: projects.selectedProjectId, packId: page.value?.packId, pageId: page.value?.id,
}))
const viewKey = computed(() => JSON.stringify([binding.value?.key, projects.selectedProjectId, session.currentUser?.principal_id]))
const unavailable = computed(() => extensionError.value || (!authorized.value
  ? (zh.value ? '请选择可访问的项目。' : 'Select an accessible project.')
  : (zh.value ? '扩展页面已停用或访问权限已变更。' : 'This extension is disabled or access has changed.')))

function allowLeave() {
  return !binding.value || !dirty.value || window.confirm(zh.value ? '当前页面有未保存的修改，确定放弃？' : 'Discard unsaved changes on this page?')
}
function protect(event: BeforeUnloadEvent) {
  if (!dirty.value || !binding.value) return
  event.preventDefault()
  event.returnValue = true
}
onBeforeRouteLeave(allowLeave)
onBeforeRouteUpdate(allowLeave)
watch([viewKey, () => Boolean(binding.value)], () => { dirty.value = false }, { flush: 'sync' })
window.addEventListener('beforeunload', protect)
onBeforeUnmount(() => window.removeEventListener('beforeunload', protect))
</script>

<style scoped>
.extension-page :deep(.page-header__heading) { display: flex; flex-wrap: wrap; align-items: baseline; gap: 4px 12px; }
.extension-page :deep(.page-header h1) { display: block; font-size: 20px; }
.extension-page :deep(.page-description) { overflow-wrap: anywhere; }
</style>
