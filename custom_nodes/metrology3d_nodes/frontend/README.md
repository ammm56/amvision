# 3D Metrology 工作台扩展

## 离线构建

在仓库根目录执行下列命令。作者构建机使用 `frontend/web-ui` 的 Node.js、Vue 3 和 Vite 开发依赖，Python 端使用项目 conda 环境内的 SDK。先完成后端清单与目录校验，再生成界面与后端内容精确配对的联合 ZIP。

```powershell
conda activate amvision
node custom_nodes/metrology3d_nodes/frontend/build.mjs .tmp/m3-ui
node custom_nodes/metrology3d_nodes/frontend/smoke.mjs .tmp/m3-ui
python -m custom_nodes.metrology3d_nodes.frontend.package_ui .tmp/m3-ui .tmp/m3-ui/metrology3d.zip
```

`smoke.mjs` 使用无头 Chrome 检查离线加载、表单弹窗、ROI 应用、只读切换和撤销，点云宿主由测试替身提供。设置 `PLAYWRIGHT_BROWSER_CHANNEL` 可改用其他已安装的 Chromium 通道。仅交付界面时，给打包命令增加 `--ui-only`。后端清单变更后需要重新生成匹配的界面。现场通过工作台安装 ZIP，使用同目录 64 位 Python 运行时，浏览器无需 Node.js、源码路径或 CDN。

## 工作台行为

`editors.json` 登记参数与检查器。平面拟合在节点检查器中同时提交 `support` 和 `settings`，其余表单只提交当前字段。参数写回保留宿主的版本检查、只读限制、连线保护和撤销。切换项目或撤销授权时卸载 Vue 应用。

点云查看器由工作台按当前成功预览、项目和直接输入端口分配。先在工作台完成预览，再打开三维参数表单。过期预览不可复用。编辑器通过可选的 `host.mountCloudPreview` 使用宿主查看器，接收坐标、ROI 和选择事件，原始点云与资产明细保留在宿主。缺少此接口的工作台仍可编辑表单。独立包不触发预览执行、原始文件检查或设备命令。
