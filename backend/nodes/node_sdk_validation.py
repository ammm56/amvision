"""受管节点包的静态准入。读取文件和元数据，不执行候选代码。"""

from __future__ import annotations

import ast
import csv
import inspect
import io
import json
import platform
import re
import struct
import sys
from base64 import urlsafe_b64encode
from functools import lru_cache
from hashlib import sha256
from importlib import metadata
from importlib.machinery import PathFinder
from pathlib import Path

from amvar_node_sdk import __version__ as SDK_VERSION
from jsonschema import Draft202012Validator, SchemaError
from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import Version

from backend.contracts.nodes.node_pack_manifest import (
    CustomNodeCatalogDocument,
    NodePackManifest,
    _normalize_version_range,
)
from backend.contracts.nodes.node_resources import validate_resource_template
from backend.host_architecture import host_architecture
from backend.nodes.core_catalog import get_core_workflow_payload_contracts
from backend.version import BACKEND_VERSION


class DependencyError(ValueError):
    """保留内部校验消息，管理接口只使用显式填写的依赖标识和版本。"""

    def __init__(self, message: str, code: str, dependency: str, **versions: str | None):
        """code 为失败类别，dependency 为模块、算法或类型，版本信息可包含提供方。"""
        super().__init__(message)
        self.issue = {"code": code, "dependency": dependency, **versions}


def _verified_provider(name, candidates, requested, origin):
    """同名模块必须有且仅有一份分发的完整可执行文件记录与现场逐字节一致。"""
    names = list(map(canonicalize_name, candidates))
    if names == [requested]:
        return None
    if requested not in names or len(set(names)) != len(names) or origin.name != "__init__.py":
        raise ValueError(f"导入模块没有唯一的受管提供者 {name}")

    # 两个 wheel 可能共享同一入口，但包含不同的二进制扩展。缺文件、混装、同摘要均拒绝。
    records = {}
    for candidate in names:
        dist = metadata.distribution(candidate)
        expected = {}
        for entry in dist.files or ():
            if entry.parts[0] != name or entry.suffix.lower() not in (".py", ".pyd", ".so", ".dll", ".dylib"):
                continue
            path = Path(dist.locate_file(entry)).resolve()
            if (not path.is_relative_to(origin.parent) or path in expected
                    or not entry.hash or entry.hash.mode != "sha256"):
                raise ValueError(f"模块文件来源无效 {name}")
            expected[path] = entry.hash.value
        if origin not in expected:
            raise ValueError(f"模块入口不属于声明分发 {name}")
        records[candidate] = expected
    actual = {}
    fingerprint = sha256()
    for path in sorted(set().union(*records.values())):
        if path.is_file():
            with path.open("rb") as stream:
                digest = sha256()
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
            actual[path] = urlsafe_b64encode(digest.digest()).decode().rstrip("=")
            fingerprint.update(path.relative_to(origin.parent).as_posix().encode())
            fingerprint.update(digest.digest())
    if [owner for owner, expected in records.items() if expected == actual] != [requested]:
        raise ValueError(f"模块文件混用或没有唯一的受管提供者 {name}")
    return fingerprint.hexdigest()


def _platform_imports(manifest, system, owners):
    """同一模块在不同系统由不同 wheel 提供时，只接受当前系统清单内的唯一所有者。"""
    variants = manifest.compatibility.platform_python_distributions
    current = {canonicalize_name(Requirement(item).name) for item in variants.get(system, ())}
    alternate = {canonicalize_name(Requirement(item).name) for entries in variants.values() for item in entries} - current
    imports = dict(manifest.imports)
    for module, name in imports.items():
        if canonicalize_name(name) not in alternate:
            continue
        providers = {canonicalize_name(candidate) for candidate in owners.get(module, ())} & current
        if len(providers) != 1:
            raise DependencyError(
                f"当前系统缺少唯一的已声明依赖 {module}", "python_provider", module,
                required=", ".join(sorted(current)), actual=", ".join(sorted(providers)) or None,
            )
        imports[module] = providers.pop()
    return imports


