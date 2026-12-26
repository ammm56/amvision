"""应用配置 ZIP 的受限读写。按固定成员读取，不解压到用户指定路径。"""

import json
import re
from hashlib import sha256
from io import BytesIO
from zipfile import ZIP_STORED, BadZipFile, ZipFile

from pydantic import ValidationError

from backend.contracts.workflows.app_package import AppPackage, DatasetExportScopeV1
from backend.service.application.errors import InvalidRequestError

FORMAT = "amvision.workflow-app-package.v2"
MAX_BYTES = 64 * 1024 * 1024
MAX_MEMBER = 16 * 1024 * 1024
MAX_FILES = 4096
_SECRET = re.compile(
    r"(?:^|[_-])(?:password|passwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key|authorization|cookie|credentials?)$",
    re.IGNORECASE,
)


def encode(value):
    """生成稳定 UTF-8 JSON 供摘要校验。"""
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        allow_nan=False,
        separators=(",", ":"),
    ).encode()


def digest(value):
    """仅对可迁移内容计算摘要，不含运行统计。"""
    return sha256(encode(value)).hexdigest()


def check_config(value, path=()):
    """敏感参数须先改用外部引用，拒绝生成含明文凭据的包。"""
    if len(path) > 64:
        raise InvalidRequestError("应用包配置嵌套过深")
    if isinstance(value, dict):
        for name, item in value.items():
            # 图片契约声明可接收 object_key，此处没有存储定位值。只放行该字段的类型声明。
            if (
                name == "object_key"
                and item in ({"type": "string"}, {"type": "string", "minLength": 1})
                and path
                in (
                    (
                        "versions",
                        "[]",
                        "contract",
                        "inputs",
                        "[]",
                        "payload_schema",
                        "properties",
                    ),
                    (
                        "versions",
                        "[]",
                        "contract",
                        "outputs",
                        "[]",
                        "payload_schema",
                        "properties",
                    ),
                )
            ):
                continue
            normalized = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name).lower()
            if item and (
                _SECRET.search(normalized)
                or normalized
                in {"object_key", "mask_object_key", "lease_id", "checkpoint_path"}
            ):
                raise InvalidRequestError(
                    "应用含凭据或本机临时引用，请先移除", details={"field": name}
                )
            check_config(item, (*path, name))
    elif isinstance(value, list):
        for item in value:
            check_config(item, (*path, "[]"))
    elif isinstance(value, str) and re.search(
        r"(?i)(?:^[a-z]+://[^/\s]+:[^/\s]+@|^Bearer\s+\S+|[?&](?:token|api_key|password)=|-----BEGIN .*PRIVATE KEY)",
        value,
    ):
        raise InvalidRequestError("应用配置包含明文凭据，请先移除")


def pack(package: AppPackage) -> bytes:
    """写入稳定目录及逐文件摘要，文件名与源项目无关。"""
    data = package.model_dump(mode="json")
    check_config(data)
    members = {
        f"{key}.json": encode(data[key]) for key in ("application", "dependencies")
    }
    for kind in ("versions", "runtimes", "triggers"):
        for item in data[kind]:
            members[f"{kind}/{item['key']}.json"] = encode(item)
    manifest = {
        "format_id": FORMAT,
        "files": {k: sha256(v).hexdigest() for k, v in members.items()},
    }
    members["manifest.json"] = encode(manifest)
    if (
        len(members) > MAX_FILES
        or any(len(v) > MAX_MEMBER for v in members.values())
        or sum(map(len, members.values())) > MAX_BYTES
    ):
        raise InvalidRequestError("应用包超出容量限制，请减少选中的实例或触发")
    stream = BytesIO()
    with ZipFile(stream, "w", compression=ZIP_STORED) as archive:
        for name, value in members.items():
            archive.writestr(name, value)
    if stream.tell() > MAX_BYTES:
        raise InvalidRequestError("应用包超过 64 MiB")
    return stream.getvalue()


def _unique(items):
    """禁止同名字段被 JSON 库覆盖。"""
    obj = dict(items)
    if len(obj) != len(items):
        raise ValueError("重复字段")
    return obj


