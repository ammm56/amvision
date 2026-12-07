"""核对当前标注设计资产并生成离线总览，不保存旧稿或编辑图片。"""

from __future__ import annotations

import hashlib
import html
import json
import struct
import argparse
import shutil
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DESIGN = ROOT / "docs/design/frontend"
OUTPUT = DESIGN / "generated/标注"


def register_current(scene_id: str, theme: str, source: Path) -> None:
    """用检查后的图片替换当前同场景资产，不另存旧稿或生成历史。"""
    manifest_path = OUTPUT / "生成清单.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    item = next(i for i in manifest["items"] if i["scene_id"] == scene_id and i["theme"] == theme)
    target = (OUTPUT / item["path"]).resolve()
    if target.parent != OUTPUT.resolve():
        raise ValueError("目标必须位于当前设计目录")
    payload = source.read_bytes()
    if payload[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("只接受PNG")
    from PIL import Image
    with Image.open(source) as picture:
        picture.verify()
    shutil.copyfile(source, target)
    item.update(actual_pixels=list(struct.unpack(">II", payload[16:24])), sha256=hashlib.sha256(payload).hexdigest(), bytes=len(payload), actual_model=None, style_review_date="2026-12-03", review="已按现有实现重绘，待本轮逐图检查")
    manifest["date"] = "2026-12-03"
    manifest["status"] = "正在对照现有实现统一样式与简化说明"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"当前资产已替换：{scene_id} {theme}")


def main() -> None:
    """验证当前清单、亮暗配对、PNG、提示词及摘要，再更新离线总览。"""
    manifest = json.loads((OUTPUT / "生成清单.json").read_text(encoding="utf-8-sig"))
    items = manifest["items"]
    assert len(items) == 76
    assert "history" not in manifest
    pairs = Counter((item["scene_id"], item["theme"]) for item in items)
    scenes = sorted({item["scene_id"] for item in items})
    assert len(scenes) == 38 and "23" not in scenes
    for scene in scenes:
        assert pairs[scene, "亮色"] == pairs[scene, "暗色"] == 1
    total_bytes = 0
    for item in items:
        path = OUTPUT / item["path"]
        assert path.resolve().parent == OUTPUT.resolve()
        payload = path.read_bytes()
        assert payload[:8] == b"\x89PNG\r\n\x1a\n"
        assert list(struct.unpack(">II", payload[16:24])) == item["actual_pixels"]
        assert hashlib.sha256(payload).hexdigest() == item["sha256"]
        assert len(payload) == item["bytes"]
        assert item["actual_model"] is None
        assert (OUTPUT / item["prompt"]).is_file()
        assert not {"actual_request", "source_path", "references", "history"} & item.keys()
        total_bytes += len(payload)
    assert {p.name for p in OUTPUT.glob("*.png")} == {i["path"] for i in items}
    # 仅解码校验，不对图片进行缩放、修改或重新保存。
    from PIL import Image

    for item in items:
        with Image.open(OUTPUT / item["path"]) as picture:
            picture.verify()
    escape = html.escape
    sections = []
    for scene in scenes:
        pair = [i for i in items if i["scene_id"] == scene]
        cards = []
        for item in pair:
            cards.append(
                f'<article><a href="{escape(item["path"])}"><img loading="lazy" '
                f'src="{escape(item["path"])}" alt="{escape(item["name"])}"></a>'
                f'<h3>{escape(item["theme"])}</h3><details><summary>核对说明</summary>'
                f'<p>{escape(item["review"])}</p><p>{escape(item["implementation_note"])}</p></details><p>'
                f'{item["actual_pixels"][0]} × {item["actual_pixels"][1]} px · '
                f'<a href="{escape(item["prompt"])}">当前设计提示词</a></p></article>'
            )
        sections.append(f'<section id="{scene}"><h2>{scene} {escape(pair[0]["scene_name"])}</h2><div class="pair">{"".join(cards)}</div></section>')
    page = '''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>AMVAR Vision 标注设计</title><style>body{margin:0;background:#f6f7f9;color:#202020;font-family:system-ui,"Microsoft YaHei",sans-serif}header,main{padding:24px 32px;max-width:1800px;margin:auto}header{border-bottom:1px solid #d4d8de}h1{font-size:26px}h2{font-size:21px}.pair{display:grid;grid-template-columns:1fr 1fr;gap:20px}article{background:white;border:1px solid #d4d8de;border-radius:6px;overflow:hidden}article p,article h3{margin:12px}p{line-height:1.65}img{display:block;width:100%}a{color:#006b49}a:focus-visible{outline:3px solid #006b49;outline-offset:3px}section{margin-bottom:32px}nav{display:flex;gap:12px;flex-wrap:wrap}@media(max-width:1000px){.pair{grid-template-columns:1fr}header,main{padding:16px}}</style></head><body><header><h1>AMVAR Vision · 当前标注设计</h1><p>38 个场景 · 76 张亮暗配对图。70 张本轮重绘，6 张沿用当前有效设计。仅保留当前资产，无旧稿与生成历史。</p><p>训练模型使用现有部署；本地扩展通过 Workflow Node App 调用，由用户在应用页手动启停。标注采用版本管理。</p><p>已逐图静态检查；组件细节见各图说明。尚未完成 Vue 交互验收。内置图片工具的实际模型不可核实（actual_model: null）。</p><nav><a href="生成清单.json">当前清单</a><a href="资产核对.json">文件核对</a><a href="../../annotation-design-review.md">核对结论</a><a href="../../annotation-pages-design.md">功能规格</a></nav></header><main>'''
    page = page.replace("仅保留当前资产，无旧稿与生成历史。", "本入口只展示当前资产。部分旧文件删除受自动审批阻止，详见核对结论。")
    page = page.replace("70 张本轮重绘，6 张沿用当前有效设计。", f'{manifest["regenerated_images"]} 张本轮重绘，{manifest["retained_current_images"]} 张沿用。')
    page += "".join(sections) + "</main></body></html>"
    (OUTPUT / "设计总览.html").write_text(page, encoding="utf-8")
    result = {"status": "passed", "images": len(items), "scene_pairs": len(scenes), "bytes": total_bytes, "png_decode": "passed", "hashes": "passed", "prompt_links": "passed", "catalog_history_retained": False, "old_file_cleanup_complete": False, "cleanup_note": "旧文件删除受自动审批阻止，详见核对结论", "interaction_tested": False}
    result["gallery_browser_review"] = manifest.get("gallery_browser_review", {"status": "not_tested"})
    (OUTPUT / "资产核对.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="维护当前标注图稿")
    parser.add_argument("--scene")
    parser.add_argument("--theme", choices=["亮色", "暗色"])
    parser.add_argument("--source", type=Path)
    args = parser.parse_args()
    if args.scene and args.theme and args.source:
        register_current(args.scene, args.theme, args.source)
    else:
        main()