def _distribution_owners() -> dict[str, list[str]]:
    """按当前解释器的分发记录构建顶层模块索引，每轮准入独立读取。

    已声明的顶层名称与 importlib.metadata 一致。缺少 top_level.txt 的
    wheel 只需为每个名称确认一个实际存在的文件，不逐个探测所有子文件。
    RECORD 仅用于找提供者，入口与多分发冲突仍需按真实路径和字节摘要校验。
    """
    result: dict[str, list[str]] = {}
    for dist in metadata.distributions():
        names = (dist.read_text("top_level.txt") or "").split()
        if not names:
            record = dist.read_text("RECORD")
            if not record:
                # egg-info 和非 wheel 分发保留标准库对缺失文件及路径的处理。
                files = (str(path).replace("\\", "/") for path in dist.files or ())
            else:
                files = (row[0] for row in csv.reader(io.StringIO(record)) if row and row[0])
            found = set()
            for path in files:
                while path.startswith("./"):
                    path = path[2:]
                first, separator, _ = path.partition("/")
                name = first if separator else inspect.getmodulename(first)
                if not name or not name.isidentifier() or name in found:
                    continue
                if not record or dist.locate_file(path).exists():
                    found.add(name)
            names = sorted(found)
        if names:
            provider = dist.metadata["Name"]
            for name in names:
                result.setdefault(name, []).append(provider)
    return result


def _owns_entrypoint(dist: metadata.Distribution, origin: Path) -> bool:
    """只解析 wheel 中与实际入口同名的记录，避免 dist.files 对整个分发逐文件访问磁盘。"""
    record = dist.read_text("RECORD")
    if not record:
        return any(
            file.name == origin.name and Path(dist.locate_file(file)).resolve() == origin
            for file in dist.files or ()
        )
    for row in csv.reader(io.StringIO(record)):
        if not row or row[0].rsplit("/", 1)[-1] != origin.name:
            continue
        path = Path(dist.locate_file(row[0]))
        if path.resolve() == origin and path.is_file():
            return True
    return False


def dependency_identity(manifest: NodePackManifest, *, scan: dict | None = None) -> dict[str, object]:
    """同一轮目录检查共享分发索引和已核验模块。跨轮次重新检查磁盘内容。"""
    if manifest.compatibility.current_incompatibilities():
        raise ValueError(f"{manifest.node_pack_id} 宿主依赖不匹配")
    if manifest.sdk and Version(SDK_VERSION) not in SpecifierSet(
        _normalize_version_range(manifest.sdk)
    ):
        raise DependencyError(
            f"{manifest.node_pack_id} SDK 不兼容，宿主为 {SDK_VERSION}", "host_version", "amvar_node_sdk",
            required=manifest.sdk, actual=SDK_VERSION,
        )
    system = platform.system().lower()
    requirements = manifest.compatibility.distributions_for(system)
    versions = {
        canonicalize_name(Requirement(item).name): metadata.version(
            Requirement(item).name
        )
        for item in requirements
    }
    modules = {}
    if scan is None:
        scan = {}
    if manifest.imports and "owners" not in scan:
        scan["owners"] = _distribution_owners()
    imports = _platform_imports(manifest, system, scan.get("owners", {}))
    if set(versions) != {canonicalize_name(name) for name in imports.values()}:
        raise DependencyError(
            "imports 必须覆盖当前平台声明的所有分发且不可超出范围", "python_imports",
            ", ".join(sorted(set(versions) ^ {canonicalize_name(name) for name in imports.values()})),
        )
    for name, distribution in imports.items():
        provider = canonicalize_name(distribution)
        if (
            not name.isidentifier()
            or name in sys.stdlib_module_names
            or name
            in (
                "backend",
                "custom_nodes",
                "amvar_node_sdk",
            )
        ):
            raise DependencyError(
                f"导入模块没有唯一的受管提供者 {name}", "python_provider", name, required=distribution,
            )
        if (name, provider) in scan:
            modules[name] = scan[name, provider]
            continue
        spec = PathFinder.find_spec(name)
        if not spec or not spec.origin:
            raise DependencyError(f"依赖模块不可用 {name}", "python_module", name, required=distribution)
        origin = Path(spec.origin).resolve()
        dist = metadata.distribution(distribution)
        loaded = sys.modules.get(name)
        if (
            not origin.is_relative_to(Path(sys.prefix).resolve())
            or (
                loaded
                and Path(getattr(loaded, "__file__", "") or "").resolve() != origin
            )
            or not _owns_entrypoint(dist, origin)
        ):
            raise DependencyError(f"依赖模块来源不匹配 {name}", "python_provider", name, required=distribution)
        owners = scan["owners"].get(name, ())
        try:
            content = _verified_provider(name, owners, provider, origin)
        except ValueError as exc:
            raise DependencyError(
                str(exc), "python_provider", name, required=distribution, actual=", ".join(sorted(owners)) or None,
            ) from exc
        modules[name] = {
            "provider": provider,
            **({"content_sha256": content} if content else {}),
            "sha256": sha256(origin.read_bytes()).hexdigest(),
        }
        scan[name, provider] = modules[name]
    machine = host_architecture()
    if not machine:
        raise ValueError("无法确认宿主架构")
    return {
        "api": BACKEND_VERSION,
        "sdk": SDK_VERSION if manifest.sdk else None,
        "python": platform.python_version(),
        "abi": sys.implementation.cache_tag,
        "bits": struct.calcsize("P") * 8,
        "system": system,
        "machine": machine,
        "distributions": versions,
        "imports": modules,
    }


