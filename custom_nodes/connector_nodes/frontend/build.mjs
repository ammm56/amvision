/** 构建机复用本仓库 Vue 工具链和无网络依赖的组件，产物独立装载。 */
import { createRequire } from 'node:module'
import { resolve, join } from 'node:path'
import { pathToFileURL } from 'node:url'

const src = import.meta.dirname
const client = resolve(src, '../../../frontend/web-ui')
const require = createRequire(join(client, 'package.json'))
const dependency = name => import(pathToFileURL(require.resolve(name)).href)
const { build } = await dependency('vite')
const { default: vue } = await dependency('@vitejs/plugin-vue')
if (!process.argv[2]) throw Error('请指定临时构建目录')
await build({
  root: client, configFile: false, publicDir: false,
  plugins: [{
    name: 'connector-modal-root', enforce: 'pre',
    transform(code, id) {
      // 原表单将弹窗移到 body。独立编辑器使用原生顶层 dialog，保持在各自 ShadowRoot。
      if (id.endsWith('.vue')) return code.replaceAll('<Teleport to="body">', '<Teleport to="body" disabled>')
    },
  }, vue()],
  resolve: {
    alias: [
      { find: 'vue-i18n', replacement: join(src, 'workbench/locale.ts') },
      { find: './editor-resources', replacement: join(src, 'workbench/resources.ts') },
      { find: '@/workflows/workflow-editor/components/WorkflowMeasurementResourcePicker.vue', replacement: join(src, 'workbench/TemplatePicker.vue') },
      ...['Select', 'ConfirmDialog', 'ImageViewer'].map(name => ({
        find: new RegExp('^(?:@/.+/|\\./)' + name + '\\.vue$'), replacement: join(src, 'workbench', name + '.vue'),
      })),
      { find: '@', replacement: join(client, 'src') },
    ],
    dedupe: ['vue', '@lucide/vue'],
  },
  define: {
    'process.env.NODE_ENV': '"production"',
    __VUE_OPTIONS_API__: false, __VUE_PROD_DEVTOOLS__: false, __VUE_PROD_HYDRATION_MISMATCH_DETAILS__: false,
  },
  build: {
    target: 'es2022', outDir: resolve(process.argv[2]), emptyOutDir: false, sourcemap: false,
    rolldownOptions: { output: { minify: true, codeSplitting: false } },
    lib: { entry: join(src, 'index.ts'), formats: ['es'], fileName: () => 'index.mjs', cssFileName: 'style' },
  },
})
