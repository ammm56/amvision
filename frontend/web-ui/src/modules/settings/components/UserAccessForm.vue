<template>
  <div class="user-access-form">
    <fieldset class="access-projects">
      <legend>{{ t('userAccess.projects') }}</legend>
      <div class="access-projects__modes">
        <label class="checkbox-field"><input v-model="model.allProjects" type="radio" :value="false" :name="projectModeId" /><span>{{ t('userAccess.specifiedProjects') }}</span></label>
        <label class="checkbox-field"><input v-model="model.allProjects" type="radio" :value="true" :name="projectModeId" /><span>{{ t('userAccess.allProjects') }}</span></label>
      </div>
      <div v-if="!model.allProjects" class="access-projects__picker">
        <div v-if="projectOptions.length" class="access-projects__toolbar">
          <SearchField v-model="projectSearch" :aria-label="t('userAccess.searchProjects')" :placeholder="t('userAccess.searchProjects')" :clear-label="t('userAccess.clearProjectSearch')" />
          <span v-if="model.projectIds.length" class="access-projects__count" role="status">{{ t('userAccess.selectedProjects', { count: model.projectIds.length }) }}</span>
          <span v-else class="access-projects__count" role="status">{{ t('userAccess.selectProjectHint') }}</span>
        </div>
        <div v-if="filteredProjects.length" class="access-projects__list" role="group" :aria-label="t('userAccess.specifiedProjects')">
          <label v-for="project in filteredProjects" :key="project.id" class="checkbox-field access-projects__option" :class="{ 'is-selected': model.projectIds.includes(project.id) }">
            <input v-model="model.projectIds" type="checkbox" :value="project.id" />
            <span>{{ project.label }}<small v-if="project.showId">{{ project.id }}</small></span>
          </label>
        </div>
        <p v-else class="access-projects__empty" role="status">{{ t(projectOptions.length ? 'userAccess.noMatchingProjects' : 'userAccess.noProjects') }}</p>
      </div>
    </fieldset>
    <details open>
      <summary>{{ t('userAccess.pagesTitle') }} <small v-if="model.pages">{{ selectedPageCount }} / {{ pageDefinitions.length }}</small></summary>
      <div v-if="model.pages === null" class="access-compatibility">
        <span>{{ t('userAccess.compatible') }}</span>
        <Button size="sm" variant="secondary" @click="customizePages">{{ t('userAccess.customize') }}</Button>
      </div>
      <template v-else>
        <div class="access-group-actions">
          <Button size="sm" variant="secondary" @click="model.pages = pageDefinitions.map(p => p.id)">{{ t('userAccess.selectAll') }}</Button>
          <Button size="sm" variant="secondary" @click="model.pages = []">{{ t('userAccess.clear') }}</Button>
        </div>
        <div class="access-checks">
          <label v-for="page in pageDefinitions" :key="page.id" class="checkbox-field">
            <input v-model="model.pages" type="checkbox" :value="page.id" />
            <span>{{ t(`userAccess.pages.${page.id}`) }}</span>
          </label>
        </div>
      </template>
    </details>
    <details open>
      <summary>{{ t('userAccess.operationsTitle') }} <small>{{ selectedOperationCount }} / {{ operationDefinitions.length }}</small></summary>
      <label class="checkbox-field"><input type="checkbox" :checked="model.scopes.includes('*')" @change="toggleAll" /><span>{{ t('userAccess.allOperations') }}</span></label>
      <div class="access-group-actions">
        <Button size="sm" variant="secondary" :disabled="model.scopes.includes('*')" @click="model.scopes = [...new Set([...model.scopes, ...operationDefinitions.map(o => o.id)])]">{{ t('userAccess.selectAll') }}</Button>
        <Button size="sm" variant="secondary" :disabled="model.scopes.includes('*')" @click="model.scopes = unknownScopes">{{ t('userAccess.clear') }}</Button>
      </div>
      <div class="access-checks">
        <label v-for="operation in operationDefinitions" :key="operation.id" class="checkbox-field">
          <input type="checkbox" :checked="allOperations || model.scopes.includes(operation.id)" :disabled="allOperations" @change="toggleOperation(operation.id, $event)" />
          <span>{{ t(`userAccess.operations.${operation.id}`) }}</span>
        </label>
      </div>
      <p class="access-hint">{{ t('userAccess.filesHint') }}</p>
      <p v-if="unknownScopes.length" class="access-hint">{{ t('userAccess.unknown') }}: {{ unknownScopes.join(', ') }}</p>
    </details>
    <InlineError :message="issue && issue !== 'selectProject' ? t(`userAccess.${issue}`) : null" />
  </div>
</template>

