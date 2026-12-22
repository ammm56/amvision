/** 旧组件测试的源码入口。独立构建改用 workbench/resources。 */
import { useProjectStore } from '@/app/stores/project.store'
import { listMeasurementResources, readMeasurementResource, readMeasurementResourceImage } from '@/workflows/workflow-editor/services/measurement-resource.service'

export function useEditorResources() {
  return { project: useProjectStore(), listMeasurementResources, readMeasurementResource, readMeasurementResourceImage }
}
