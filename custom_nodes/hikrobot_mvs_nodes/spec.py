"""目录与运行时共用的节点、参数和端口白名单。"""

from dataclasses import dataclass

PREFIX = "custom.hikrobot.mvs-"
SESSION = "hikrobot-mvs-session.v1"
PIXELS = (
    "Mono8",
    "Mono10",
    "Mono12",
    "Mono16",
    "RGB8Packed",
    "BGR8Packed",
    "RGBA8Packed",
    "BGRA8Packed",
    *(
        f"Bayer{pattern}{depth}"
        for depth in (8, 10, 12)
        for pattern in ("RG", "GR", "GB", "BG")
    ),
)
# 相机 XML 可能使用较新的 PFNC 符号，写入时保持相机提供的拼写。
PIXEL_ALIASES = {p.removesuffix("Packed"): p for p in PIXELS if p.endswith("Packed")}
ROI_KEYS = ("width", "height", "offset_x", "offset_y")


def schema(properties: dict, *required: str) -> dict:
    """生成只接受已声明字段的参数对象，required 为必填字段。"""
    return {
        "type": "object",
        "properties": properties,
        "required": list(required),
        "additionalProperties": False,
    }


def choice(title: str, *options: str) -> dict:
    """生成枚举字段，第一项为默认值。"""
    return {
        "title": title,
        "type": "string",
        "enum": list(options),
        "default": options[0],
    }


@dataclass(frozen=True)
class NodeSpec:
    """描述分类、名称、说明、输入输出端口和配置约束。"""

    group: str
    title: str
    description: str
    inputs: tuple[str, ...]
    outputs: tuple[str, ...]
    parameters: dict


TRANSPORT = choice("设备接口", "all", "gige", "usb3")
# 缺省按 Run 释放。会话拍摄继承上游，不能由编辑器补写默认值。
CONNECTION = {
    "connection_scope": {
        "title": "连接方式",
        "type": "string",
        "enum": ["run", "runtime"],
    },
    "preconnect_on_start": {"title": "启动时预连接", "type": "boolean"},
}
DEVICE = {
    "serial_number": {
        "title": "序列号",
        "type": "string",
        "minLength": 1,
        "maxLength": 128,
        "pattern": r"^\S+$",
    },
    "expected_model": {
        "title": "预期型号",
        "type": "string",
        "minLength": 1,
        "maxLength": 128,
    },
    "transport": TRANSPORT,
}


def numeric(title: str, *, integer=False) -> dict:
    """声明非负参数，精确范围和步进取自设备。"""
    return {"title": title, "type": "integer" if integer else "number", "minimum": 0}


