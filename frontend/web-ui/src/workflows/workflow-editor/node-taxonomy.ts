// 内建分类沿用产品顺序。扩展分类从节点声明中读取顺序，宿主不登记包 ID。
const coreOrder = [
  'core.io.image',
  'core.io.file',
  'core.io.input',
  'core.io.response',
  'core.io.video',
  'core.ui.preview',
  'core.logic.condition',
  'core.logic.collection',
  'core.logic.branch',
  'core.logic.iteration',
  'core.logic.parallel',
  'core.logic.object',
  'core.logic.transform',
  'core.logic.event',
  'core.logic.variable',
  'core.logic.rule',
  'core.model.inference',
  'core.model.lifecycle',
  'core.dataset.import',
  'core.dataset.export',
  'core.deployment.runtime',
  'core.task.observation',
  'core.inspection.record',
  'core.vision.roi',
  'core.vision.region',
  'core.vision.geometry',
  'core.vision.position',
  'core.vision.assembly',
  'core.vision.continuity',
  'core.vision.defect',
  'core.vision.video',
]

export interface NodeCategoryParts {
  rootId: string
  rootLabel: string
  childLabel: string
}

export type WorkflowNodeVisualCategory =
  | 'input-output'
  | 'vision'
  | 'model'
  | 'transform'
  | 'logic'
  | 'integration'
  | 'utility'

const visualCategoryKeywords: Array<[WorkflowNodeVisualCategory, string[]]> = [
  ['input-output', ['core.io', '.io.', '.input', '.output', '.response', '.preview']],
  ['model', ['.model.', '.inference', '.deployment', '.runtime']],
  ['logic', ['.logic.', '.condition', '.branch', '.iteration', '.parallel', '.rule', '.variable']],
  ['integration', ['.integration', '.protocol', '.http', '.api', '.plc', '.trigger', '.camera']],
  ['vision', ['core.vision', '.vision.', '.image.', '.mask.', '.inspection', '.measurement', '.detection', '.matching', '.segmentation']],
  ['transform', ['.transform', '.filter', '.threshold', '.morphology', '.geometry', '.calibration']],
]

export function readNodeVisualCategory(category: string, nodeTypeId = ''): WorkflowNodeVisualCategory {
  const searchableValue = `${category} ${nodeTypeId}`.toLowerCase()
  for (const [visualCategory, keywords] of visualCategoryKeywords) {
    if (keywords.some((keyword) => searchableValue.includes(keyword))) return visualCategory
  }
  return 'utility'
}

export function readNodeCategoryParts(category: string): NodeCategoryParts {
  const rawTokens = category
    .split(/[./]+/)
    .map((token) => token.trim())
    .filter(Boolean)
  // 三层及以上路径的第一段为命名空间。两层名称完整保留。
  const tokens = rawTokens.length >= 3 ? rawTokens.slice(1) : rawTokens
  const rootId = tokens[0] ?? category
  const childTokens = tokens.slice(1)
  return {
    rootId,
    rootLabel: humanizeNodeCategoryToken(rootId),
    childLabel: childTokens.length > 0
      ? childTokens.map(humanizeNodeCategoryToken).join(' ')
      : humanizeNodeCategoryToken(rootId),
  }
}

export function readNodeCategoryLabel(category: string): string {
  const parts = readNodeCategoryParts(category)
  return parts.rootLabel === parts.childLabel
    ? parts.rootLabel
    : `${parts.rootLabel} / ${parts.childLabel}`
}

export function compareNodeCategories(sourceId: string, left: string, right: string): number {
  const order = sourceId === 'core' ? coreOrder : []
  const leftIndex = order.indexOf(left)
  const rightIndex = order.indexOf(right)
  if (leftIndex >= 0 || rightIndex >= 0) {
    if (leftIndex < 0) return 1
    if (rightIndex < 0) return -1
    return leftIndex - rightIndex
  }
  return readNodeCategoryLabel(left).localeCompare(readNodeCategoryLabel(right))
}

export function humanizeNodeCategoryToken(token: string): string {
  const normalizedToken = token.toLowerCase()
  const fixedLabels: Record<string, string> = {
    api: 'API',
    cv: 'CV',
    http: 'HTTP',
    io: 'IO',
    opencv: 'OpenCV',
    plc: 'PLC',
    roi: 'ROI',
    sql: 'SQL',
    ui: 'UI',
    uvc: 'UVC',
  }
  if (Object.hasOwn(fixedLabels, normalizedToken)) return fixedLabels[normalizedToken]
  const dimension = /^([a-z]+)([23])d$/i.exec(token)
  if (dimension) return `${dimension[2]}D ${humanizeNodeCategoryToken(dimension[1])}`
  return token
    .split(/[-_]+/)
    .filter(Boolean)
    .map((part) => Object.hasOwn(fixedLabels, part.toLowerCase()) ? fixedLabels[part.toLowerCase()] : part.replace(/^\w/, (character) => character.toUpperCase()))
    .join(' ')
}
