"""锡球样板配方：只配置公开节点，不依赖离线测量结果或本机样本路径。"""

import argparse
import json
from pathlib import Path

from backend.contracts.workflows.workflow_graph import (
    CPU_CORE_POLICY_NODE,
    FlowApplication,
    WorkflowGraphTemplate,
)


def recipe_parameters():
    """初始图像格是示教数据；最终参考格不能作为初始窗口或预填结果。"""
    ox, oy = 1452.0170638182929, 583.0042739178504
    return {
        "raster": dict(
            kind="file",
            file_format="tiff",
            calibration=dict(
                calibration_id="bga-camera-export",
                calibration_revision="sample-report-1",
                projection=dict(
                    kind="orthographic-height",
                    origin=[0, 0, 0],
                    column_direction=[1, 0, 0],
                    row_direction=[0, 1, 0],
                    height_direction=[0, 0, 1],
                    row_step=0.01,
                    column_step=0.01,
                ),
                spatial=dict(
                    frame_id="bga-sensor",
                    length_unit="mm",
                    unit_source="configuration",
                    axes=dict(
                        handedness="right",
                        axis_labels=["column", "row", "height"],
                        definition_source="configuration",
                    ),
                ),
                value_scale=0.002,
                value_offset=0,
                position_dtype="float64",
                validity=dict(invalid_raw_values=[0], minimum=None, maximum=None),
            ),
        ),
        "grid": dict(
            rows=31,
            columns=31,
            origin=[ox, oy],
            column_intervals=30,
            row_intervals=30,
            column_anchor=[ox + 30 * 199.81279701238532, oy - 30 * 2.8233428798117757],
            row_anchor=[ox + 30 * 2.2318913585810947, oy + 30 * 199.94468414776185],
            exclusions=[
                dict(first_row=10, last_row=22, first_column=10, last_column=22)
            ],
        ),
        "height": dict(
            core_radius=20,
            disk_radius=60,
            ring_inner=75,
            ring_outer=95,
            min_core=200,
            min_disk=1500,
            min_ring=1000,
            presence_quantile=0.99,
            height_quantile=0.995,
            presence_height=0.15,
            center_fraction=0.2,
            noise_floor_raw=1.0,
        ),
        "offset": dict(
            min_distance=0.025, min_scale=0.003, scale_multiplier=4.0, iterations=8
        ),
        "volume": dict(
            method="grid-nearest", max_support_distance=0.15,
            radius=70.0, height_threshold=0.05, edge_band=1.5
        ),
        "surface": dict(
            layer_distance=0.030,
            grid_pitch=0.5,
            min_cell_count=50,
            zone_accuracy=0.0001,
        ),
        "terminals": dict(
            lower_fraction=0.990, upper_fraction=0.999, max_iterations=20
        ),
        "profiles": dict(
            width=1.0,
            bin_length=0.5,
            bands=[
                dict(name=k, start=a, end=b)
                for k, a, b in [
                    ("S1", [-31.25, 0.0], [30.75, 0.0]),
                    ("S2", [0.0, -30.75], [0.0, 30.75]),
                    ("S3", [-31.25, -30.75], [30.75, 30.75]),
                    ("S4", [30.75, -30.75], [-31.25, 30.75]),
                ]
            ],
        ),
    }