@lru_cache(maxsize=512)
def _check_small_schema(document: bytes) -> None:
    """按完整 JSON 内容复用成功检查，最多保留 512 份 16 KiB 以内的声明。"""
    Draft202012Validator.check_schema(json.loads(document))


@lru_cache(maxsize=32)
def _check_large_schema(document: bytes) -> None:
    """大声明单独限额，避免小声明挤出重复使用的复杂类型。"""
    Draft202012Validator.check_schema(json.loads(document))


def _validate_schema(schema: dict) -> None:
    """校验 JSON Schema 并禁止解析外部或递归引用。"""
    definitions = schema.get("$defs", {})
    if not isinstance(definitions, dict) or not all(isinstance(key, str) for key in definitions):
        raise ValueError("无效的 schema 定义")
    # 只允许根部的定义。按对象记忆引用图大小，拒绝循环、外部和展开过大的引用。
    sizes = {}
    active = set()

    def measure(value, depth=0):
        """返回完整展开后的节点数和层数，不分配展开后的 schema 副本。"""
        if depth > 128 or id(value) in active:
            raise ValueError("schema 引用递归或嵌套过深")
        if id(value) in sizes:
            return sizes[id(value)]
        if isinstance(value, dict):
            if not all(isinstance(key, str) for key in value):
                raise ValueError("schema 字段名必须是字符串")
            if {"$id", "$dynamicRef", "$recursiveRef", "$anchor", "$dynamicAnchor"}.intersection(value):
                raise ValueError("节点包不允许外部或动态 schema 引用")
            children = list(value.values())
            if "$ref" in value:
                ref = value["$ref"]
                if not isinstance(ref, str) or not re.fullmatch(r"#/\$defs/[a-zA-Z0-9_.-]+", ref):
                    raise ValueError("节点包仅允许当前 schema 的本地定义引用")
                key = ref.rsplit("/", 1)[1]
                if key not in definitions:
                    raise ValueError("schema 引用的定义不存在")
                children.append(definitions[key])
        elif isinstance(value, list):
            children = value
        else:
            return 1, 1
        active.add(id(value))
        count = height = 1
        for child in children:
            size, levels = measure(child, depth + 1)
            count += size
            height = max(height, levels + 1)
            if count > 8_000_000 or height > 128:
                raise ValueError("schema 引用展开规模过大")
        active.remove(id(value))
        sizes[id(value)] = count, height
        return count, height

    measure(schema)
    try:
        # 预检、提交和目录刷新会读取相同的声明。只复用纯元模式校验，
        # 文件身份、引用图、版本、依赖和授权仍按当次候选重新核对。
        document = json.dumps(schema, separators=(",", ":"), allow_nan=False).encode()
        if len(document) <= 16 * 1024:
            _check_small_schema(document)
        elif len(document) <= 256 * 1024:
            _check_large_schema(document)
        else:
            Draft202012Validator.check_schema(schema)
    except SchemaError as error:
        raise ValueError("节点包 schema 无效") from error


