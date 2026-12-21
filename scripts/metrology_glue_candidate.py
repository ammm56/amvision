"""四胶条工程候选配方；只组合公开节点，不包含测量算法或测试依赖。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from amvar_node_sdk.cloud.contracts.boundary3d import ExtractBoundaryParameters
from amvar_node_sdk.cloud.contracts.dimension3d_parameters import MeasureExtentsParameters
from amvar_node_sdk.cloud.contracts.raster3d import CalibratedRaster
from amvar_node_sdk.cloud.contracts.thickness3d import LocalThicknessParameters
from backend.contracts.workflows.workflow_graph import (
    FlowApplication,
    WorkflowGraphTemplate,
)


FRAME = "glue-candidate"
IDENTITY = [[1, 0, 0], [0, 1, 0], [0, 0, 1]]
# 四条候选纸带共同位于纸内的纵向范围；不含首尾外部低平台和边缘缺测带。
# 只限制拟面支持，完整核心和半高评价窗不缩减；不是节点默认值。
DATUM_SUPPORT_Y = (10.5, 174.0)
# 原图人工定位的候选列区；不是按报告尺寸反算或自动寻优的结果。
OBJECTS = {
    "J1": (15.0, 28.5, (12.0, 14.0), (43.0, 45.0)),
    "J2": (28.5, 42.0, (12.0, 14.0), (43.0, 45.0)),
    "J3": (55.0, 68.7, (51.0, 53.0), (84.0, 86.0)),
    "J4": (68.7, 82.6, (51.0, 53.0), (84.0, 86.0)),
}
REPORT = {
    "J1": {"thickness": 1.731, "length": 164.065, "width": 13.570},
    "J2": {"thickness": 1.722, "length": 164.157, "width": 13.644},
    "J3": {"thickness": 1.594, "length": 164.104, "width": 13.801},
    "J4": {"thickness": 1.434, "length": 164.113, "width": 13.717},
}


def calibration():
    """显式工程候选；XY 对应像素行列，不冒充厂家标定或 PLY 坐标。"""
    return CalibratedRaster.model_validate(
        dict(
            format_id="amvision.calibrated-raster.v1",
            width=9000,
            height=19950,
            dtype="uint16",
            calibration_id="glue-engineering-candidate",
            calibration_revision="unconfirmed-1",
            position_dtype="float32",
            spatial=dict(
                length_unit="mm",
                unit_source="configuration",
                frame_id=FRAME,
                axes=dict(
                    handedness="right",
                    axis_labels=["column", "row", "height"],
                    definition_source="configuration",
                ),
            ),
            projection=dict(
                kind="orthographic-height",
                origin=[0, 0, 0],
                column_direction=[1, 0, 0],
                row_direction=[0, 1, 0],
                height_direction=[0, 0, 1],
                column_step=0.01,
                row_step=0.01,
            ),
            value_scale=0.002,
            value_offset=-64,
            validity=dict(invalid_raw_values=[0], minimum=None, maximum=None),
        )
    )


def roi(name, x0, x1, y0, y1):
    """有限 XYZ 区；Z 覆盖 uint16 候选映射，不按高度删除不利样本。"""
    return dict(
        roi_id=name,
        rois=[
            dict(
                roi_id=name,
                frame_id=FRAME,
                length_unit="mm",
                kind="box",
                geometry=dict(
                    center=[(x0 + x1) / 2, (y0 + y1) / 2, 1.535],
                    size=[x1 - x0, y1 - y0, 131.07],
                    rotation=IDENTITY,
                ),
            )
        ],
    )


def policy(name, rules):
    """只构建现有限值契约；工程候选限值不是行业标准或产品公差。"""
    return dict(policy_id=name, policy_version=1, rules=rules)


def thickness_parameters(name):
    """长度 5–95%、宽度中间 60% 的完整核心，十个连续评价窗。"""
    x0, x1, a, b = OBJECTS[name]
    margin = (x1 - x0) * 0.2
    windows = []
    for i in range(10):
        lo, hi = 8 + i * 17, 8 + (i + 1) * 17
        windows.append(
            dict(
                window_id=f"{name}-w{i}",
                interval=[lo, hi],
                side_a=roi(
                    f"{name}-a{i}",
                    *a,
                    max(lo, DATUM_SUPPORT_Y[0]),
                    min(hi, DATUM_SUPPORT_Y[1]),
                ),
                side_b=roi(
                    f"{name}-b{i}",
                    *b,
                    max(lo, DATUM_SUPPORT_Y[0]),
                    min(hi, DATUM_SUPPORT_Y[1]),
                ),
                plane_fit=dict(
                    feature_id=f"{name}-p{i}",
                    positive_normal=[0, 0, 1],
                    min_orientation_cosine=0.9,
                    algorithm=dict(kind="svd"),
                    quality_policy=policy(
                        f"{name}-plane",
                        [
                            dict(item_id="inlier_count", unit="1", lower=100),
                            dict(item_id="tangent_ratio", unit="1", lower=0.01),
                            dict(item_id="normal_gap", unit="1", lower=0.01),
                            dict(item_id="rms", unit="mm", upper=0.03),
                            dict(item_id="max_residual", unit="mm", upper=0.1),
                        ],
                    ),
                ),
            )
        )
    return LocalThicknessParameters.model_validate(
        dict(
            item_id=f"{name}-thickness",
            frame_id=FRAME,
            length_unit="mm",
            axis_origin=[0, 0, 0],
            axis_direction=[0, 1, 0],
            core=roi(f"{name}-core", x0 + margin, x1 - margin, 18.2, 165.8),
            core_statistic="raster-row-medians",
            local_sampling=dict(kind="core"),
            support_radius=0.1,
            reference_policy=dict(kind="plane-extension", max_extension_distance=16),
            windows=windows,
            quality_policy=policy(
                f"{name}-support",
                [
                    dict(item_id="reference_count", unit="1", lower=3),
                    dict(item_id="reference_covered", unit="1", lower=1),
                    dict(item_id="reference_direction_cosine", unit="1", lower=0.9),
                    dict(item_id="reference_nearest_distance", unit="mm", upper=0.1),
                    dict(item_id="reference_triangle_edge", unit="mm", upper=0.1),
                    dict(item_id="reference_max_residual", unit="mm", upper=0.1),
                ],
            ),
            side_quality_policy=policy(
                f"{name}-sides",
                [
                    dict(
                        item_id=f"{side}_{metric}",
                        unit="1" if metric == "count" else "mm",
                        **(
                            dict(lower=100)
                            if metric == "count"
                            else dict(upper=0.03 if metric == "rms" else 0.1)
                        ),
                    )
                    for side in ("a", "b")
                    for metric in ("count", "rms", "max_residual")
                ],
            ),
        )
    )


def boundary_parameters(name):
    """同次局部半高和显式检查带；不把缺口补成闭合环。"""
    x0, x1, _, _ = OBJECTS[name]
    selection = roi(f"{name}-outline", x0 - 1, x1 + 1, 8, 178)
    return ExtractBoundaryParameters.model_validate(
        dict(
            feature_id=f"{name}-half",
            region=selection,
            evaluation=dict(
                frame_id=FRAME, length_unit="mm", origin=[0, 0, 0], rotation=IDENTITY
            ),
            method=dict(
                kind="local-half-height",
                numeric_tolerance=1e-7,
                source=dict(
                    thickness_item_id=f"{name}-thickness",
                    frame_id=FRAME,
                    length_unit="mm",
                    direction=[0, 0, 1],
                    seams=[
                        dict(
                            seam_id=f"{name}-seam{i}",
                            left_window_id=f"{name}-w{i}",
                            right_window_id=f"{name}-w{i + 1}",
                            region=roi(
                                f"{name}-band{i}",
                                x0 - 1,
                                x1 + 1,
                                8 + (i + 1) * 17 - 0.25,
                                8 + (i + 1) * 17 + 0.25,
                            ),
                            max_datum_difference=0.03,
                            max_half_height_difference=0.03,
                        )
                        for i in range(9)
                    ],
                ),
            ),
            surface=dict(
                alpha_radius=0.05,
                max_edge_length=0.1,
                max_normal_step=3,
                min_projected_area=1e-8,
            ),
            targets=[
                dict(
                    segment_id="perimeter", region=selection, closed=True, role="outer"
                )
            ],
            quality_policy=policy(
                f"{name}-boundary",
                [
                    dict(item_id="support_count", unit="1", lower=4),
                    dict(item_id="length", unit="mm", lower=1),
                ],
            ),
        )
    )


def dimensions_parameters(name):
    """复用最小面积矩形并继承同次边界评价面，不用报告值填结果。"""
    return MeasureExtentsParameters.model_validate(
        dict(
            source=dict(
                kind="boundary",
                selection=dict(feature_id=f"{name}-half", segment_ids=["perimeter"]),
            ),
            evaluation=dict(kind="feature", frame_id=FRAME, length_unit="mm"),
            mode=dict(
                kind="minimum-area-rectangle",
                area_abs_tolerance=1e-8,
                area_rel_tolerance=1e-10,
                dimension_abs_tolerance=1e-6,
                dimension_rel_tolerance=1e-10,
                orientation_tolerance_radians=1e-7,
            ),
            outputs=[
                dict(component=c, item_id=f"{name}-{c}") for c in ("length", "width")
            ],
            quality_policy=policy(
                f"{name}-dimension",
                [dict(item_id="geometry_usable", unit="1", lower=1)],
            ),
        )
    )


def build_documents(*, bilateral=False, selected=False, strip=None):
    """普通公开图；每条胶条独立显示厚度和长宽，所有边均显式存在。"""
    nodes, edges, outputs, bindings = [], [], [], []
    if strip is not None and (not selected or strip not in OBJECTS):
        raise ValueError("单条调试必须选择独立选位配方中的已有胶条")
    names = (strip,) if strip else tuple(OBJECTS)
    if selected:
        from scripts.metrology_glue_selected import (
            selected_edges,
            selected_layout,
            span_settings,
        )

        views, groups, boundary_positions = selected_layout(names)
    else:
        groups = []
    thickness_builder, boundary_builder = thickness_parameters, boundary_parameters
    if bilateral or selected:
        from scripts.metrology_glue_bilateral import (
            bilateral_parameters,
            bilateral_boundary_parameters,
        )

        thickness_builder, boundary_builder = (
            bilateral_parameters,
            bilateral_boundary_parameters,
        )

    def node(identifier, kind, parameters, x=0, y=0):
        nodes.append(
            dict(
                node_id=identifier,
                node_type_id="custom.metrology3d." + kind,
                parameters=parameters,
                ui_state=views[identifier] if selected else dict(x=x, y=y),
            )
        )

    def edge(a, port, b, target):
        edges.append(
            dict(
                edge_id=f"{a}-{port}-{b}-{target}",
                source_node_id=a,
                source_port=port,
                target_node_id=b,
                target_port=target,
            )
        )

    node(
        "raster",
        "raster-to-cloud",
        dict(
            settings=dict(
                kind="file",
                file_format="tiff",
                calibration=calibration().model_dump(
                    mode="json", exclude={"format_id", "width", "height", "dtype"}
                ),
            )
        ),
        0,
        0,
    )
    node(
        "filter",
        "filter-valid",
        dict(finite_fields=["positions"], sentinels=[]),
        300,
        0,
    )
    edge("raster", "cloud", "filter", "cloud")
    for i, name in enumerate(names):
        y = i * 700
        if selected:
            branches = [
                ("thickness", "measure-step", thickness_builder(name)),
                *((s, "extract-boundary", p) for s, p in selected_edges(name)),
                (
                    "width",
                    "measure-step",
                    span_settings(f"{name}-width", [1, 0, 0]),
                ),
                (
                    "length",
                    "measure-step",
                    span_settings(f"{name}-length", [0, 1, 0]),
                ),
            ]
        else:
            branches = [
                ("thickness", "measure-step", thickness_builder(name), 650, y),
                ("half", "extract-boundary", boundary_builder(name), 1050, y),
                ("dimensions", "measure-extents", dimensions_parameters(name), 1450, y),
            ]
            groups.append(
                dict(
                    group_id=name,
                    name=name + " 厚度、半高与长宽 · 候选",
                    rect=dict(x=610, y=y - 50, width=1620, height=650),
                    member_node_ids=[
                        f"{name}-{s}"
                        for s in ("thickness", "half", "dimensions", "preview")
                    ],
                    color="#256D85",
                    collapsed=False,
                )
            )
        for suffix, kind, settings, *position in branches:
            node(
                f"{name}-{suffix}",
                kind,
                dict(settings=settings.model_dump(mode="json")),
                *position,
            )
        preview = f"{name}-preview"
        node(
            preview,
            "cloud-preview",
            dict(point_limit=1000, color=dict(mode="solid")),
            1850,
            y,
        )
        edge("filter", "cloud", f"{name}-thickness", "target")
        if not selected:
            edge("filter", "cloud", f"{name}-half", "cloud")
        edge("filter", "cloud", preview, "cloud")
        for port in ("features", "evidence"):
            if not selected:
                edge(f"{name}-thickness", port, f"{name}-half", port)
            edge(f"{name}-thickness", port, preview, port)
        if selected:
            for side, dim, port in (
                ("left", "width", "reference"),
                ("right", "width", "target"),
                ("head", "length", "reference"),
                ("tail", "length", "target"),
            ):
                side_id = f"{name}-{side}"
                edge("filter", "cloud", side_id, "cloud")
                edge(side_id, "cloud", f"{name}-{dim}", port)
                edge(side_id, "features", preview, "features")
            for dim in ("width", "length"):
                edge(f"{name}-{dim}", "evidence", preview, "evidence")
        else:
            edge(f"{name}-half", "features", f"{name}-dimensions", "features")
            edge(f"{name}-half", "features", preview, "features")
            edge(f"{name}-dimensions", "evidence", preview, "evidence")
        outputs.append(
            dict(
                output_id=name,
                display_name=views[preview]["title"]
                if selected
                else name + " 工程候选",
                payload_type_id="response-body.v1",
                source_node_id=preview,
                source_port="body",
            )
        )
        bindings.append(
            dict(
                binding_id=name,
                direction="output",
                template_port_id=name,
                binding_kind="http-response",
            )
        )
    graph = WorkflowGraphTemplate.model_validate(
        dict(
            template_id="glue-tiff-engineering-candidate",
            template_version="1.0.0",
            display_name="四胶条 TIFF 工程候选 · 标定待确认",
            nodes=nodes,
            edges=edges,
            groups=groups,
            template_inputs=[
                dict(
                    input_id="input",
                    display_name="完整深度 TIFF",
                    payload_type_id="file-ref.v1",
                    target_node_id="raster",
                    target_port="file",
                )
            ],
            template_outputs=outputs,
        )
    )
    app = FlowApplication.model_validate(
        dict(
            application_id="glue-tiff-engineering-candidate",
            display_name=graph.display_name,
            description="工程候选标定与 ROI，未确认物理毫米；无产品公差判定、不自动保存原云。",
            template_ref=dict(
                template_id=graph.template_id,
                template_version=graph.template_version,
                source_uri="glue-candidate.json",
            ),
            bindings=[
                dict(
                    binding_id="cloud",
                    direction="input",
                    template_port_id="input",
                    binding_kind="api-request",
                    metadata={"display_name": graph.template_inputs[0].display_name}
                    if selected
                    else {},
                    config=dict(
                        allowed_media_types=["image/tiff", "application/octet-stream"],
                        max_file_bytes=1_000_000_000,
                    ),
                ),
                *bindings,
            ],
            metadata=dict(
                project_id="project-1",
                physical_calibration_claimed=False,
                calibration_status="engineering-candidate-unconfirmed",
                reference_report={n: REPORT[n] for n in names},
                app_mode=dict(
                    format_id="amvision.workflow-app-mode.v1",
                    title=graph.display_name,
                    displays=[
                        dict(
                            node_id=f"{n}-preview",
                            output_port="body",
                            title=views[f"{n}-preview"]["title"]
                            if selected
                            else n + " 工程候选",
                            size="large",
                        )
                        for n in names
                    ],
                ),
            ),
        )
    )
    if bilateral or selected:
        graph = graph.model_copy(
            update={
                "template_id": graph.template_id
                + ("-selected" if selected else "-bilateral")
                + (f"-{strip.lower()}" if strip else ""),
                "display_name": (
                    f"{strip} 胶条 TIFF 工程候选 · 标定待确认"
                    if strip
                    else graph.display_name
                )
                + (" · 独立选位" if selected else " · 双侧基准"),
            }
        )
        app = app.model_copy(
            update={
                "application_id": graph.template_id,
                "display_name": graph.display_name,
                "template_ref": app.template_ref.model_copy(
                    update={"template_id": graph.template_id}
                ),
                "metadata": {
                    **app.metadata,
                    "thickness_method": "bilateral-thickness",
                    **(
                        {
                            "app_mode": {
                                **app.metadata["app_mode"],
                                "title": graph.display_name,
                            },
                            "span_method": "independent-section-medians",
                            "workflow_graph_editor": {
                                "boundary_positions": boundary_positions
                            },
                        }
                        if selected
                        else {}
                    ),
                },
            }
        )
    return graph, app


def main():
    """只导出用户指定的新文件，不启动服务或修改业务草稿。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    methods = parser.add_mutually_exclusive_group()
    methods.add_argument(
        "--bilateral", action="store_true", help="导出独立的双侧基准工程候选"
    )
    methods.add_argument(
        "--selected", action="store_true", help="导出左右及首尾分别选位的候选"
    )
    parser.add_argument(
        "--strip", choices=OBJECTS, help="只导出指定胶条，独立 App ID，用于现场选位"
    )
    args = parser.parse_args()
    if args.strip and not args.selected:
        parser.error("--strip 仅适用于 --selected")
    graph, app = build_documents(
        bilateral=args.bilateral, selected=args.selected, strip=args.strip
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(
            dict(
                format_id="amvision.workflow-app-document.v1",
                template=graph.model_dump(mode="json"),
                application=app.model_dump(mode="json"),
            ),
            stream,
            ensure_ascii=False,
            indent=2,
        )
        stream.write("\n")


if __name__ == "__main__":
    main()