def build_documents(*, settings=None, volume=False, full=False):
    """构造独立可导入的图和 App；默认只执行首批点位测量。"""
    p = recipe_parameters() if settings is None else settings
    if full:
        p = {**p, "height": {"retain_ring_support": True, **p["height"]}}
    volume = volume or full
    app_id = "bga-raster-sites" + ("-full" if full else "-integral" if volume else "")
    nodes, edges, groups, outputs, displays, bindings = [], [], [], [], [], []

    def node(key, kind, title, x, y, parameters):
        nodes.append(
            dict(
                node_id=key,
                node_type_id=kind,
                parameters=parameters,
                ui_state=dict(title=title, x=x, y=y, width=295),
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

    def group(key, title, members, x, y, width):
        groups.append(
            dict(
                group_id=key,
                name=title,
                member_node_ids=members,
                collapsed=False,
                rect=dict(x=x - 24, y=y - 55, width=width, height=555),
                color="#286995",
            )
        )

    for key, kind, title, x, y in [
        ("raster", "raster-to-cloud", "深度 TIFF 与标定", 300, 100),
        ("grid", "array-sites", "固定阵列与排除区", 710, 100),
        ("height", "local-protrusions", "局部板面、有无与高度", 1190, 100),
        ("offset", "array-offsets", "本板参考阵列与偏移", 1660, 100),
    ] + (
        [("volume", "local-height-integral", "表面高度积分估计", 1660, 760)]
        if volume
        else []
    ):
        node(key, "custom.metrology3d." + kind, title, x, y, {"settings": p[key]})
    input_members = ["raster", "grid"]
    if full:
        node("cpu-policy", CPU_CORE_POLICY_NODE, "整板执行 · 性能核", 300, 412,
             {"core_type": "performance"})
        input_members.append("cpu-policy")
    group("input", "输入与阵列示教", input_members, 300, 100, 760)
    group("local", "局部凸起测量", ["height"], 1190, 100, 355)
    edge("raster", "cloud", "grid", "cloud")
    edge("grid", "sites", "height", "sites")
    for key, title, y in [("offset", "有无、高度与偏移", 100)] + (
        [("volume", "表面积分体积（估计）", 760)] if volume else []
    ):
        edge("height", "sites", key, "sites")
        out = key + "-result"
        columns = (
            [
                ("id", "位置"),
                ("state", "观测"),
                ("reason", "原因"),
                ("H", "H / mm"),
                ("dx", "ΔX / mm"),
                ("dy", "ΔY / mm"),
                ("reference_center", "参与参考拟合"),
            ]
            if key == "offset"
            else [
                ("id", "位置"),
                ("estimate", "V 估计 / mm³"),
                ("reason", "原因"),
                ("evidence.interpolated_fraction", "代估面积占比"),
                ("evidence.max_gap", "最大缺测距离 / mm"),
                ("evidence.touches_window", "触窗"),
            ]
        )
        options = dict(
            title=title,
            display_mode="table",
            columns=[dict(key=k, label=label, path=k) for k, label in columns],
        )
        if key == "offset":
            options["path"] = "rows"
        node(out, "custom.amvar.ui.value-preview", title, 2070, y, options)
        group(key + "-group", title, [key, out], 1660, y, 760)
        edge(key, "summary", out, "value")
        outputs.append(
            dict(
                output_id=key,
                display_name=title,
                payload_type_id="response-body.v1",
                source_node_id=out,
                source_port="body",
            )
        )
        displays.append(
            dict(node_id=out, output_port="body", title=title, size="large")
        )
        bindings.append(
            dict(
                binding_id=key,
                direction="output",
                template_port_id=key,
                binding_kind="http-response",
            )
        )
    if full:
        for key, kind, title, source, port, x, y in [
            (
                "surface",
                "sampled-flatness",
                "裸板最小区域平面度",
                "offset",
                "aligned",
                2670,
                100,
            ),
            (
                "terminals",
                "terminal-coplanarity",
                "球端共面度与间隙",
                "surface",
                "surface",
                3600,
                760,
            ),
            (
                "profiles",
                "surface-sections",
                "裸板有限带截面",
                "surface",
                "surface",
                3600,
                100,
            ),
        ]:
            node(key, "custom.metrology3d." + kind, title, x, y, {"settings": p[key]})
            edge(source, port, key, "sites")
            out = key + "-result"
            node(out, "custom.amvar.ui.value-preview", title, x + 410, y, dict(title=title))
            edge(key, "summary", out, "value")
            group(key + "-group", title, [key, out], x, y, 760)
            outputs.append(
                dict(
                    output_id=key,
                    display_name=title,
                    payload_type_id="response-body.v1",
                    source_node_id=out,
                    source_port="body",
                )
            )
            displays.append(
                dict(node_id=out, output_port="body", title=title, size="large")
            )
            bindings.append(
                dict(
                    binding_id=key,
                    direction="output",
                    template_port_id=key,
                    binding_kind="http-response",
                )
            )
    graph = WorkflowGraphTemplate(
        template_id=app_id,
        template_version="1.0.0",
        display_name="固定装夹锡球 · "
        + (
            "整板测量"
            if full
            else "点位与积分体积"
            if volume
            else "有无、高度与阵列偏移"
        ),
        nodes=nodes,
        edges=edges,
        groups=groups,
        template_outputs=outputs,
        template_inputs=[
            dict(
                input_id="input",
                display_name="整板深度 TIFF",
                payload_type_id="file-ref.v1",
                target_node_id="raster",
                target_port="file",
                required=True,
            )
        ],
    )
    app = FlowApplication(
        application_id=app_id,
        display_name=graph.display_name,
        template_ref=dict(
            template_id=app_id,
            template_version="1.0.0",
            source_uri=app_id + ".workflow.json",
        ),
        bindings=[
            dict(
                binding_id="cloud",
                direction="input",
                binding_kind="api-request",
                template_port_id="input",
                metadata=dict(display_name="整板深度 TIFF"),
                config=dict(
                    allowed_media_types=["image/tiff", "application/octet-stream"],
                    max_file_bytes=10**9,
                ),
            ),
            *bindings,
        ],
        metadata=dict(
            project_id="project-1",
            app_mode=dict(
                format_id="amvision.workflow-app-mode.v2",
                title=graph.display_name,
                displays=displays,
            ),
        ),
    )
    return graph, app


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--volume", action="store_true")
    parser.add_argument("--full", action="store_true")
    parser.add_argument("--replace", action="store_true", help="重新生成指定的配方文件")
    args = parser.parse_args()
    graph, app = build_documents(volume=args.volume, full=args.full)
    with args.output.open("w" if args.replace else "x", encoding="utf-8") as stream:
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
