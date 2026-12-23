"""backend-service Python launcher。"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path


LAUNCHERS_ROOT = Path(__file__).resolve().parents[1]
if str(LAUNCHERS_ROOT) not in sys.path:
    sys.path.insert(0, str(LAUNCHERS_ROOT))

from common import (  # noqa: E402
    WINDOWS_SYSTEM_CONFIGURATION_REQUIRED_EXIT_CODE,
    ensure_windows_long_paths_enabled,
    resolve_app_root,
    run_python_module,
)


RELOAD_SOURCE_DIRECTORIES = ("backend", "custom_nodes")
"""开发热重载允许观察的服务源码目录。"""


def build_argument_parser() -> argparse.ArgumentParser:
    """构造 backend-service launcher 参数解析器。"""

    parser = argparse.ArgumentParser(description="amvision backend-service launcher")
    parser.add_argument("--app-root", help="应用根目录；未传入时按 launcher 相对位置自动解析")
    parser.add_argument("--python-executable", help="用于启动 backend-service 的 Python 解释器路径")
    parser.add_argument("--host", default="0.0.0.0", help="uvicorn 监听地址")
    parser.add_argument("--port", type=int, default=5600, help="uvicorn 监听端口")
    parser.add_argument("--log-level", default="info", help="uvicorn 日志级别")
    parser.add_argument("--reload", action="store_true", help="是否启用 uvicorn reload")
    parser.add_argument(
        "extra_args",
        nargs=argparse.REMAINDER,
        help="附加传给 uvicorn 的参数；如需显式传递 --，请放在命令末尾",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """执行 backend-service launcher 主入口。"""

    parser = build_argument_parser()
    args = parser.parse_args(argv)
    app_root = resolve_app_root(script_file=Path(__file__), explicit_app_root=args.app_root)
    if not ensure_windows_long_paths_enabled(
        app_root=app_root,
        python_executable=args.python_executable,
    ):
        return WINDOWS_SYSTEM_CONFIGURATION_REQUIRED_EXIT_CODE
    extra_args = args.extra_args[1:] if args.extra_args[:1] == ["--"] else args.extra_args
    # 工业实时通信统一禁用压缩，显式开启属于无效启动配置。
    normalized_args = []
    index = 0
    while index < len(extra_args):
        value = extra_args[index]
        if value == "--ws-per-message-deflate" or value.startswith("--ws-per-message-deflate="):
            if "=" in value:
                enabled = value.split("=", 1)[1]
            else:
                index += 1
                enabled = extra_args[index] if index < len(extra_args) else ""
            if enabled.lower() not in {"false", "0", "no", "off"}:
                parser.error("WebSocket permessage-deflate 已禁用；不支持开启压缩")
        else:
            normalized_args.append(value)
        index += 1
    extra_args = normalized_args
    # 附加参数中的 --reload 也必须走同一个入口，不能绕过 Windows socket 生命周期修复。
    reload_enabled = args.reload or "--reload" in extra_args
    extra_args = [value for value in extra_args if value != "--reload"]
    module_args = [
        "backend.service.api.app:app",
        "--host",
        args.host,
        "--port",
        str(args.port),
        "--log-level",
        args.log_level,
    ]
    # 原始大图/JPEG 已有自己的编码；DEFLATE 会增加本地预览的 CPU 和传输延迟。
    # 仅影响 HTTP 服务的 WebSocket 扩展协商，不改变 Runtime/Trigger IPC。
    module_args.extend(["--ws-per-message-deflate", "false"])
    # 固定使用具备发送背压的 wsproto；不让 auto 选中存在并发 drain 断言的 legacy 实现。
    if not any(value == "--ws" or value.startswith("--ws=") for value in extra_args):
        module_args.extend(["--ws", "wsproto"])
    if sys.platform == "win32" and not any(
        value == "--loop" or value.startswith("--loop=") for value in extra_args
    ):
        module_args.extend(
            ["--loop", "backend.service.infrastructure.http.windows_event_loop:create_loop"]
        )
    if reload_enabled:
        module_args.append("--reload")
        for source_directory in RELOAD_SOURCE_DIRECTORIES:
            module_args.extend(
                ("--reload-dir", str((app_root / source_directory).resolve()))
            )
    module_args.extend(extra_args)
    # 仅对受管服务启用。启动前必须完成路由注册与基础数据初始化两项检查。
    os.environ["AMVISION_OVERLAP_ROUTES"] = "1"
    # 只在源码开发热重载时接受同版本重建，发行启动覆盖继承的开发设置。
    development = reload_enabled and not (app_root / "manifests/release-profiles").is_dir()
    os.environ["AMVISION_DEV_NODE_REBUILD"] = "1" if development else "0"
    return run_python_module(
        app_root=app_root,
        module_name=(
            "backend.service.infrastructure.http.reload_server"
            if sys.platform == "win32" and reload_enabled else "uvicorn"
        ),
        module_args=module_args,
        python_executable=args.python_executable,
    )


if __name__ == "__main__":
    raise SystemExit(main())
