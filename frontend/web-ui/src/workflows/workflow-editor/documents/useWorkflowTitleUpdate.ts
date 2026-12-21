import { onScopeDispose, ref, watch, type Ref } from 'vue'
import { updateWorkflowApplicationMetadata } from '../services/workflow-application.service'
import type { WorkflowAppDocument } from '../services/workflow-app.service'

/** 重命名不替换文档，保证已受理的预览仍能按原对象接收事件。 */
export function useWorkflowTitleUpdate(options: {
  app: Ref<WorkflowAppDocument | null>
  project: Readonly<Ref<string>>
  routeId: Readonly<Ref<string>>
  close: () => void
  saved: () => void
  failed: (error: unknown) => void
}) {
  const saving = ref(false)
  let request: AbortController | undefined
  function invalidate() {
    request?.abort()
    request = undefined
    saving.value = false
    options.close()
  }
  watch([options.project, options.routeId, options.app], invalidate, { flush: 'sync' })
  onScopeDispose(invalidate)
  async function save(displayName: string) {
    const app = options.app.value, projectId = options.project.value
    if (saving.value || !app || !projectId) return
    const applicationId = app.applicationDocument.application_id
    if (applicationId !== options.routeId.value || app.applicationDocument.project_id !== projectId) return
    const controller = new AbortController()
    request = controller
    saving.value = true
    const current = () => request === controller && app === options.app.value &&
      options.project.value === projectId && options.routeId.value === applicationId
    try {
      const result = await updateWorkflowApplicationMetadata(projectId, applicationId, { displayName },
        AbortSignal.any([controller.signal, AbortSignal.timeout(15_000)]))
      if (!current()) return
      if (result.application_id !== applicationId || result.project_id !== projectId) {
        throw new Error('返回的应用与当前文档不一致，未更新标题。')
      }
      app.applicationDocument = {
        ...result, application: { ...app.applicationDocument.application, display_name: displayName },
      }
      options.close()
      options.saved()
    } catch (error) {
      if (current()) options.failed(error)
    } finally {
      if (request === controller) {
        request = undefined
        saving.value = false
      }
    }
  }
  return { saving, save }
}
