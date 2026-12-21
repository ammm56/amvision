import { recipeIssues } from './recipe-validation'
import type { WorkflowGraphNode, WorkflowGraphEdge } from '../types'

/** 当前 UI v1 不接受校验脚本。跨节点规则仅采用宿主校验和服务端预检。 */
export function builtinRecipeIssues(nodes: WorkflowGraphNode[], edges: WorkflowGraphEdge[], zh: boolean) {
  return recipeIssues(nodes, edges, {}, {}, zh)
}
