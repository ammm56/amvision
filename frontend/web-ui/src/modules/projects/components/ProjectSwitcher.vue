<template>
  <div class="project-switcher">
    <SelectField :model-value="projectStore.selectedProjectId" :options="projectOptions" :aria-label="ariaLabel" @update:model-value="selectProject" />
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'

import { useProjectStore } from '@/app/stores/project.store'
import SelectField from '@/shared/ui/components/Select.vue'

const props = defineProps<{ ariaLabel?: string; beforeChange?: () => boolean }>()

type SelectValue = string | number | boolean | null

const projectStore = useProjectStore()
const { t } = useI18n()

const projectOptions = computed(() => {
  if (projectStore.projects.length === 0) {
    return [{ label: projectStore.selectedProjectId, value: projectStore.selectedProjectId }]
  }
  return projectStore.projects.map((project) => ({
    label: project.project_id === 'project-1' && ['默认项目', 'Default Project', '既定プロジェクト', '기본 프로젝트'].includes(project.display_name ?? '')
      ? t('projects.defaultDisplayName')
      : project.display_name || project.project_id,
    value: project.project_id,
  }))
})

function selectProject(value: SelectValue): void {
  if (typeof value !== 'string' || value === projectStore.selectedProjectId || props.beforeChange?.() === false) return
  projectStore.selectProject(value)
}
</script>
