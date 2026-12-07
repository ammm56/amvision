<template>
  <section class="settings-panel settings-startup-page-panel">
    <header class="settings-panel__heading">
      <h2>{{ t('startupPage.title') }}</h2>
    </header>

    <div class="settings-preference-list settings-startup-page-form">
      <div class="settings-preference-row">
        <strong>{{ t('startupPage.openMode') }}</strong>
        <div class="settings-segmented-control" role="group" :aria-label="t('startupPage.openMode')">
          <button v-if="canOpenProjects" type="button" :aria-pressed="projectsSelected" :class="{ 'is-active': projectsSelected }" :disabled="saving" @click="setMode('projects')">
            {{ t('startupPage.projects') }}
          </button>
          <button
            v-if="canOpenApp"
            type="button"
            :aria-pressed="draftMode === 'workflow-runtime-app-mode'"
            :disabled="saving"
            :class="{ 'is-active': draftMode === 'workflow-runtime-app-mode' }"
            @click="setMode('workflow-runtime-app-mode')"
          >
            {{ t('startupPage.appMode') }}
          </button>
        </div>
      </div>

      <template v-if="draftMode === 'workflow-runtime-app-mode' && canOpenApp">
        <div class="settings-preference-row">
          <strong>{{ t('startupPage.project') }}</strong>
          <SelectField
            :aria-label="t('startupPage.project')"
            :model-value="selectedProjectId"
            :options="projectOptions"
            :disabled="loadingProjects || saving"
            @update:model-value="selectProject"
          />
        </div>
        <div class="settings-preference-row settings-startup-page-runtime-row">
          <strong>{{ t('settingsDiagnostics.plan.runtime') }}</strong>
          <div class="settings-startup-page-runtime-field">
            <SelectField
              :aria-label="t('settingsDiagnostics.plan.runtime')"
              :model-value="selectedRuntimeId"
              :options="runtimeOptions"
              :placeholder="runtimePlaceholder"
              :disabled="!selectedProjectId || loadingRuntimes || saving"
              @update:model-value="selectRuntime"
            />
            <StatusBadge
              v-if="validatedRuntime"
              :status="validatedRuntime.observed_state"
              :label="runtimeStateLabel(validatedRuntime.observed_state)"
              with-dot
            />
            <small v-if="validatedRuntime?.observed_state === 'stopped'" class="settings-startup-page-empty">{{ t('settingsDiagnostics.plan.stoppedTarget') }}</small>
            <span v-else-if="showEmptyRuntimes" class="settings-startup-page-empty">
              {{ t('startupPage.noRuntimes') }}
            </span>
          </div>
        </div>
      </template>
      <small v-if="!canOpenProjects && !canOpenApp" class="settings-panel__meta">{{ t('settingsDiagnostics.plan.noStartupAccess') }}</small>
    </div>

    <InlineError :message="errorMessage" />

    <footer class="settings-panel__actions settings-startup-page-actions">
      <Button variant="secondary" :disabled="saving || !canRestoreDefault" @click="restoreDefault">
        {{ t('startupPage.restoreDefault') }}
      </Button>
      <Button variant="primary" :loading="saving" :disabled="!canSave" @click="save">
        {{ t('startupPage.save') }}
      </Button>
    </footer>
  </section>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import { useFeedbackStore } from '@/app/stores/feedback.store'
import { usePreferencesStore } from '@/app/stores/preferences.store'
import { useSessionStore } from '@/app/stores/session.store'
import { canAccessPage, firstAccessiblePath } from '@/platform/auth/page-access'
import { useProjectStore } from '@/app/stores/project.store'
import type { StartupPagePreference } from '@/app/startup/startup-page-preference'
import { ApiError, getErrorMessage } from '@/shared/api/error'
import Button from '@/shared/ui/components/Button.vue'
import SelectField from '@/shared/ui/components/Select.vue'
import StatusBadge from '@/shared/ui/data-display/StatusBadge.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import { getWorkflowRuntimePreviewSnapshot, type RuntimePreviewSnapshot } from '@/workflows/workflow-editor/services/workflow-runtime-preview.service'
import { listWorkflowAppRuntimes } from '@/workflows/workflow-editor/services/workflow-runtime.service'
import type { WorkflowAppRuntime } from '@/workflows/workflow-editor/types'

