import { resolve } from 'node:path'
import vue from '@vitejs/plugin-vue'
import { build } from 'vite'

// 允许从已预置依赖的离线构建目录调用。默认在当前目录构建。
const [output = 'dist', source = '.'] = process.argv.slice(2)
await build({
  configFile: false,
  publicDir: false,
  plugins: [vue()],
  resolve: { dedupe: ['vue'] },
  define: {
    'process.env.NODE_ENV': '"production"',
    __VUE_OPTIONS_API__: false,
    __VUE_PROD_DEVTOOLS__: false,
    __VUE_PROD_HYDRATION_MISMATCH_DETAILS__: false,
  },
  build: {
    target: 'es2022',
    outDir: resolve(output),
    emptyOutDir: false,
    sourcemap: false,
    rolldownOptions: { output: { minify: true } },
    lib: {
      entry: resolve(source, 'index.ts'),
      formats: ['es'],
      fileName: () => 'index.mjs',
      cssFileName: 'style',
    },
  },
})
