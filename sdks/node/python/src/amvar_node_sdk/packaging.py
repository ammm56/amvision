"""只用标准库生成可复现的单包 ZIP，安装时宿主独立复核。"""

import json
from hashlib import sha256
from pathlib import Path, PurePosixPath
from zipfile import ZipFile, ZipInfo


def json_bytes(value: object) -> bytes:
    """按 UTF-8 输出稳定 JSON，拒绝非有限数。"""
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode()


def _record(name: str, data: bytes) -> dict:
    """描述制品相对文件名、实际字节数和 SHA-256。"""
    return {"file": name, "size": len(data), "sha256": sha256(data).hexdigest()}


def _backend(manifest: dict, files: dict[str, bytes]) -> dict[str, bytes]:
    """校验后端输入名，自动填入文件清单。"""
    records = []
    seen = {"manifest.json"}
    for name, data in sorted(files.items()):
        relative = PurePosixPath(name)
        if (
            not relative.parts
            or relative.is_absolute()
            or str(relative) != name
            or ".." in relative.parts
            or "\\" in name
            or ":" in name
            or name.casefold() in seen
        ):
            raise ValueError(f"重复或不安全的相对文件名 {name}")
        seen.add(name.casefold())
        records.append(_record(name, data))
    return {"manifest.json": json_bytes({**manifest, "files": records}), **files}


def backend_digest(manifest: dict, files: dict[str, bytes]) -> str:
    """按宿主内容身份规则计算界面精确配对值，包含生成后的 manifest。"""
    items = sorted(_backend(manifest, files).items())
    return sha256(json_bytes([_record(name, data) for name, data in items])).hexdigest()


def build_distribution(
    path: Path,
    *,
    publisher: str,
    release: str,
    manifest: dict | None = None,
    files: dict[str, bytes] | None = None,
    extension: dict | None = None,
    entry: bytes | None = None,
    style: bytes | None = None,
) -> Path:
    """生成一个包的后端、界面或联合 ZIP。只接收已编译的入口与样式字节。"""
    if not (manifest or extension):
        raise ValueError("发布物至少需要一个部分")
    if (manifest is None) != (files is None):
        raise ValueError("后端清单与文件必须同时提供")
    if ((entry is not None or style is not None) and extension is None) or (
        style is not None and not entry
    ):
        raise ValueError("界面资源缺少描述符或脚本入口")
    distribution = {
        "format_id": "amvision.node-pack-distribution.v1",
        "id": (manifest or extension)["id"],
        "publisherId": publisher,
        "releaseId": release,
    }
    parts: dict[str, bytes] = {}

    def add(name: str, info: dict, descriptor: str, payload: dict[str, bytes]) -> None:
        """打包单个部分，并登记独立版本及描述符摘要。"""
        if info["id"] != distribution["id"]:
            raise ValueError("界面与后端包 ID 不一致")
        distribution[name] = {
            "version": info["version"],
            "file": name + "/" + descriptor,
            "sha256": sha256(payload[descriptor]).hexdigest(),
        }
        parts.update({name + "/" + key: data for key, data in payload.items()})

    if manifest is not None and files is not None:
        add("backend", manifest, "manifest.json", _backend(manifest, files))
    if extension is not None:
        assets = []
        ui = {}
        for key, filename, mime, content in (
            ("entry", "index.mjs", "text/javascript", entry),
            ("style", "style.css", "text/css", style),
        ):
            if content is not None:
                if not content:
                    raise ValueError("界面资源不能为空")
                assets.append(
                    {"key": key, "mediaType": mime, **_record(filename, content)}
                )
                ui[filename] = content
        descriptor = json_bytes({**extension, "assets": assets})
        add("ui", extension, "extension.json", {"extension.json": descriptor, **ui})
    path.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(path, "w") as archive:
        archive.writestr(ZipInfo("distribution.json"), json_bytes(distribution))
        for name, data in parts.items():
            archive.writestr(ZipInfo(name), data)
    return path


def build_backend(
    path: Path, *, publisher: str, release: str, manifest: dict, files: dict[str, bytes]
) -> Path:
    """由发布者、发布编号、清单与相对文件生成仅后端 ZIP。"""
    return build_distribution(
        path, publisher=publisher, release=release, manifest=manifest, files=files
    )


def build_ui(
    path: Path,
    *,
    publisher: str,
    release: str,
    extension: dict,
    entry: bytes | None = None,
    style: bytes | None = None,
) -> Path:
    """生成仅界面 ZIP。只复用宿主页面或面板时可省略所有脚本和样式。"""
    return build_distribution(
        path,
        publisher=publisher,
        release=release,
        extension=extension,
        entry=entry,
        style=style,
    )
