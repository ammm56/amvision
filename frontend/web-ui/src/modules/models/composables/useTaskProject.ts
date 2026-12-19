import { watch, type Ref } from 'vue'
import { useProjectStore } from '@/app/stores/project.store'

/** 直接打开详情或刷新时恢复任务所属项目。任务轮询不应反复切换项目。 */
export function useTaskProject(task: Readonly<Ref<{ task_id: string; project_id: string } | null | undefined>>) {
  const projects = useProjectStore()
  watch([
    () => task.value?.task_id,
    () => task.value?.project_id,
    () => Boolean(task.value && projects.projects.some(item => item.project_id === task.value?.project_id)),
  ], ([, projectId, visible]) => {
    if (visible && projectId && projectId !== projects.selectedProjectId) projects.selectProject(projectId)
  }, { immediate: true })
}
