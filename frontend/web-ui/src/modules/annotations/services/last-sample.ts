/** 最近编辑位置按账号、项目和作业隔离，恢复副本仍由 IndexedDB 独立保存。 */
export function lastSample(user: string | undefined, project: string, job: string, sample?: string) {
  if (!user) return null
  const key = 'amvision:annotation:last:' + JSON.stringify([user, project, job])
  try {
    if (sample) localStorage.setItem(key, sample)
    return localStorage.getItem(key)
  } catch {
    return null
  }
}
