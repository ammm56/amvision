"""从已安装的 Node SDK 生成可独立构建的 Vue 控件示例。"""

import argparse
from pathlib import Path
from shutil import copyfile


def scaffold(destination: Path) -> None:
    """把示例及公开类型复制到一个新目录，不覆盖作者已有工程。"""
    source = Path(__file__).parent
    destination.mkdir(parents=True, exist_ok=False)
    for name in ("package.json", "package_ui.py", "README.md"):
        copyfile(source / name, destination / name)
    copyfile(source.parent / "vue_workbench" / "build.mjs", destination / "build.mjs")
    copyfile(source.parents[1] / "workbench.d.ts", destination / "workbench.d.ts")
    for name in ("index.ts", "Meter.vue"):
        text = (source / name).read_text("utf-8").replace("'../../workbench'", "'./workbench'")
        (destination / name).write_text(text, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path, help="新工程目录")
    scaffold(parser.parse_args().destination)
