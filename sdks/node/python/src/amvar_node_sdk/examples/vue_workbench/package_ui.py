"""用 amvar 节点 SDK 将编译目录中的入口及样式打包为独立界面 ZIP。"""

import argparse
import json
from pathlib import Path

from amvar_node_sdk.examples.workbench import PACK, PUBLISHER, backend
from amvar_node_sdk.packaging import backend_digest, build_ui


def package(directory: Path, destination: Path) -> Path:
    """读取 directory 下的构建结果，将仅界面的 ZIP 写入 destination。"""
    project = json.loads(Path(__file__).with_name("package.json").read_text("utf-8"))
    version = project["version"]
    release = f"station-vue-{version}"
    backend_version = "1.0.0"
    return build_ui(
        destination / f"{release}.zip",
        publisher=PUBLISHER,
        release=release,
        extension={
            "format_id": "amvision.node-pack-ui.v1",
            "id": PACK,
            "version": version,
            "workbenchApi": ">=1,<2",
            "backend": {
                "versionRange": f"=={backend_version}",
                "match": "content",
                "contentSha256": [backend_digest(*backend(backend_version))],
            },
            "pages": [
                {
                    "id": "vue-gauge",
                    "title": "量规试算",
                    "group": "工位工具",
                    "exportId": "gauge",
                }
            ],
        },
        entry=(directory / "index.mjs").read_bytes(),
        style=(directory / "style.css").read_bytes(),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="Vite 输出目录")
    parser.add_argument("destination", type=Path, help="界面 ZIP 输出目录")
    args = parser.parse_args()
    print(package(args.directory, args.destination))
