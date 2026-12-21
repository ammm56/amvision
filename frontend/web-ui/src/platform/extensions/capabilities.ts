import type { PageId } from '@/platform/auth/page-access'
import type { PageCapability, PanelCapability } from './types'

// 纯声明页面的可见性与脚本调用宿主时使用相同的目标页面权限。
export const pageTargets = {
  'models.deployments.open': ['deployments', 'deploymentId'],
  'tasks.detail.open': ['tasks', 'taskId'],
  'workflows.editor.open': ['workflow-graph', 'applicationId'],
} as const satisfies Record<PageCapability, readonly [PageId, string]>

export const panelTargets = {
  'tasks.progress': 'tasks',
  'deployments.select': 'deployments',
  'resources.select': 'workflow-graph',
  'images.view': 'workflow-graph',
  'roi.edit': 'workflow-graph',
} as const satisfies Record<PanelCapability, PageId>
