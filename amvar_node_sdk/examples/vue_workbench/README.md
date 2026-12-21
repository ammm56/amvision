# Vue 3 量规试算页面

本示例为 `example.station` 提供独立界面版本 `1.3.0`，精确配对同一 SDK 中的 `1.0.0` 后端。只在浏览器内根据补偿量模拟读数，无设备操作和工作流写入。

## 离线构建

作者环境使用 Python 3.12 及以上版本并安装 `amvar-node-sdk`，使用 Node.js 24、npm 和 `package.json` 列出的 Vue、Vite、Vue 插件。开发仓库先执行 `conda activate amvision`。从已安装的 SDK 复制示例到空工作目录可执行以下命令。

```sh
python -c "from importlib.resources import files; from shutil import copytree; copytree(files('amvar_node_sdk.examples').joinpath('vue_workbench'), 'station-page')"
cd station-page
```

按当前操作系统和架构预置 `node_modules`，包括 Vite 的本地构建依赖。已有完整 npm 缓存时也可使用 `npm install --offline --no-audit --no-fund`。构建与打包步骤不下载依赖。

```sh
npm run build
python package_ui.py dist output
```

从预置依赖的其他目录构建时，可在该目录内使用 PowerShell 从标准输入执行同一脚本。以下命令假定示例位于相邻的 `station-page` 目录。

```powershell
Get-Content -Raw ../station-page/build.mjs | node --input-type=module - ../station-page/dist ../station-page
python ../station-page/package_ui.py ../station-page/dist ../station-page/output
```

Vite 将页面及私有 Vue 运行时编译成单个 `index.mjs`，并生成 `style.css`。入口导出 `apiMajor = 1` 和 `views.gauge` 工厂，宿主调用 `update` 传递快照，关闭时调用 `dispose` 卸载本页的 Vue 应用。每个挂载点通过 ShadowRoot 隔离样式。打包脚本通过 SDK 的 `backend_digest` 计算后端内容摘要，使用 `build_ui` 写入描述符、入口和样式。部署只需导入 ZIP，现场无需 Node.js、npm、源码或 CDN。

## 验证

1. 在隔离的测试环境运行 `python -m amvar_node_sdk.examples.workbench samples`，从工作台导入并启用 `samples/station-backend-1.0.0.zip`。
2. 导入并启用 `output/station-vue-1.3.0.zip`。切换界面版本会替换同包当前页面和参数编辑器，原示例界面可通过版本管理恢复。
3. 选择有权使用的项目，打开“量规试算”或访问工作台路径 `/extensions/example.station/vue-gauge`。默认读数为 20.00 mm，补偿量为 1.25 mm 时显示 21.25 mm，点击“归零”后恢复默认值。
4. 修改示例后递增 `package.json` 的版本再重新构建和打包。同一发布者和版本不能重复发布不同内容。