def validate_sources(manifest: NodePackManifest, directory: Path) -> None:
    """核对所有源文件的显式导入，只允许本包相对引用、标准库、SDK 和声明的分发。"""
    allowed = frozenset(manifest.imports)
    for record in manifest.files:
        if not record.file.endswith(".py"):
            continue
        content = (directory / record.file).read_bytes()
        if len(content) <= 32 * 1024:
            _check_small_source(content, record.file, allowed)
        elif len(content) <= 256 * 1024:
            _check_large_source(content, record.file, allowed)
        else:
            _check_source(content, record.file, allowed)


@lru_cache(maxsize=1024)
def _check_small_source(content: bytes, filename: str, allowed: frozenset[str]) -> None:
    """只按完整源码、相对路径和允许的模块复用成功校验，限制缓存的源码总量。"""
    _check_source(content, filename, allowed)


@lru_cache(maxsize=32)
def _check_large_source(content: bytes, filename: str, allowed: frozenset[str]) -> None:
    """单独限制大文件缓存，防止每轮扫描挤出小文件。"""
    _check_source(content, filename, allowed)


def _check_source(content: bytes, filename: str, allowed: frozenset[str]) -> None:
    """检查单份源码的语法和导入，路径深度决定相对导入上界。"""
    try:
        tree = ast.parse(content, filename=filename)
    except (SyntaxError, ValueError) as error:
        raise ValueError(f"Python 源文件无法解析 {filename}") from error
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.level:
                if node.level > len(Path(filename).parts):
                    raise ValueError("不允许跨包相对导入")
                continue
            names = [node.module or ""]
        elif isinstance(node, ast.Import):
            names = [item.name for item in node.names]
        elif isinstance(node, ast.Name) and node.id in (
            "__import__",
            "exec",
            "eval",
        ):
            raise ValueError("不允许动态导入或执行代码")
        elif isinstance(node, ast.Attribute) and node.attr in (
            "__import__",
            "import_module",
        ):
            raise ValueError("不允许动态导入")
        else:
            continue
        for name in names:
            root = name.partition(".")[0]
            if root in {
                "backend",
                "custom_nodes",
                "importlib",
                "builtins",
                "sys",
            } or (
                root not in sys.stdlib_module_names
                and root != "amvar_node_sdk"
                and root not in allowed
            ):
                raise ValueError(f"未授权或跨包私有导入 {name}")


def _validate_display(node) -> None:
    """安装时核对声明与端口。具体的 SDK 事件连线留给应用发布校验。"""
    display = node.metadata.get("display_v1")
    if display is None:
        return
    if not isinstance(display, dict):
        raise ValueError("display_v1 必须为对象")  # noqa: TRY004 - 目录校验统一返回 ValueError。
    if "widget" not in display and "event_input" not in display:
        return

    from amvar_node_sdk.operations import Display

    if not display.get("widget") or "ui.preview" not in node.capability_tags:
        raise ValueError("现场控件需要 widget 和 ui.preview 能力")
    if not all(isinstance(v, str) for v in display.values()) or set(display) - {
        "renderer", "output", "widget", "event_input",
    }:
        raise ValueError("无法识别的现场控件字段")
    if "renderer" not in display:
        raise ValueError("现场控件缺少渲染提示")
    declared = Display(**display)
    if declared.metadata()["display_v1"] != display:
        raise ValueError("现场控件声明不完整")
    if declared.output not in {p.name for p in node.output_ports if p.payload_type_id == "response-body.v1"}:
        raise ValueError("现场控件需要 response-body.v1 显示输出")
    if declared.event_input and declared.event_input not in {
        p.name for p in node.input_ports if p.payload_type_id == "value.v1"
    }:
        raise ValueError("现场控件需要 value.v1 事件输入")


