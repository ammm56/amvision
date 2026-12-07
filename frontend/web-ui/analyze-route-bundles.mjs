import fs from 'node:fs'
import path from 'node:path'
import { gzipSync } from 'node:zlib'

// 统计生产构建中路由的静态依赖；动态面板不计入首屏下载量。
const outputDirectory = process.env.AMVISION_BUNDLE_DIR
  ? path.resolve(process.env.AMVISION_BUNDLE_DIR)
  : path.resolve(import.meta.dirname, 'dist')
const manifest = JSON.parse(fs.readFileSync(path.join(outputDirectory, '.vite/manifest.json'), 'utf8'))
function dependencies(key, found = new Set()) {
  if (found.has(key)) return found
  const chunk = manifest[key]
  if (!chunk) throw new Error(`Missing manifest entry: ${key}`)
  found.add(key)
  for (const dependency of chunk.imports ?? []) dependencies(dependency, found)
  return found
}
const shell = dependencies('index.html')
function measure(keys) {
  const files = [...new Set([...keys].map(key => manifest[key].file))]
  return files.map(file => {
    const content = fs.readFileSync(path.join(outputDirectory, file))
    return { file, bytes: content.length, gzipBytes: gzipSync(content).length }
  })
}
const shellFiles = measure(shell)
const routes = Object.entries(manifest).filter(([, chunk]) => chunk.isDynamicEntry)
const results = routes.map(([key, chunk]) => {
  const sizes = measure([...dependencies(key)].filter(item => !shell.has(item)))
  return {
    route: key,
    entryBytes: fs.statSync(path.join(outputDirectory, chunk.file)).size,
    incrementalBytes: sizes.reduce((total, item) => total + item.bytes, 0),
    incrementalGzipBytes: sizes.reduce((total, item) => total + item.gzipBytes, 0),
    staticFiles: sizes,
  }
})
const report = JSON.stringify({ measuredAt: new Date().toISOString(), note: 'Static JavaScript only. Dynamic entries include routes and on-demand panels. Incremental sizes exclude the application shell; they are not navigation latency or actual browser transfer measurements.', shell: {
  bytes: shellFiles.reduce((total, item) => total + item.bytes, 0),
  gzipBytes: shellFiles.reduce((total, item) => total + item.gzipBytes, 0),
  staticFiles: shellFiles,
}, routes: results }, null, 2)
if (process.argv[2]) fs.writeFileSync(path.resolve(process.argv[2]), report + '\n')
else console.log(report)
