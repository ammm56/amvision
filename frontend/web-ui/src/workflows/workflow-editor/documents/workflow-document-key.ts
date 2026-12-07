/** 文档比较忽略对象字段顺序，保留数组顺序和 JSON 导出语义。 */
export function workflowDocumentKey(value: unknown): string {
  return JSON.stringify(value, (_key, item) => item && typeof item === 'object' && !Array.isArray(item)
    ? Object.fromEntries(Object.keys(item).sort().map(key => [key, item[key]])) : item)
}
