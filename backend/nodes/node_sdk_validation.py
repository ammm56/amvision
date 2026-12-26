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
from collections.abc import Mapping
from hashlib import sha256
from importlib import metadata
from importlib.machinery import PathFinder
from pathlib import Path
from threading import Lock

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


class _ModuleProviders(Mapping[str, list[str]]):
    """单轮准入的提供者索引。只为节点实际引用的模块解析完整分发元数据。"""

    def __init__(self, providers: dict[str, list[metadata.Distribution]]):
        self._providers = providers
        self._names: dict[str, list[str]] = {}

    def __getitem__(self, module: str) -> list[str]:
        if module not in self._names:
            self._names[module] = [dist.metadata["Name"] for dist in self._providers[module]]
        return self._names[module]

    def __iter__(self):
        return iter(self._providers)

    def __len__(self):
        return len(self._providers)


def _distribution_owners(required: set[str] | None = None) -> Mapping[str, list[str]]:
    """按当前解释器的分发记录构建顶层模块索引，每轮准入独立读取。

    已声明的顶层名称与 importlib.metadata 一致。缺少 top_level.txt 的
    wheel 只需为每个名称确认一个实际存在的文件，不逐个探测所有子文件。
    RECORD 仅用于找提供者，入口与多分发冲突仍需按真实路径和字节摘要校验。
    """
    result: dict[str, list[metadata.Distribution]] = {}
    for dist in metadata.distributions():
        names = (dist.read_text("top_level.txt") or "").split()
        if not names:
            record = dist.read_text("RECORD")
            # 合法顶层模块是标识符，必然原样出现在 RECORD 路径中。
            # 仍检查所有分发，不能只检查声明的 wheel 而漏掉同名提供者。
            if record and required is not None and not any(name in record for name in required):
                continue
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
                if (not name or not name.isidentifier() or name in found
                        or required is not None and name not in required):
                    continue
                if not record or dist.locate_file(path).exists():
                    found.add(name)
            names = sorted(found)
        for name in names:
            if required is None or name in required:
                result.setdefault(name, []).append(dist)
    return _ModuleProviders(result)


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
    versions = {}
    for item in requirements:
        name = Requirement(item).name
        versions[canonicalize_name(name)] = metadata.version(name)
    modules = {}
    if scan is None:
        scan = {}
    required = scan.get("required_modules")
    if required is not None and not required.issuperset(manifest.imports):
        # 同轮复核涉及额外节点包时回到全量索引，不能漏检。
        scan.pop("required_modules")
        scan.pop("owners", None)
        required = None
    if manifest.imports and "owners" not in scan:
        scan["owners"] = _distribution_owners(required) if required is not None else _distribution_owners()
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


# 只复用两类纯检查的成功结果。安装指针、文件摘要、依赖来源和发布身份仍逐次核验。
_STATIC_LIMIT = 4096
_checked: set[bytes] = set()
_checked_lock = Lock()


def static_validation_snapshot() -> frozenset[bytes]:
    """复制本进程通过的静态检查摘要，仅经受管启动通道传递。"""
    with _checked_lock:
        return frozenset(_checked)


def inherit_static_validation(checked: frozenset[bytes]) -> None:
    """Worker 在读取当前受管包之前接收父进程快照，不读项目文件或用户参数。"""
    with _checked_lock:
        if len(checked) <= _STATIC_LIMIT:
            _checked.clear()
            _checked.update(checked)


def _remember(keys: set[bytes]) -> None:
    """只保留定长摘要，达到上限时回收，未命中时执行完整校验。"""
    if len(keys) > _STATIC_LIMIT:
        return
    with _checked_lock:
        if len(_checked) + len(keys) > _STATIC_LIMIT:
            _checked.clear()
        _checked.update(keys)


def _schema_key(schema: object) -> bytes:
    """元模式检查覆盖全部 JSON 内容，键与源码检查分开。"""
    document = json.dumps(schema, separators=(",", ":"), allow_nan=False).encode()
    return b"J" + sha256(document).digest()


def _property_rule_key(item: object) -> bytes:
    """仅标记 Draft 2020-12 的属性元模式检查。原声明及发布指纹始终保留完整值。"""
    if not isinstance(item, dict):
        return _schema_key(item)
    # 仅在本层区分规则与注解。标题和说明只约束字符串类型，default 和 const
    # 接受任意 JSON。不能递归删键，嵌套 properties 中可能真有同名业务字段。
    rule = item.copy()
    for name in ("title", "description"):
        if isinstance(rule.get(name), str):
            del rule[name]
    rule.pop("default", None)
    rule.pop("const", None)
    return b"F" + _schema_key(rule)


def _check_schema_part(schema: object) -> None:
    """按完整 JSON 检查元模式，引用图仍由每份文档独立校验。"""
    key = _schema_key(schema)
    if key in _checked:
        return
    pending = {key}
    properties = schema.get("properties") if isinstance(schema, dict) else None
    if isinstance(properties, dict):
        # Draft 2020-12 的 properties 逐项校验子模式。只剔除已通过的相同规则，
        # 原始文档的字段名、引用和展开上限已由 measure 全量检查。
        remaining = {}
        for name, item in properties.items():
            child = _property_rule_key(item)
            if child not in _checked and child not in pending:
                remaining[name] = item
                pending.add(child)
        schema = {**schema, "properties": remaining}
    Draft202012Validator.check_schema(schema)
    _remember(pending)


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
        # Draft 2020-12 的 $defs 是字符串到子模式的映射。上面已在完整文档上
        # 检查键、引用和展开规模。不同节点声明中的相同定义只需做一次元模式检查。
        for definition in definitions.values():
            _check_schema_part(definition)
        _check_schema_part({k: v for k, v in schema.items() if k != "$defs"})
    except SchemaError as error:
        raise ValueError("节点包 schema 无效") from error


def validate_sources(manifest: NodePackManifest, directory: Path) -> None:
    """核对所有源文件的显式导入，只允许本包相对引用、标准库、SDK 和声明的分发。"""
    allowed = frozenset(manifest.imports)
    modules = sorted(allowed)
    for record in manifest.files:
        if not record.file.endswith(".py"):
            continue
        content = (directory / record.file).read_bytes()
        # 路径决定相对导入深度，允许的模块随包变化，不能仅按源文件内容复用。
        identity = json.dumps([record.file, modules], separators=(",", ":")).encode()
        key = b"P" + sha256(identity + sha256(content).digest()).digest()
        if key not in _checked:
            _check_source(content, record.file, allowed)
            _remember({key})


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
