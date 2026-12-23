import { apiV2Request } from '@/shared/api/http-client'
import type { WorkflowGraphTemplate } from '../types'

export interface PreviewSubmission {
  request_id: string
  document_revision: string | null
  template: WorkflowGraphTemplate
  application: object
  input_bindings: object
  input_ids: Record<string, string[]>
  execution_scope: { kind: string; entry_id?: string; target_node_id?: string; input_port?: string; input_display?: object }
}

export interface PreviewReview {
  required: boolean
  nodes: Record<string, string>
  execution: { packages?: Record<string, { content_sha256: string }> } | null
  ui: Record<string, string>
  review_digest: string
  token?: string
  expires_in?: number
}

export interface PreviewReviewContext {
  requiredNodeId?: string
  signal: AbortSignal
  isCurrent: () => boolean
  confirm?: (review: PreviewReview, run: PreviewSubmission, signal: AbortSignal) => Promise<boolean>
}

/** /runs 已发出但无明确回执。禁止把这种结果当成取消、拒绝或可重试的失败。 */
export class PreviewSubmissionUncertainError extends Error {
  constructor(readonly requestId: string) {
    super(`未能确认预览是否已受理，工作台未重发请求。请先核对运行状态。请求编号 ${requestId}`)
  }
}

/** 服务端根据实际运行请求确定所有受保护的上游节点，包含输入检查的检查器。 */
export async function reviewSubmission(sessionId: string, run: PreviewSubmission, context: PreviewReviewContext) {
  const { signal, isCurrent, confirm } = context
  const request = (digest?: string) => apiV2Request<PreviewReview>('/workflows/preview-reviews', {
    method: 'POST', signal: AbortSignal.any([signal, AbortSignal.timeout(15_000)]), retryOnUnauthorized: false,
    body: { session_id: sessionId, run, ...(digest ? { confirm_digest: digest } : {}) },
  })
  const review = await request()
  if (signal.aborted || !isCurrent()) return null
  if (context.requiredNodeId && (!review.required || !Object.hasOwn(review.nodes, context.requiredNodeId))) {
    throw new Error('预览未包含请求节点的操作复核，已阻止启动。')
  }
  if (review.required === false && !Object.keys(review.nodes).length) return {}
  if (!review.required || !review.review_digest || !Object.keys(review.nodes).length || !confirm) {
    throw new Error('预览缺少有效复核信息，请检查节点包和工作台界面。')
  }
  if (!await confirm(review, run, signal) || signal.aborted || !isCurrent()) return null
  const approved = await request(review.review_digest)
  if (signal.aborted || !isCurrent()) return null
  if (!approved.required || approved.review_digest !== review.review_digest ||
      !approved.token || !(Number(approved.expires_in) > 0)) {
    throw new Error('预览复核凭证无效，请重新预览。')
  }
  return { token: approved.token }
}