def _validate_members(package: AppPackage):
    """包内应用与模板只能互相引用，依赖范围必须与文件成员一一对应。"""
    docs = {
        "draft": package.application,
        **{v.key: v.document for v in package.versions},
    }
    for doc in docs.values():
        ref = doc.application.template_ref
        if (
            doc.application.application_id != "package-app"
            or doc.template.template_id != "package-template"
            or ref.template_id != doc.template.template_id
            or ref.source_uri
            or ref.source_kind != "embedded"
        ):
            raise ValueError("应用或模板标识")
    scopes = {
        *docs,
        *(r.key for r in package.runtimes),
        *(t.key for t in package.triggers),
    }
    if set(package.dependencies) != set(docs) | {"refs-" + key for key in scopes}:
        raise ValueError("依赖范围")
    for key, rows in package.dependencies.items():
        is_node = key in docs
        fields = (
            {"name", "kind", "version", "sha256"}
            if is_node
            else {"key", "name", "kind", "identity", "contract"}
        )
        for row in rows:
            if not is_node and row.get("kind") == "dataset_version_id" and "export_scopes_v1" in row:
                row = row.copy()
                scopes = row.pop("export_scopes_v1")
                if not isinstance(scopes, list) or not scopes:
                    raise ValueError("数据集导出范围")
                for scope in scopes:
                    DatasetExportScopeV1.model_validate(scope)
            if set(row) != fields or not all(isinstance(v, str) for v in row.values()):
                raise ValueError("依赖字段")
            if is_node and row["kind"] not in ("node", "pack"):
                raise ValueError("节点依赖")


def read_members(content: bytes, expected_format: str) -> dict:
    """核对安全边界、文件摘要和指定版本。一次性迁移和正常导入分别指定唯一格式。"""
    if len(content) > MAX_BYTES:
        raise InvalidRequestError("应用包超过 64 MiB")
    try:
        with ZipFile(BytesIO(content)) as archive:
            files = archive.infolist()
            names = set(archive.namelist())
            if (
                len(files) > MAX_FILES
                or len(files) != len(names)
                or sum(f.file_size for f in files) > MAX_BYTES
            ):
                raise ValueError("容量或重复成员")
            if any(
                f.compress_type != ZIP_STORED
                or f.flag_bits & 1
                or f.file_size > MAX_MEMBER
                or f.file_size != f.compress_size
                or (f.external_attr >> 28) not in (0, 8)
                or f.orig_filename != f.filename
                for f in files
            ):
                raise ValueError("成员类型")
            manifest = json.loads(
                archive.read("manifest.json"), object_pairs_hook=_unique
            )
            if (
                not isinstance(manifest, dict)
                or manifest.get("format_id") != expected_format
                or set(manifest) != {"format_id", "files"}
            ):
                raise ValueError("格式")
            hashes = manifest["files"]
            if not isinstance(hashes, dict) or set(hashes) != names - {"manifest.json"}:
                raise ValueError("清单")

            def read(name):
                """读取一个约定成员并消费其摘要。"""
                raw = archive.read(name)
                if sha256(raw).hexdigest() != hashes.pop(name):
                    raise ValueError("摘要")
                return json.loads(raw, object_pairs_hook=_unique)

            data = {key: read(f"{key}.json") for key in ("application", "dependencies")}
            for kind in ("version", "runtime", "trigger"):
                count = sum(name.startswith(kind + "s/") for name in hashes)
                data[kind + "s"] = [
                    read(f"{kind}s/{kind}-{i}.json") for i in range(1, count + 1)
                ]
            if hashes:
                raise ValueError("未知文件")
            check_config(data)
            return data
    except (
        BadZipFile,
        KeyError,
        ValueError,
        TypeError,
        ValidationError,
        RecursionError,
        RuntimeError,
        EOFError,
    ) as exc:
        raise InvalidRequestError("应用包损坏、版本不支持或成员引用不完整") from exc


def unpack(content: bytes) -> AppPackage:
    """正常导入只接受当前格式。禁止将旧契约或损坏包当成无显式入口的应用。"""
    data = read_members(content, FORMAT)
    try:
        package = AppPackage.model_validate_json(encode(data))
        _validate_members(package)
        for version in package.versions:
            if "entry_routes_v1" in version.contract:
                raise ValueError("旧入口契约")
        return package
    except (ValueError, TypeError, KeyError, RecursionError) as exc:
        raise InvalidRequestError("应用包损坏、版本不支持或成员引用不完整") from exc