def validate_sdk_catalog(
    manifest: NodePackManifest,
    catalog: CustomNodeCatalogDocument,
    manifests: dict[str, NodePackManifest],
    catalogs: dict[str, CustomNodeCatalogDocument],
) -> None:
    """按当前候选集合校验本包定义、公开类型的唯一归属及跨包算法授权。"""
    if not catalog.node_definitions:
        raise ValueError("SDK v1 后端需要节点定义")
    if (
        sum(
            m.module.casefold() == manifest.module.casefold()
            for k, m in manifests.items()
            if k in catalogs and m.module
        )
        != 1
    ):
        raise ValueError("后端模块名重复")
    # 这些端口仅传递引用，资产和本地缓冲区须经当次运行的受控接口读取。
    handles = {"image-ref.v1", "point-cloud-ref.v1"}
    if "cloud.process" in manifest.capabilities:
        handles.update({"file-ref.v1","calibrated-profiles.v1","calibrated-raster.v1",
            "height-map-ref.v1","edge-diagnostic-ref.v1","measurement-resource-ref.v1"})
    data = {
        p.payload_type_id
        for p in get_core_workflow_payload_contracts()
        if p.transport_kind == "inline-json" or p.payload_type_id in handles
    }
    for contract in catalog.payload_contracts:
        name = contract.payload_type_id
        if (
            not re.fullmatch(r"[\w.-]+\.v[1-9][0-9]*", name)
            or contract.transport_kind != "inline-json"
            or name in data
            or sum(
                p.payload_type_id == name
                for other in catalogs.values()
                for p in other.payload_contracts
            )
            != 1
        ):
            raise ValueError(f"数据类型缺少版本、传输方式不支持或归属冲突 {name}")
        _validate_schema(contract.json_schema)
        data.add(name)
    for item in manifest.algorithms:
        _validate_schema(item.input_schema)
        _validate_schema(item.output_schema)
    for dep in manifest.dependencies:
        provider = manifests.get(dep.node_pack_id)
        other = catalogs.get(dep.node_pack_id)
        if (
            not provider
            or not other
            or not provider.sdk
            or not dep.matches_version(provider.version)
        ):
            raise ValueError(f"缺少受管提供包 {dep.node_pack_id}")
        published = {p.payload_type_id for p in other.payload_contracts}
        for name in dep.payloads:
            if name not in published:
                raise DependencyError(
                    f"{dep.node_pack_id} 未公开数据类型 {name}", "payload_missing", name, provider=dep.node_pack_id,
                )
            data.add(name)
        algorithms = {i.id: Version(i.version) for i in provider.algorithms}
        for name, spec in dep.algorithms.items():
            if name not in algorithms or algorithms[name] not in SpecifierSet(
                _normalize_version_range(spec)
            ):
                raise DependencyError(
                    f"{dep.node_pack_id} 公开算法 {name} 不满足 {spec}",
                    "algorithm_version" if name in algorithms else "algorithm_missing", name,
                    provider=dep.node_pack_id, required=spec,
                    actual=str(algorithms[name]) if name in algorithms else None,
                )
    for node in catalog.node_definitions:
        if node.runtime_kind != "python-callable":
            raise ValueError("受管节点仅支持 python-callable")
        _validate_schema(node.parameter_schema)
        _validate_display(node)
        # 受控操作直接由宿主处理上传引用，不向作者回调开放 multipart 数据。
        bound = node.metadata.get("operation_v1")
        if bound is not None:
            from backend.service.application.workflows.node_operations import (
                bind_operation,
            )

            bind_operation(node, bound, manifest.capabilities)
        templates = node.metadata.get("resources", [])
        if not isinstance(templates, list) or not all(
            isinstance(t, str) for t in templates
        ):
            raise ValueError("资源声明必须为字符串数组")
        for template in templates:
            validate_resource_template(template)
        for port in (*node.input_ports, *node.output_ports):
            if port.payload_type_id not in data and bound is None:
                raise ValueError(f"端口类型未声明或未授权 {port.payload_type_id}")
            if type(port.metadata.get("nullable", False)) is not bool:
                raise ValueError("端口 nullable 必须为布尔值")