LINES = tuple(f"Line{i}" for i in range(8))
AUTO_MODES = ("keep", "manual", "once", "continuous")
WHITE = {
    "white_balance_mode": choice("白平衡", *AUTO_MODES),
    **{
        f"balance_{k}": numeric(f"{label}比值")
        for k, label in (("red", "红"), ("green", "绿"), ("blue", "蓝"))
    },
}
QUALITY = {
    "gamma_enabled": {"type": "boolean", "title": "启用 Gamma"},
    "gamma_selector": {
        "type": "string",
        "title": "Gamma 曲线",
        "enum": ["User", "sRGB"],
    },
    "gamma": numeric("Gamma"),
    "black_level_enabled": {"type": "boolean", "title": "启用黑电平"},
    "black_level": numeric("黑电平"),
}
STROBE = {
    "strobe_line": {"type": "string", "title": "频闪输出线", "enum": list(LINES)},
    "strobe_enabled": {"type": "boolean", "title": "启用频闪输出"},
    "strobe_duration_us": numeric("频闪时长 (μs)", integer=True),
    "strobe_delay_us": numeric("频闪延迟 (μs)", integer=True),
    "strobe_pre_delay_us": numeric("频闪预延迟 (μs)", integer=True),
    "strobe_invert": {"type": "boolean", "title": "反转输出电平"},
}
IO_INPUT = {
    "trigger_source": choice("触发源", "software", "hardware"),
    "trigger_line": {"type": "string", "title": "外部输入线", "enum": list(LINES)},
    "trigger_activation": {
        "type": "string",
        "title": "触发边沿",
        "enum": ["RisingEdge", "FallingEdge"],
    },
    "line_debouncer_us": numeric("输入去抖 (μs)", integer=True),
}
EXPOSURE = {
    "exposure_mode": choice("曝光控制", *AUTO_MODES),
    "exposure_us": {"title": "曝光时间 (μs)", "type": "number", "exclusiveMinimum": 0},
    "gain_mode": choice("增益控制", *AUTO_MODES),
    "gain_db": {"title": "增益 (dB)", "type": "number"},
    "auto_exposure_min_us": numeric("自动曝光下限 (μs)"),
    "auto_exposure_max_us": numeric("自动曝光上限 (μs)"),
    "auto_gain_min_db": {"type": "number", "title": "自动增益下限 (dB)"},
    "auto_gain_max_db": {"type": "number", "title": "自动增益上限 (dB)"},
}
ROI = {
    "roi_mode": choice("采集区域", "keep", "rect", "full"),
    **{
        key: {
            "type": "integer",
            "title": name,
            "minimum": 0 if key.startswith("offset") else 1,
        }
        for key, name in zip(
            ROI_KEYS, ("宽度", "高度", "水平偏移", "垂直偏移"), strict=True
        )
    },
}
FORMAT = {
    "pixel_format": {
        "title": "像素格式",
        "type": "string",
        "enum": [*PIXELS, *PIXEL_ALIASES],
    },
    "reverse_x": {"title": "水平翻转", "type": "boolean"},
    "reverse_y": {"title": "垂直翻转", "type": "boolean"},
}
TRIGGER = {
    **IO_INPUT,
    "trigger_selector": choice("触发选择器", "FrameStart"),
    "trigger_delay_us": {"type": "number", "minimum": 0, "title": "触发延迟 (μs)"},
    "trigger_cache": {
        "type": "boolean",
        "enum": [False],
        "title": "触发缓存（仅允许关闭）",
    },
    "frame_rate_enabled": {"type": "boolean", "title": "限制采集帧率"},
    "frame_rate_fps": {
        "type": "number",
        "exclusiveMinimum": 0,
        "title": "采集帧率 (fps)",
    },
}
IMAGE = {
    "pixel_format": FORMAT["pixel_format"],
    "output_format": choice("图像输出格式", "auto", "gray8", "bgr24", "bgra32"),
}
SHOT = {
    **IMAGE,
    "device_mode": choice("设备模式", "standalone", "session"),
    **DEVICE,
    **CONNECTION,
    **EXPOSURE,
    **ROI,
    "overrides": {"title": "单拍覆盖", **schema({**EXPOSURE, **ROI})},
    **WHITE,
    **QUALITY,
    **STROBE,
    **IO_INPUT,
    "trigger_source": choice("触发源", "inherit", "software", "hardware"),
    "capture_mode": choice("采集方式", "trigger_and_wait"),
    "shot_key": {
        "type": "string",
        "minLength": 1,
        "maxLength": 128,
        "title": "拍摄步骤",
    },
    "ready_mode": choice("光源放行条件", "none", "matched", "confirmed"),
    "settle_ms": {
        "type": "integer",
        "minimum": 0,
        "maximum": 25000,
        "default": 0,
        "title": "稳定等待 (ms)",
    },
    "frame_timeout_ms": {
        "type": "integer",
        "minimum": 1,
        "maximum": 30000,
        "default": 2000,
        "title": "单帧超时 (ms)",
    },
}
QUERY = schema(
    {
        "groups": {
            "type": "array",
            "uniqueItems": True,
            "items": {
                "type": "string",
                "enum": [
                    "exposure",
                    "roi",
                    "format",
                    "trigger",
                    "white_balance",
                    "quality",
                    "io",
                ],
            },
        },
        "fields": {
            "type": "array",
            "uniqueItems": True,
            "items": {"type": "string", "minLength": 1},
        },
    }
)
CHAIN = ("session", "summary")
NODE_SPECS = {
    "diagnose": NodeSpec(
        "diagnostics",
        "MVS 环境诊断",
        "检查运行库和 Python 绑定，不打开相机。",
        (),
        ("summary",),
        schema({}),
    ),
    "enumerate": NodeSpec(
        "diagnostics",
        "枚举海康相机",
        "列出 GigE 和 USB3 相机。",
        (),
        ("devices", "summary"),
        schema({"transport": TRANSPORT}),
    ),
    "preview-stream": NodeSpec(
        "diagnostics",
        "海康实时预览（仅调试）",
        "工作台预览中按软件触发或外部边沿取图，支持在线调参。正式运行拒绝打开设备。",
        (),
        ("summary",),
        schema(
            {
                **DEVICE,
                **EXPOSURE,
                **ROI,
                **IMAGE,
                **WHITE,
                **QUALITY,
                **STROBE,
                **TRIGGER,
                "interactive": {
                    "title": "交互调试",
                    "type": "boolean",
                    "default": False,
                },
                "frame_timeout_ms": SHOT["frame_timeout_ms"],
                "interval_ms": {
                    "type": "integer",
                    "title": "预览间隔 (ms)",
                    "minimum": 100,
                    "maximum": 1000,
                    "default": 200,
                },
                "frame_limit": {
                    "type": "integer",
                    "title": "最多帧数",
                    "minimum": 1,
                    "maximum": 200,
                    "default": 100,
                },
            },
            "serial_number",
        ),
    ),
    "open-device": NodeSpec(
        "session",
        "打开海康相机",
        "按序列号独占打开或复用正式运行实例的设备，创建本次工作流的会话。",
        ("request?",),
        CHAIN,
        schema({**DEVICE, **CONNECTION}, "serial_number"),
    ),
    "inspect-features": NodeSpec(
        "settings",
        "查询相机能力",
        "读取特性访问权限、当前值和约束。",
        ("session",),
        ("session", "features"),
        QUERY,
    ),
    "read-settings": NodeSpec(
        "settings",
        "读取相机参数",
        "读取指定分组或 MVS 字段名。",
        ("session",),
        ("session", "settings"),
        QUERY,
    ),
    "set-exposure-gain": NodeSpec(
        "settings",
        "设置曝光和增益",
        "手动、单次自动或连续自动调节曝光和增益，支持自动范围及手动曝光输入。",
        ("session", "exposure_input?"),
        CHAIN,
        schema(EXPOSURE),
    ),
    "set-roi": NodeSpec(
        "settings",
        "设置拍摄 ROI",
        "按设备步进设置全幅或单矩形窗口。",
        ("session",),
        CHAIN,
        schema(ROI),
    ),
    "set-image-format": NodeSpec(
        "settings",
        "设置图像格式",
        "设置可转换的像素格式和翻转。",
        ("session",),
        CHAIN,
        schema(FORMAT),
    ),
    "set-white-balance": NodeSpec(
        "settings",
        "设置白平衡",
        "设置自动白平衡或按颜色通道写入手动比值。",
        ("session",),
        CHAIN,
        schema(WHITE),
    ),
    "set-image-quality": NodeSpec(
        "settings",
        "设置 Gamma 和黑电平",
        "设置 Gamma 曲线、Gamma 值及黑电平。",
        ("session",),
        CHAIN,
        schema(QUALITY),
    ),
    "set-strobe": NodeSpec(
        "settings",
        "设置频闪输出",
        "配置指定输出线的曝光同步频闪，不发送触发命令。",
        ("session",),
        CHAIN,
        schema(STROBE, "strobe_line", "strobe_enabled"),
    ),
    "set-trigger": NodeSpec(
        "settings",
        "设置采集与触发",
        "设置软件或外部边沿触发、去抖、延迟及帧率限制，不发令。",
        ("session",),
        CHAIN,
        schema(TRIGGER),
    ),
    "capture-frame": NodeSpec(
        "acquisition",
        "触发并采集",
        "独立取图或接入会话。软件发令或等待外部边沿，本拍设置在采集后恢复。",
        ("session?", "request?", "ready?"),
        ("image", "summary", "session?"),
        schema(SHOT),
    ),
    "close-device": NodeSpec(
        "session",
        "关闭海康相机",
        "恢复本次改动并结束会话。常连接由正式运行实例保留到停止。",
        ("session",),
        ("summary",),
        schema({}),
    ),
}