type StartupPageMode = StartupPagePreference['mode']
type SelectValue = string | number | boolean | null

const RUNTIME_STATES = new Set(['created', 'starting', 'running', 'stopping', 'stopped', 'failed', 'unknown'])

const { t } = useI18n()
const feedbackStore = useFeedbackStore()
const preferencesStore = usePreferencesStore()
const projectStore = useProjectStore()
const sessionStore = useSessionStore()

const draftMode = ref<StartupPageMode>(preferencesStore.startupPage.mode)
const selectedProjectId = ref(preferencesStore.startupPage.mode === 'workflow-runtime-app-mode'
  ? preferencesStore.startupPage.projectId
  : projectStore.selectedProjectId)
const selectedRuntimeId = ref(preferencesStore.startupPage.mode === 'workflow-runtime-app-mode'
  ? preferencesStore.startupPage.workflowRuntimeId
  : '')
const runtimes = ref<WorkflowAppRuntime[]>([])
const loadedRuntimeProjectId = ref('')
const validatedRuntime = ref<WorkflowAppRuntime | null>(null)
const canOpenProjects = computed(() => canAccessPage(sessionStore.currentUser, 'projects'))
const canOpenApp = computed(() => canAccessPage(sessionStore.currentUser, 'workflow-app-mode'))
const projectsSelected = computed(() => draftMode.value === 'projects'
  || draftMode.value === 'default' && firstAccessiblePath(sessionStore.currentUser) === '/projects')
const loadingProjects = ref(false)
const loadingRuntimes = ref(false)
const validatingRuntime = ref(false)
const saving = ref(false)
const errorMessage = ref('')
let runtimeRequestGeneration = 0
let validationGeneration = 0
let runtimeController: AbortController | null = null
let validationController: AbortController | null = null
let disposed = false

const projectOptions = computed(() => (sessionStore.bootstrap?.visible_projects ?? []).map((project) => ({
  label: project.display_name || project.project_id,
  value: project.project_id,
  description: project.project_id,
})))
const runtimeOptions = computed(() => [...runtimes.value]
  .sort((left, right) => runtimeOptionLabel(left).localeCompare(runtimeOptionLabel(right)))
  .map((runtime) => ({
    label: runtimeOptionLabel(runtime),
    value: runtime.workflow_runtime_id,
    description: `${runtimeStateLabel(runtime.observed_state)} · ${runtime.workflow_runtime_id}`,
  })))
const runtimePlaceholder = computed(() => loadingRuntimes.value
  ? t('startupPage.loadingRuntimes')
  : t('startupPage.selectRuntime'))
const showEmptyRuntimes = computed(() => Boolean(
  selectedProjectId.value
  && loadedRuntimeProjectId.value === selectedProjectId.value
  && runtimes.value.length === 0,
))
const canRestoreDefault = computed(() => (
  draftMode.value !== 'default' || preferencesStore.startupPage.mode !== 'default'
))
const isDirty = computed(() => {
  const current = preferencesStore.startupPage
  if (draftMode.value !== 'workflow-runtime-app-mode') return current.mode !== draftMode.value
  return current.mode !== 'workflow-runtime-app-mode'
    || current.projectId !== selectedProjectId.value
    || current.workflowRuntimeId !== selectedRuntimeId.value
})
const canSave = computed(() => !saving.value
  && !loadingProjects.value
  && !loadingRuntimes.value
  && !validatingRuntime.value
  && isDirty.value
  && (draftMode.value === 'projects' && canOpenProjects.value
    || draftMode.value === 'workflow-runtime-app-mode' && canOpenApp.value
      && Boolean(selectedProjectId.value && selectedRuntimeId.value && validatedRuntime.value)))

defineExpose({ isDirty, saving })

onMounted(() => {
  void initialize()
})

function cancelValidation(): void {
  validationGeneration++
  validationController?.abort()
  validationController = null
  validatingRuntime.value = false
  validatedRuntime.value = null
}

function cancelPendingReads(): void {
  runtimeRequestGeneration++
  runtimeController?.abort()
  runtimeController = null
  loadingRuntimes.value = false
  cancelValidation()
}

onBeforeUnmount(() => {
  disposed = true
  cancelPendingReads()
})

