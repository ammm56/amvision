import { apiRequest } from '@/shared/api/http-client'
import type { WorkflowNodeCatalogResponse } from '../types'

export interface WorkflowNodeCatalogQuery {
  category?: string
  nodePackId?: string
  payloadTypeId?: string
  keyword?: string
  resolveParameterUi?: boolean
}

export async function getWorkflowNodeCatalog(query: WorkflowNodeCatalogQuery = {}, signal?: AbortSignal): Promise<WorkflowNodeCatalogResponse> {
  return apiRequest<WorkflowNodeCatalogResponse>('/workflows/node-catalog', {
    ...(signal ? { signal } : {}),
    query: {
      category: query.category,
      node_pack_id: query.nodePackId,
      payload_type_id: query.payloadTypeId,
      q: query.keyword,
      resolve_parameter_ui: query.resolveParameterUi,
      // 目录和编辑器均使用顶层定义，分类只读取名称和数量。
      include_palette_definitions: false,
    },
  })
}
