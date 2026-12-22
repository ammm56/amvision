"""工作台离线入口允许 Vue 内置标识符，同时拒绝额外文件和网络资源。"""

from hashlib import sha256

import pytest

from amvar_node_sdk.examples.workbench import interface
from backend.nodes.node_pack_ui import Extension


def _validate(tmp_path, script: str, css: str = ".gauge { color: teal }") -> None:
    """构建与安装库一致的独立入口声明并检查脚本和样式。"""
    declaration = interface("1.0.0", ["a" * 64])
    assets = []
    for key, path, content, media in (
        ("entry", "main.mjs", script, "text/javascript"),
        ("style", "main.css", css, "text/css"),
    ):
        data = content.encode()
        (tmp_path / path).write_bytes(data)
        assets.append({"key": key, "file": path, "size": len(data), "mediaType": media,
                       "sha256": sha256(data).hexdigest()})
    Extension.model_validate({**declaration, "assets": assets}).validate_assets(tmp_path)


def test_production_vue_literals(tmp_path):
    """Vue 渲染器中的 SVG、MathML 标识符和生产异常说明模板可离线打包。"""
    _validate(tmp_path, """
        const a = 'http://www.w3.org/2000/svg', b = "http://www.w3.org/1998/Math/MathML"
        const describe = code => `https://vuejs.org/error-reference/#runtime-${code}`
    """)


def test_local_blob_url_lifetime(tmp_path):
    """允许本地 Blob 展示和释放，不放行嵌入脚本的样式资源或外部地址。"""
    _validate(tmp_path, "const src = URL.createObjectURL(blob); URL.revokeObjectURL(src)")
    with pytest.raises(ValueError):
        _validate(tmp_path, "const style = 'background:URL(./missing.png)'")


@pytest.mark.parametrize("script", [
    "const a='http://www.w3.org/2000/svg/image'",
    "const b=`https://vuejs.org/error-reference/#runtime-${code}/extra`",
    "const c='https://vuejs.org/error-reference/#runtime-0'",
    "const d=`https://vuejs.org/error-reference/#runtime-${code()}`",
    "import './extra.mjs'",
    "export { x } from './extra.js'",
    "async () => import('./extra.js')",
    "//# sourceMappingURL=main.js.map",
])
def test_reject_external_scripts(tmp_path, script):
    """其他 URL、额外模块和源映射必须拒绝。"""
    with pytest.raises(ValueError, match="单文件离线资源"):
        _validate(tmp_path, script)


@pytest.mark.parametrize("css", ["@import 'extra.css'", "a {background: url(foo.png)}",
                                 "b { content: 'http://www.w3.org/2000/svg' }"])
def test_reject_external_styles(tmp_path, css):
    """Vue 脚本的固定例外不适用于样式文件。"""
    with pytest.raises(ValueError, match="单文件离线资源"):
        _validate(tmp_path, "export const apiMajor = 1", css)
