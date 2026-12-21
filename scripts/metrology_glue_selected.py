"""胶条选位配方参数；计算和显示全部使用已公开的通用节点。"""

from amvar_node_sdk.cloud.contracts.boundary3d import ExtractBoundaryParameters
from amvar_node_sdk.cloud.contracts.measurement3d_parameters import MeasureStepParameters
from scripts.metrology_glue_candidate import FRAME, IDENTITY, OBJECTS, policy, roi


def selected_layout(names):
    """按胶条和检测任务编排；位置与名称仅属于画布，不进入算法参数。"""
    views, groups = {}, []

    def group(key, title, color, members):
        # 边框包含节点的端口、参数区和组标题；尺寸计算节点位于其两个选边节点右侧。
        for node_id, caption, x, y, width, _ in members:
            views[node_id] = dict(title=caption, x=x, y=y, width=width)
        left = min(m[2] for m in members) - 32
        top = min(m[3] for m in members) - 64
        groups.append(
            dict(
                group_id=key,
                name=title,
                color=color,
                collapsed=False,
                member_node_ids=[m[0] for m in members],
                rect=dict(
                    x=left,
                    y=top,
                    width=max(m[2] + m[4] for m in members) + 32 - left,
                    height=max(m[3] + m[5] for m in members) + 32 - top,
                ),
            )
        )

    columns = min(2, len(names))
    pitch = 2490
    last_row = (len(names) - 1) // columns
    trunk_y = (last_row * pitch) // 2 + 1020
    group(
        "input",
        "共用输入 · 深度 TIFF",
        "#297A70",
        [
            ("raster", "读取 TIFF 与标定", 380, trunk_y, 300, 510),
            ("filter", "筛选有效点", 820, trunk_y, 290, 510),
        ],
    )
    for i, name in enumerate(names):
        row, column = divmod(i, columns)
        y = row * pitch

        def member(role, caption, x, dy, height):
            return (
                f"{name}-{role}",
                f"{name} · {caption}",
                column * 1730 + x,
                y + dy,
                320,
                height,
            )

        group(
            f"{name}-x",
            f"{name} · 左右选位测宽",
            "#286995",
            [
                member("left", "左边选位", 1340, 80, 410),
                member("right", "右边选位", 1340, 510, 410),
                member("width", "X 向宽度：右减左", 1880, 295, 445),
            ],
        )
        group(
            f"{name}-z",
            f"{name} · 纸面基准测厚",
            "#795C92",
            [
                member("thickness", "双侧纸面与厚度核心", 1340, 1040, 405),
            ],
        )
        group(
            f"{name}-y",
            f"{name} · 首尾选位测长",
            "#98713B",
            [
                member("head", "首边选位", 1340, 1570, 410),
                member("tail", "尾边选位", 1340, 2000, 410),
                member("length", "Y 向长度：尾减首", 1880, 1785, 445),
            ],
        )
        group(
            f"{name}-out",
            f"{name} · 结果与实测证据",
            "#39776B",
            [
                member("preview", "厚度、宽度、长度", 2450, 1040, 820),
            ],
        )
    positions = dict(
        entry=dict(x=0, y=trunk_y),
        result=dict(x=2970 + (columns - 1) * 1730, y=trunk_y),
    )
    return views, groups, positions


def edge_settings(item, search, height):
    """只在搜索框内构面，要求唯一实测开段；大目标框不二次裁短截线。"""
    return ExtractBoundaryParameters.model_validate(
        dict(
            feature_id=item,
            region=search,
            evaluation=dict(
                frame_id=FRAME, length_unit="mm", origin=[0, 0, 0], rotation=IDENTITY
            ),
            method=dict(
                kind="section",
                origin=[0, 0, height],
                normal=[0, 0, 1],
                numeric_tolerance=1e-7,
            ),
            # 本样本 0.01 方格，只允许相邻像素和单位格对角线，不能跨过缺测行列。
            surface=dict(
                alpha_radius=0.05,
                max_edge_length=0.01415,
                max_normal_step=3,
                min_projected_area=1e-8,
            ),
            targets=[
                dict(
                    segment_id=item,
                    region=roi("sensor", 0, 90, 0, 199.5),
                    closed=False,
                    role="open",
                )
            ],
            quality_policy=policy(
                item,
                [
                    dict(item_id="support_count", unit="1", lower=4),
                    dict(item_id="length", unit="mm", lower=1),
                ],
            ),
        )
    )


def span_settings(item, direction):
    """沿给定坐标轴比较两个实测段的中位位置，不把站位错开计入距离。"""
    return MeasureStepParameters.model_validate(
        dict(
            item_id=item,
            frame_id=FRAME,
            length_unit="mm",
            mode=dict(
                kind="roi-statistic",
                origin=[0, 0, 0],
                direction=direction,
                statistic=dict(kind="median"),
                quality_policy=policy(
                    item,
                    [
                        rule
                        for side in ("reference", "target")
                        for rule in (
                            dict(item_id=f"{side}_count", unit="1", lower=4),
                            dict(item_id=f"{side}_std", unit="mm", upper=0.1),
                        )
                    ],
                ),
            ),
        )
    )


def selected_edges(name):
    """候选站位和绝对截面高度是本工件参数，不作为厂家标定或自动半高。"""
    left, right, *_ = OBJECTS[name]
    center = (left + right) / 2
    # 内侧搜索框止于两胶条间隔附近；截面歧义或缺测明确无效。
    head_z, tail_z = {
        "J1": (3.1, 3.25),
        "J2": (3.1, 3.25),
        "J3": (2.85, 3.15),
        "J4": (2.65, 2.95),
    }[name]
    # J3 在此纵向站位有连续的纸面到胶条上升沿；沿用原横向范围及截面。
    left_station = (76.50, 77.78) if name == "J3" else (74, 76)
    for side, bounds, height in (
        (
            "left",
            ({"J2": 28.41, "J4": 69.15}.get(name, left - 1), left + 1, *left_station),
            1.85,
        ),
        (
            "right",
            (right - 1, {"J1": 28.50, "J3": 69.03}.get(name, right + 1), 89, 91),
            1.85,
        ),
        ("head", (center - 2, center, 8.5, 11), head_z),
        ("tail", (center, center + 2, 172.5, 176), tail_z),
    ):
        item = f"{name}-{side}"
        yield side, edge_settings(item, roi(item, *bounds), height)
