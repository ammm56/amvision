"""登记 Workflow 标注与版本设计图并生成离线清单，不修改图片像素。"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import shutil
import struct
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DESIGN = ROOT / 'docs/design/frontend'
OUTPUT = DESIGN / 'generated/统一部署修订'
REQUESTS = DESIGN / 'prompts/统一部署修订请求'


def read_json(path: Path) -> dict:
    """读取 UTF-8 JSON 文件。"""
    return json.loads(path.read_text(encoding='utf-8-sig'))


def register(name: str, source: Path, review: str) -> None:
    """复制指定工具输出，登记尺寸、摘要和原始请求；不覆盖已有不同内容。"""
    if Path(name).name != name or '/' in name or '\\' in name:
        raise ValueError('名称必须是单一文件名')
    catalog = read_json(REQUESTS / '场景清单.json')
    if name.split('-')[0] not in {scene['id'] for scene in catalog['scenes']}:
        raise ValueError('场景不在当前矩阵中，不能重新发布已撤销的部署图')
    request_path = REQUESTS / f'{name}.request.json'
    request = read_json(request_path)
    payload = source.read_bytes()
    if payload[:8] != b'\x89PNG\r\n\x1a\n':
        raise ValueError('只登记 PNG 输出')
    pixels = list(struct.unpack('>II', payload[16:24]))
    OUTPUT.mkdir(parents=True, exist_ok=True)
    target = OUTPUT / f'{name}.png'
    if target.exists() and target.read_bytes() != payload:
        raise ValueError('已有不同输出，请使用修订文件名')
    if source.resolve() != target.resolve():
        shutil.copy2(source, target)
    # 提示词保存为工具实际收到的字符串，不保留补丁工具附加的换行。
    (REQUESTS / f'{name}.txt').write_text(request['prompt'], encoding='utf-8')
    manifest_path = OUTPUT / '生成清单.json'
    manifest = read_json(manifest_path) if manifest_path.exists() else {
        'date': '2026-12-02', 'planned_scenes': 27, 'planned_images': 54,
        'status': '生成与复核进行中，不代表产品已实现', 'items': [], 'history': [],
    }
    theme = '暗色' if '-暗色' in name else '亮色'
    item = {
        'scene_id': name.split('-')[0], 'name': name, 'theme': theme,
        'path': target.name, 'actual_pixels': pixels, 'target_viewport': [1920, 1080],
        'sha256': hashlib.sha256(payload).hexdigest(), 'bytes': len(payload),
        'tool': 'image_gen.imagegen', 'actual_model': None,
        'model_note': '用户授权内置工具，实际模型无法核实',
        'source_path': str(source.resolve()),
        'prompt': f'../../prompts/统一部署修订请求/{name}.txt',
        'actual_request': f'../../prompts/统一部署修订请求/{name}.request.json',
        'references': request.get('referenced_image_paths', []),
        'review': review, 'product_screenshot': False,
    }
    matches = [x for x in manifest['items'] if x['scene_id'] == item['scene_id'] and x['theme'] == theme]
    for old in matches:
        manifest['items'].remove(old)
        if old['path'] != item['path']:
            manifest['history'].append(old)
    manifest['items'].append(item)
    manifest['items'].sort(key=lambda x: (x['scene_id'], x['theme'] == '暗色'))
    manifest['images'] = len(manifest['items'])
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    render(manifest)
    print(f"登记 {name}: {pixels}, 当前 {manifest['images']}/{manifest['planned_images']}")


def render(manifest: dict) -> None:
    """生成含待生成场景的离线总览，数量来自清单。"""
    catalog = read_json(REQUESTS / '场景清单.json')
    sections = []
    for scene in catalog['scenes']:
        cards = []
        for theme in ['亮色', '暗色']:
            item = next((x for x in manifest['items'] if x['scene_id'] == scene['id'] and x['theme'] == theme), None)
            if item is None:
                cards.append(f'<article><h3>{theme}</h3><p>待生成</p></article>')
                continue
            escape = html.escape
            cards.append(f'''<article><a href="{escape(item['path'])}"><img loading="lazy" src="{escape(item['path'])}" alt="{escape(item['name'])}"></a><h3>{theme}</h3><p>{escape(item.get('revision_review_status', item['review']))}</p><p>{item['actual_pixels'][0]} × {item['actual_pixels'][1]} px · <a href="{escape(item['prompt'])}">实际提示词</a> · <a href="{escape(item['actual_request'])}">请求</a></p></article>''')
        sections.append(f"<section><h2>{html.escape(scene['id'] + ' ' + scene['name'])}</h2><div class='pair'>{''.join(cards)}</div></section>")
    page = '''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Workflow 标注与版本 · 设计修订</title><style>body{font-family:system-ui,'Microsoft YaHei',sans-serif;margin:0;background:#f6f7f9;color:#202020}header,main{padding:24px 32px}header{background:white;border-bottom:1px solid #ddd}h1{font-size:24px}h2{font-size:20px}p{line-height:1.6;color:#555}.pair{display:grid;grid-template-columns:1fr 1fr;gap:20px}article{background:white;border:1px solid #ddd;border-radius:6px;overflow:hidden}article h3,article p{margin:12px}img{width:100%;display:block}a{color:#007f59}section{margin-bottom:30px}@media(max-width:900px){.pair{grid-template-columns:1fr}}</style><header><h1>AMVAR Vision · Workflow 标注与版本设计修订</h1>'''
    page += f"<p>已登记 {manifest['images']} / {manifest['planned_images']} 张 · {len(catalog['scenes'])} 个场景，亮暗配对。</p>"
    if catalog.get('current_review_status'):
        page += f"<p><strong>{html.escape(catalog['current_review_status'])}</strong></p>"
        page += '<p><a href="../标注/逐图审查.html">78张逐图审查</a> · 本地应用由用户在应用页手动启停；本页旧矩阵不是当前批准的补图范围。</p>'
    page += '<p>旧本地模型部署图已撤下，原文件与请求保留历史。本地模型改经独立扩展节点、Workflow 和 Node App 调用；训练模型继续使用原部署。生成与复核进行中，静态图不是运行截图，实际模型不可核实。</p><a href="生成清单.json">生成清单</a> · <a href="../../local-model-deployment-design.md">规格</a></header><main>'
    page += ''.join(sections) + '</main></html>'
    (OUTPUT / '设计总览.html').write_text(page, encoding='utf-8')


def verify() -> None:
    """校验当前已生成文件，不把缺少图稿视为完成。"""
    manifest = read_json(OUTPUT / '生成清单.json')
    seen = set()
    for item in manifest['items']:
        key = item['scene_id'], item['theme']
        if key in seen:
            raise ValueError(f'重复场景主题: {key}')
        seen.add(key)
        image = OUTPUT / item['path']
        payload = image.read_bytes()
        assert hashlib.sha256(payload).hexdigest() == item['sha256']
        assert list(struct.unpack('>II', payload[16:24])) == item['actual_pixels']
        request = read_json(OUTPUT / item['actual_request'])
        assert request['prompt'] == (OUTPUT / item['prompt']).read_text(encoding='utf-8')
        assert item['actual_model'] is None
        assert all(Path(p).is_file() for p in item['references'])
    print(f"已生成文件检查通过 {len(seen)}/{manifest['planned_images']}；不代表全套完成")


def main() -> None:
    """解析登记或核对命令。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--name')
    parser.add_argument('--source', type=Path)
    parser.add_argument('--review', default='已生成，待逐项复核；不代表产品验收')
    parser.add_argument('--verify', action='store_true')
    args = parser.parse_args()
    if args.verify:
        verify()
    elif args.name and args.source:
        register(args.name, args.source, args.review)
    else:
        parser.error('登记需要 --name 和 --source，核对使用 --verify')


if __name__ == '__main__':
    main()
