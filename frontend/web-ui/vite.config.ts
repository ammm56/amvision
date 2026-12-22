import fs from 'node:fs'
import path from 'node:path'
import { pathToFileURL } from 'node:url'

import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vitest/config'

const projectDirectory = import.meta.dirname
const packageJson = JSON.parse(
  fs.readFileSync(path.resolve(projectDirectory, 'package.json'), 'utf-8'),
) as { version?: string }

const frontendVersion =
  typeof packageJson.version === 'string' && packageJson.version.trim()
    ? packageJson.version.trim()
    : '0.0.0'
const vitestSetupFile = pathToFileURL(
  path.resolve(projectDirectory, 'vitest.setup.ts'),
).href

export default defineConfig({
  root: process.env.VITEST ? path.resolve(projectDirectory, '../..') : projectDirectory,
  plugins: [vue()],
  define: {
    __AMVISION_FRONTEND_VERSION__: JSON.stringify(frontendVersion),
  },
  resolve: {
    dedupe: ['vue', 'pinia', 'vue-i18n'],
    alias: {
      '@lucide/vue': path.resolve(projectDirectory, 'node_modules/@lucide/vue'),
      '@litegraph': path.resolve(projectDirectory, 'src/lib/litegraph/src'),
      '@': path.resolve(projectDirectory, 'src'),
    },
  },
  server: {
    fs: {
      allow: [
        projectDirectory,
        ...['LICENSE', 'LICENSE.zh-CN', 'NOTICE', 'COMMERCIAL_LICENSE.md'].map(file =>
          path.resolve(projectDirectory, '../..', file)),
      ],
    },
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    rolldownOptions: {
      output: {
        codeSplitting: {
          groups: [
            // 点云视图按需加载 Three.js，核心模块与 WebGL 渲染器、交互控件分开缓存。
            {
              name: 'vendor-three-core',
              test: /node_modules[\\/]three[\\/]build[\\/]three\.core\.js$/,
              includeDependenciesRecursively: false,
            },
            {
              name: 'vendor-three-webgl',
              test: /node_modules[\\/]three[\\/]build[\\/]three\.module\.js$/,
              includeDependenciesRecursively: false,
            },
            // 按库边界保留 ECharts → zrender 的单向依赖。按大小拆分会让颜色缓存先于 LRU 初始化。
            {
              name: 'vendor-zrender',
              test: /node_modules[\\/]zrender[\\/]/,
              priority: 2,
              includeDependenciesRecursively: false,
            },
            {
              name: 'vendor-echarts',
              test: /node_modules[\\/]echarts[\\/]/,
              priority: 2,
              includeDependenciesRecursively: false,
            },
            {
              name: 'vendor-vue',
              test: /node_modules[\\/](?:vue|vue-router|pinia|vue-i18n)[\\/]/,
              priority: 1,
            },
            // 图标与交互库独立复用；交互库不吸收外壳也使用的 VueUse 等依赖。
            {
              name: 'vendor-icons',
              test: /node_modules[\\/]@lucide[\\/]vue[\\/]/,
              priority: 1,
            },
            {
              name: 'vendor-interactions',
              test: /node_modules[\\/]reka-ui[\\/]/,
              priority: 1,
              includeDependenciesRecursively: false,
            },
          ],
        },
      },
    },
  },
  test: {
    root: path.resolve(projectDirectory, '../..'),
    alias: [
      {find:/^three$/,replacement:path.resolve(projectDirectory,'node_modules/three/build/three.module.js')},
      {find:'three/addons',replacement:path.resolve(projectDirectory,'node_modules/three/examples/jsm')},
      ...['vue','vue-i18n','vue-router','pinia','reka-ui','vitest','@vue/test-utils'].map(name=>({find:name,replacement:path.resolve(projectDirectory,`node_modules/${name}`)})),
    ],
    environment: 'jsdom',
    globals: true,
    include: [
      'frontend/web-ui/src/**/*.test.ts', 'tests/frontend/**/test_*.ts',
      // 可选源码回归只在显式请求时运行，发行构建和常规测试都不扫描包目录。
      ...(process.env.AMVAR_REFERENCE_TESTS === '1' ? ['custom_nodes/*/frontend/tests/test_*.ts'] : []),
    ],
    setupFiles: [vitestSetupFile],
  },
})
