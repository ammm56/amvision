# 典型应用与验收要点

以下按检测任务介绍可用方法和验收要点。工作流示例用于说明算法组合，现场配方、模型、标定文件和验收指标需按项目准备。

## 托盘检查与物料计数

先定位托盘并校正偏移和旋转，再按行列划分槽位。每个槽位保留位置编号，便于在结果图上找到异常物料。

| 检查时机 | 需要回答的问题 | 建议输出 |
| --- | --- | --- |
| 上料前检查空盘 | 是否残留物料或异物 | 残留数量、异常槽位、整盘判定 |
| 装盘后检查满盘 | 是否缺件、翻面或放置异常 | 各槽状态、有料数、合格数、异常位置 |
| 分拣与复核 | 不同物料各有多少，位置是否符合要求 | 各类数量、目标位置、需复核的目标 |
| 汇总与追溯 | 哪次检测出现异常，复检是否重复统计 | 检测记录、原图与结果图、分项统计 |

**计数时先明确统计对象。** 例如，满盘检查中有一件翻面、一处空槽，其余均合格。有料数比槽位数少一，合格数比槽位数少二。空盘检查中，合格槽位表示该处为空。定位失败或缺少分类结果时应单独标记，避免把未检查的位置计为空槽。

位置固定时可逐槽判断，散放物料可按类别统计检测框。目标相互贴靠时，可用实例分割分开轮廓，再按实例计数。跨图或跨批次累计前，需约定重复拍摄、复检和返工如何计数。参见[计数与结果显示](../../architecture/workflows/tray-count-display.md)。

## 目标定位与条码识别

1. **找到工件。** 按托盘槽位或检测框确定每件物料的位置，给同一图片中的目标分配编号。
2. **找到码区。** 位置固定时按工件基准截取读码区域。位置变化较大时，用目标检测寻找码区，再从原图裁剪，保留条码细节。
3. **读取内容。** 按码制解码，例如 Code 128、EAN-13、QR Code 或 Data Matrix。判断条码面是否朝上只能确认朝向，读取码值还需要解码。
4. **关联结果。** 把局部坐标换回原图坐标，逐件输出位置、码值和读取状态。缺件、未找到码区、找到但未读出、读出后与预期不符应分别记录，避免漏读一件导致后续码值错位。

工程参考包括[检测后裁剪读码与坐标还原](detection_deployment_qr_crop_remap.template.json)和[区域比对与读码节点](../../nodes/roi-comparison-and-crop-decode.md)。

## 传统机器视觉

光照稳定、工件几何特征明确时，可先用图像处理和尺寸规则验证。需要输出毫米等实际单位时，应完成对应测量平面的标定，再用独立参考件核对误差。

| 任务 | 典型应用 | 可参考的方法 |
| --- | --- | --- |
| 定位与对齐 | 找基准孔、校正工件偏转、对齐待检图和参考图 | [灰度匹配](industrial_vision_grayscale_locate.template.json)、[特征匹配](industrial_vision_feature_locate.template.json)、[形状匹配](industrial_vision_shape_locate.template.json) |
| 有无与数量检查 | 判断漏装、多装、残留，统计分离的孔或零件 | 阈值分割、连通域分析、面积与位置筛选 |
| 外观与轮廓检查 | 查找污点、缺口、毛刺和边缘断裂 | [参考图差分](industrial_single_frame_reference_diff_defect_gate.template.json)、[轮廓偏差](industrial_vision_contour_deviation.template.json)、[边缘连续性](industrial_single_frame_sobel_laplacian_edge_gap_gate.template.json) |
| 尺寸与形位检查 | 测量宽度、孔径、间距、平行度和同心度 | [亚像素边缘](industrial_vision_subpixel_edge_measure.template.json)、[线对测量](industrial_single_frame_line_pair_measure_gate.template.json)、[圆拟合](industrial_single_frame_circle_concentricity_gate.template.json) |
| 胶路与密封检查 | 定位断点，检查胶路宽度和偏移 | [胶路分析](industrial_vision_bead_inspect.template.json)、[密封质量判定](industrial_single_frame_sealant_quality_gate.template.json) |

## 深度学习与组合检测

工件外观差异大、背景复杂或缺陷形状不固定时，根据需要取得的结果选择模型任务。

导入同步推理示例后，先在模型节点选择当前项目的部署，再发布并启动。请求里的 `deployment_instance_id` 可省略，若填写须与节点绑定一致。跨项目迁移时重新检查部署和样本结果。

| 模型任务 | 典型应用 | 输出与后续处理 |
| --- | --- | --- |
| [图像分类](classification_deployment_sync_class_gate.template.json) | 区分品类、正反面、空槽与有料、外观等级 | 整图或局部区域的类别与分数，用于分选或复核 |
| [目标检测](industrial_single_frame_detection_position_gate.template.json) | 混料分拣、零件计数、漏装检查、码区定位 | 目标框、类别与分数，用于计数、位置判断或裁剪 |
| [旋转框检测](obb_deployment_sync_angle_gate.template.json) | 定位斜放的长条零件，检查装配角度 | 带角度的目标框，用于偏转判断和图像校正 |
| [实例分割](segmentation_deployment_sync_regions_gate.template.json) | 分开相邻物料，提取划痕、破损、异物或溢胶区域 | 每个实例的轮廓或掩膜，用于面积、占比和边界分析 |
| [关键点检测](pose_deployment_sync_presence_gate.template.json) | 定位端点、装配基准和特征点，检查点位是否齐全 | 点位坐标与置信度，用于距离、角度或相对位置检查 |

两类方法可以配合使用。例如，先用模型定位零件，再在原图上提取边缘、拟合几何特征并计算尺寸，最后按图纸公差判定。三维高度差、空间距离等测量可使用[点云测量流程](lithium-workpiece.md)，并核对坐标系和基准面。

已有模型可先用现场图片试跑。需要训练时，从图片或视频抽帧准备样本，完成标注和复核，划分训练、验证和测试集，再训练、评估并部署。可选的[辅助标注工作流](annotation_locateanything_sam3_pipeline.template.json)可根据文字提示定位目标并生成候选轮廓。训练与部署范围见[模型支持矩阵](../../reference/models/support-matrix.md)。

## 现场验收

| 验收项 | 样本与核对方法 |
| --- | --- |
| 检测与计数 | 覆盖空盘、满盘、部分装载、翻面和遮挡。对照人工记录逐槽、逐类检查，分别统计漏检、误检和每盘数量偏差 |
| 读码与关联 | 覆盖多码、反光、污损、缺码和相邻工件。按应读位置核对正确读取、未读、错码和归属错误，保留原图复查 |
| 定位与测量 | 用已知位置或尺寸的参考件，在视野中心、边缘和不同角度重复测量，记录误差与重复性。无效测量单列 |
| 外观与装配 | 用正常件、典型缺陷件和判定边界样本，按缺陷类别、尺寸和所在区域分别核对漏检与误判 |
| 运行与追溯 | 按实际分辨率和负载测量从触发到收到结果的耗时。复测超时、重复请求和重启，核对图像、记录及累计数量是否一致 |

验收前约定样本范围、统计分母、允许误差与处理节拍。迁移时按[应用包说明](../../api/workflow-app-packages.md)核对运行实例、触发入口和外部依赖。