watch(() => sessionStore.accessRevision, () => {
  cancelPendingReads()
  runtimes.value = []
  loadedRuntimeProjectId.value = ''
  errorMessage.value = ''
}, { flush: 'sync' })

async function initialize(): Promise<void> {
  const revision = sessionStore.accessRevision
  let projectsReady = true
  loadingProjects.value = true
  try {
    if (!sessionStore.bootstrap) await sessionStore.loadBootstrap({ includeDevices: false })
    if (disposed || sessionStore.accessRevision !== revision) return
    const projects = sessionStore.bootstrap?.visible_projects ?? []
    if (draftMode.value === 'workflow-runtime-app-mode' && selectedProjectId.value && !projects.some((project) => project.project_id === selectedProjectId.value)) {
      errorMessage.value = t('startupPage.targetUnavailable')
      return
    }
    if (!projects.some((project) => project.project_id === selectedProjectId.value)) {
      selectedProjectId.value = projects[0]?.project_id || ''
    }
  } catch (error) {
    projectsReady = false
    if (!disposed && sessionStore.accessRevision === revision) errorMessage.value = getErrorMessage(error)
  } finally {
    loadingProjects.value = false
  }
  if (!projectsReady || disposed || sessionStore.accessRevision !== revision) return
  if (!canOpenApp.value && draftMode.value === 'workflow-runtime-app-mode') {
    errorMessage.value = t('startupPage.targetUnavailable')
    return
  }
  if (draftMode.value === 'workflow-runtime-app-mode' && canOpenApp.value) {
    if (await loadRuntimes(selectedProjectId.value) && selectedRuntimeId.value) await validateRuntime(selectedRuntimeId.value)
  }
}

async function setMode(mode: StartupPageMode): Promise<void> {
  if (disposed || saving.value || mode === 'projects' && !canOpenProjects.value || mode === 'workflow-runtime-app-mode' && !canOpenApp.value) return
  if (mode === draftMode.value && (loadingRuntimes.value || validatingRuntime.value || !errorMessage.value)) return
  cancelPendingReads()
  draftMode.value = mode
  errorMessage.value = ''
  if (mode === 'workflow-runtime-app-mode' && selectedProjectId.value && loadedRuntimeProjectId.value !== selectedProjectId.value) {
    if (!await loadRuntimes(selectedProjectId.value)) return
  }
  if (mode === 'workflow-runtime-app-mode' && selectedRuntimeId.value) await validateRuntime(selectedRuntimeId.value)
}

async function selectProject(value: SelectValue): Promise<void> {
  if (typeof value !== 'string' || value === selectedProjectId.value) return
  selectedProjectId.value = value
  cancelValidation()
  selectedRuntimeId.value = ''
  validatedRuntime.value = null
  errorMessage.value = ''
  await loadRuntimes(value)
}

async function selectRuntime(value: SelectValue): Promise<void> {
  if (typeof value !== 'string') return
  selectedRuntimeId.value = value
  validatedRuntime.value = null
  errorMessage.value = ''
  await validateRuntime(value)
}

async function loadRuntimes(projectId: string): Promise<boolean> {
  runtimeController?.abort()
  cancelValidation()
  const requestGeneration = ++runtimeRequestGeneration
  const controller = new AbortController()
  runtimeController = controller
  const revision = sessionStore.accessRevision
  const current = () => !disposed && runtimeController === controller && !controller.signal.aborted
    && requestGeneration === runtimeRequestGeneration && selectedProjectId.value === projectId
    && sessionStore.accessRevision === revision && draftMode.value === 'workflow-runtime-app-mode' && canOpenApp.value
  runtimes.value = []
  loadedRuntimeProjectId.value = ''
  validatedRuntime.value = null
  if (!projectId || !current()) {
    loadingRuntimes.value = false
    runtimeController = null
    return false
  }
  loadingRuntimes.value = true
  errorMessage.value = ''
  try {
    const items: WorkflowAppRuntime[] = []
    const visitedOffsets = new Set<number>()
    let offset = 0
    const limit = 100
    while (current() && !visitedOffsets.has(offset)) {
      visitedOffsets.add(offset)
      const page = await listWorkflowAppRuntimes({ projectId, offset, limit }, controller.signal)
      if (!current()) return false
      items.push(...page.items)
      const nextOffset = page.pagination.nextOffset
      if (!page.pagination.hasMore || nextOffset === null || visitedOffsets.has(nextOffset)) break
      offset = nextOffset
    }
    if (current()) {
      runtimes.value = items
      loadedRuntimeProjectId.value = projectId
      return true
    }
  } catch (error) {
    if (current()) {
      errorMessage.value = getErrorMessage(error)
    }
  } finally {
    if (runtimeController === controller) {
      runtimeController = null
      loadingRuntimes.value = false
    }
  }
  return false
}