<script setup lang="ts">
import { computed, ref, useId } from 'vue'
import { useI18n } from 'vue-i18n'
import { useSessionStore } from '@/app/stores/session.store'
import { pageDefinitions } from '@/platform/auth/page-access'
import { hasScope } from '@/platform/auth/permissions'
import type { CurrentUser } from '@/shared/contracts'
import Button from '@/shared/ui/components/Button.vue'
import SearchField from '@/shared/ui/components/SearchField.vue'
import InlineError from '@/shared/ui/feedback/InlineError.vue'
import { operationDefinitions, userAccessIssue, type UserAccessDraft } from '../user-access-form'

const model = defineModel<UserAccessDraft>({ required: true })
const { t } = useI18n()
const session = useSessionStore()
const projectModeId = useId()
const projectSearch = ref('')
const issue = computed(() => userAccessIssue(model.value))
const unknownScopes = computed(() => model.value.scopes.filter(scope => scope !== '*' && !operationDefinitions.some(o => o.id === scope)))
const allOperations = computed(() => model.value.scopes.includes('*'))
const selectedPageCount = computed(() => pageDefinitions.filter(page => model.value.pages?.includes(page.id)).length)
const selectedOperationCount = computed(() => operationDefinitions.filter(operation => allOperations.value || model.value.scopes.includes(operation.id)).length)
const projectOptions = computed(() => {
  const projects = session.bootstrap?.visible_projects ?? []
  const labelCounts = new Map<string, number>()
  for (const project of projects) {
    const label = project.display_name || project.project_id
    labelCounts.set(label, (labelCounts.get(label) ?? 0) + 1)
  }
  const result = new Map(projects.map(project => [project.project_id, {
    id: project.project_id,
    label: project.display_name || project.project_id,
    showId: (labelCounts.get(project.display_name || project.project_id) ?? 0) > 1,
  }]))
  for (const id of model.value.projectIds) if (!result.has(id)) result.set(id, { id, label: id, showId: false })
  return [...result.values()]
})
const filteredProjects = computed(() => {
  const query = projectSearch.value.trim().toLocaleLowerCase()
  return projectOptions.value.filter(project => `${project.label} ${project.id}`.toLocaleLowerCase().includes(query))
})
function customizePages(): void {
  const user = { scopes: model.value.scopes } as CurrentUser
  model.value.pages = pageDefinitions.filter(page => page.scopes.every(scope => hasScope(user, scope))).map(page => page.id)
}
function toggleAll(event: Event): void {
  model.value.scopes = (event.target as HTMLInputElement).checked ? ['*', ...unknownScopes.value] : unknownScopes.value
}
function toggleOperation(id: string, event: Event): void {
  if (allOperations.value) return
  model.value.scopes = (event.target as HTMLInputElement).checked
    ? [...new Set([...model.value.scopes, id])]
    : model.value.scopes.filter(scope => scope !== id)
}
</script>

<style scoped>
.user-access-form { display: grid; gap: var(--am-space-lg); }
details, fieldset { border: 1px solid var(--am-border); border-radius: var(--am-radius-sm); padding: var(--am-space-md); min-width: 0; margin: 0; }
summary, legend { font-weight: 600; color: var(--am-text); }
summary { cursor: pointer; margin-bottom: var(--am-space-sm); }
summary small { margin-inline-start: 8px; color: var(--am-text-muted); font-weight: 400; }
.access-checks { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: var(--am-space-sm); margin-block: var(--am-space-sm); }
.access-projects__modes { display: flex; flex-wrap: wrap; gap: var(--am-space-sm) var(--am-space-lg); }
.access-projects__modes .checkbox-field { min-height: 36px; }
.access-projects__picker { display: grid; gap: var(--am-space-sm); margin-top: var(--am-space-sm); }
.access-projects__toolbar { display: flex; align-items: center; flex-wrap: wrap; gap: var(--am-space-sm) var(--am-space-lg); }
.access-projects__toolbar > .ui-search-field { flex: 1 1 230px; min-width: 0; }
.access-projects__count, .access-projects__empty { color: var(--am-text-muted); font-size: 13px; }
.access-projects__list { display: grid; max-height: 164px; overflow: auto; border: 1px solid var(--am-border); border-radius: var(--am-radius-sm); }
.access-projects__option { min-height: 36px; padding: var(--am-space-xs) var(--am-space-md); column-gap: var(--am-space-sm); cursor: pointer; overflow-wrap: anywhere; }
.access-projects__option + .access-projects__option { border-top: 1px solid var(--am-border); }
.access-projects__option:hover { background: var(--am-hover-surface); }
.access-projects__option.is-selected { background: var(--am-action-soft); }
.access-projects__option small { display: block; color: var(--am-text-muted); }
.access-projects__empty { margin: 0; padding: var(--am-space-md); border: 1px solid var(--am-border); border-radius: var(--am-radius-sm); }
.access-checks label { min-height: 30px; }
.access-group-actions, .access-compatibility { display: flex; align-items: center; gap: var(--am-space-sm); margin-bottom: var(--am-space-sm); flex-wrap: wrap; }
.access-hint { color: var(--am-text-muted); font-size: 12px; margin: 8px 0 0; }
@media (max-width: 640px) { .access-checks { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
</style>