async function validateRuntime(runtimeId: string): Promise<RuntimePreviewSnapshot | null> {
  cancelValidation()
  const requestGeneration = validationGeneration
  if (!runtimeId || disposed || draftMode.value !== 'workflow-runtime-app-mode' || !canOpenApp.value) return null
  const controller = new AbortController()
  validationController = controller
  const projectId = selectedProjectId.value
  const revision = sessionStore.accessRevision
  const current = () => !disposed && validationController === controller && !controller.signal.aborted
    && requestGeneration === validationGeneration && selectedRuntimeId.value === runtimeId
    && selectedProjectId.value === projectId && sessionStore.accessRevision === revision
    && draftMode.value === 'workflow-runtime-app-mode' && canOpenApp.value
  validatingRuntime.value = true
  try {
    const snapshot = await getWorkflowRuntimePreviewSnapshot(runtimeId, controller.signal)
    if (!current()) return null
    const runtime = runtimes.value.find((item) => item.workflow_runtime_id === runtimeId) ?? null
    if (
      !runtime
      || snapshot.project_id !== selectedProjectId.value
      || snapshot.workflow_runtime_id !== runtimeId
      || snapshot.application_id !== runtime.application_id
    ) {
      errorMessage.value = t('startupPage.targetUnavailable')
      validatedRuntime.value = null
      return null
    }
    if (!snapshot.app_mode) {
      errorMessage.value = t('startupPage.appModeRequired')
      validatedRuntime.value = null
      return null
    }
    validatedRuntime.value = runtime
    errorMessage.value = ''
    return snapshot
  } catch (error) {
    if (current()) {
      validatedRuntime.value = null
      errorMessage.value = error instanceof ApiError && [403, 404].includes(error.status)
        ? t('startupPage.targetUnavailable') : getErrorMessage(error)
    }
    return null
  } finally {
    if (validationController === controller) {
      validationController = null
      validatingRuntime.value = false
    }
  }
}

async function save(): Promise<void> {
  if (!canSave.value) return
  saving.value = true
  try {
    if (draftMode.value === 'projects') {
      preferencesStore.setStartupPage({ mode: 'projects' })
      feedbackStore.success(t('startupPage.saved'))
      return
    }
    const snapshot = await validateRuntime(selectedRuntimeId.value)
    if (!snapshot || !canOpenApp.value) return
    preferencesStore.setStartupPage({
      mode: 'workflow-runtime-app-mode',
      projectId: snapshot.project_id,
      applicationId: snapshot.application_id,
      workflowRuntimeId: snapshot.workflow_runtime_id,
    })
    feedbackStore.success(t('startupPage.saved'))
  } catch {
    errorMessage.value = t('settingsDiagnostics.plan.storageFailed')
  } finally {
    saving.value = false
  }
}

function restoreDefault(): void {
  try { preferencesStore.resetStartupPage() }
  catch { errorMessage.value = t('settingsDiagnostics.plan.storageFailed'); return }
  cancelPendingReads()
  draftMode.value = 'default'
  errorMessage.value = ''
  feedbackStore.success(t('startupPage.restored'))
}

function runtimeOptionLabel(runtime: WorkflowAppRuntime): string {
  const applicationName = runtime.application_summary?.display_name || runtime.application_id
  const runtimeName = runtime.display_name || t('startupPage.unnamedRuntime')
  return `${applicationName} · ${runtimeName}`
}

function runtimeStateLabel(state: string): string {
  const normalized = state.trim().toLowerCase()
  return RUNTIME_STATES.has(normalized) ? t(`startupPage.states.${normalized}`) : state || t('startupPage.states.unknown')
}
</script>
