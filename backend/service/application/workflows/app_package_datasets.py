"""应用包只核验系统导出节点的固定范围。动态输入仍由正式导出服务校验。"""

from collections import Counter, defaultdict
from hashlib import file_digest
from types import SimpleNamespace

from pydantic import ValidationError

from backend.contracts.datasets.export import DatasetExportCreateRequestBody
from backend.contracts.datasets.sample_media import ENTRY_TYPES, SOURCE_ASSETS, Entry
from backend.contracts.workflows.app_package import DatasetExportScopeV1, PackageSample
from backend.service.application.datasets.content import content_access
from backend.service.application.datasets.exports.contracts import DatasetExportRequest
from backend.service.application.datasets.exports.formats.common import (
    _build_version_image_relative_path,
    sample_file,
)
from backend.service.application.datasets.exports.task_service import (
    check_export_selection,
    read_export_source,
)
from backend.service.application.datasets.exports.transfer_options import (
    validate_options,
)
from backend.service.application.errors import (
    InvalidRequestError,
    ResourceNotFoundError,
)

from .app_package_archive import digest


def _sample_identity(storage, version, row, categories):
    """按实际导出路径流式核验图像和掩膜，标注按类别语义比较，排除库内编号。"""
    sample = SimpleNamespace(**row)
    key = _build_version_image_relative_path(dataset_version=version, sample=sample)
    media = row["metadata"].get("sample_media") or {}
    # 点云主文件是原始 PLY，缩略图不参与匹配。
    files = [] if version.task_type == "point-cloud" else [key]
    for asset in SOURCE_ASSETS:
        if asset in media.get("assets", []):
            files.append(f"{key}.asset-{asset}")
    if not files:
        raise InvalidRequestError("selection.sample_ids 缺少点云源文件")
    hashes = []
    for name in files:
        try:
            path = sample_file(storage, sample, name)
        except InvalidRequestError as exc:
            raise InvalidRequestError(str(exc), details={"field": "selection.sample_ids"}) from exc
        with path.open("rb") as stream:
            hashes.append((name[len(key) :], file_digest(stream, "sha256").hexdigest()))
    annotations = []
    for item in row["annotations"]:
        semantic = {k: v for k, v in item.items() if k not in ("annotation_id", "metadata", "category_id")}
        category = categories.get(str(item["category_id"]))
        if item["category_id"] is not None and category is None:
            raise InvalidRequestError("selection.sample_ids 样本标注引用了不存在的类别")
        semantic["category"] = category
        annotations.append(digest(semantic))
    # 复用专用媒体契约中的真值、点位和单位，排除导入编号、源路径和派生预览。
    fields = ENTRY_TYPES.get(version.task_type, Entry).model_fields
    labels = {
        k: media[k]
        for k in fields.keys() - Entry.model_fields.keys() - {"image", *SOURCE_ASSETS}
        if k in media
    }
    return digest([hashes, row["width"], row["height"], labels, sorted(annotations)])


def _samples(catalog, storage, version, ids, categories, scope):
    """原编号摘要只用于区分重复图片，不能替代对图片内容的检查。"""
    if scope is None:
        proofs = {}
        for row in catalog.binding_samples(version.dataset_version_id, ids=ids):
            proofs[digest(row["sample_id"])] = PackageSample(
                file_name=row["file_name"],
                split=row["split"],
                sha256=_sample_identity(storage, version, row, categories),
            )
        if len(proofs) != len(ids):
            raise InvalidRequestError("selection.sample_ids 包含不属于当前版本的样本")
        return [digest(s) for s in ids], proofs

    proofs = scope.samples
    if set(ids) != set(proofs):
        raise InvalidRequestError("selection.sample_ids 缺少样本依据，请重新导出")
    groups = defaultdict(dict)
    for row in catalog.binding_samples(
        version.dataset_version_id, names={p.file_name for p in proofs.values()}
    ):
        groups[row["file_name"], row["split"]][digest(row["sample_id"])] = row

    mapped, matches = [], {}
    for token in ids:
        proof = proofs[token]
        pair = proof.file_name, proof.split
        group = groups[pair]
        # 同一库内先检查指定行，不读取碰巧同名但未选中的图片。
        if token in group:
            row = group[token]
            found = (
                [row["sample_id"]]
                if _sample_identity(storage, version, row, categories) == proof.sha256
                else []
            )
        else:
            if pair not in matches:
                matches[pair] = defaultdict(list)
                for row in group.values():
                    fingerprint = _sample_identity(storage, version, row, categories)
                    matches[pair][fingerprint].append(row["sample_id"])
            found = matches[pair][proof.sha256]
        if len(found) != 1 or found[0] in mapped:
            raise InvalidRequestError(
                f"selection.sample_ids 样本 {proof.file_name} 缺失、内容变化或匹配不唯一"
            )
        mapped.append(found[0])
    return mapped, proofs


def _map_categories(params, scope, categories):
    """显式选择按源名称重绑并保序。整表导出要求类别表一致，不能改写为子集。"""
    source = scope.categories
    ids = params.get("source_category_ids")
    if ids is None and source != categories:
        raise InvalidRequestError("source_category_ids 整体类别名称或顺序不一致")
    counts = Counter(source.values())
    target = defaultdict(list)
    for key, name in categories.items():
        target[name].append(int(key))

    def lookup(key, field):
        name = source.get(str(key))
        if not name or len(target[name]) != 1 or counts[name] != 1:
            raise InvalidRequestError(f"{field} 类别 {key}（{name or '未知'}）缺失或名称不唯一")
        return target[name][0]

    if ids is not None:
        params["source_category_ids"] = [lookup(k, "source_category_ids") for k in ids]
    selection = params.get("selection")
    if selection and selection.get("category_id") is not None:
        selection["category_id"] = lookup(selection["category_id"], "selection.category_id")


def _options(params):
    """仅绑定影响导出范围的选项，避免把项目编号或展示名称带入摘要。"""
    return digest(
        {
            k: params.get(k)
            for k in (
                "format_id",
                "category_names",
                "source_category_ids",
                "included_splits",
                "include_test_split",
                "selection",
                "annotation_handoff",
            )
        }
    )


def _request(project, params):
    """保持与工作台及系统节点相同的请求默认值和选择规则。"""
    body = DatasetExportCreateRequestBody.model_validate({**params, "project_id": project})
    return DatasetExportRequest(**body.model_dump(exclude={"display_name"}))


def check_dataset_export(service, location, node_id, params, scope=None):
    """在导出、预览和提交时重读当前版本。只修改待提交的参数副本。"""
    try:
        if scope and scope.options_sha256 != _options(params):
            raise InvalidRequestError("selection 导出范围与清单不一致，请重新导出")
        request = _request(service.project, params)
        storage = service.versions.dataset_storage
        with (
            content_access(storage, request.dataset_version_id),
            service.versions._open_unit_of_work() as unit,
        ):
            catalog = unit.dataset_catalog
            version = read_export_source(catalog, request)
            categories = {str(c.category_id): c.name for c in version.categories}
            if scope:
                _map_categories(params, scope, categories)
            samples = {}
            selection = params.get("selection")
            if selection and selection["mode"] == "ids":
                selection["sample_ids"], samples = _samples(
                    catalog,
                    storage,
                    version,
                    selection["sample_ids"],
                    categories,
                    scope,
                )
            if scope:
                request = _request(service.project, params)
            validate_options(request, version)
            splits = check_export_selection(catalog, request)
            if scope and request.included_splits and list(splits) != scope.splits:
                raise InvalidRequestError("included_splits 所选样本的有效划分发生变化")
            pose = ""
            if version.task_type == "pose":
                schemas = version.metadata.get("pose_category_schemas") or {}
                order = request.source_category_ids or tuple(int(k) for k in categories)
                counts = catalog.pose_point_counts(
                    request.dataset_version_id, request.selection, splits, order
                )
                if request.format_id == "yolo-pose-v1" and len(set(counts.values())) > 1:
                    raise InvalidRequestError("YOLO pose 全部标注必须使用一致的关键点数量")
                pose = digest(
                    [
                        version.metadata.get("keypoint_flip_indices"),
                        [(schemas.get(str(i)), counts.get(i)) for i in order],
                    ]
                )
                if scope and scope.pose != pose:
                    raise InvalidRequestError("source_category_ids 关键点定义或顺序不一致")
            return DatasetExportScopeV1(
                node_id=node_id,
                categories=categories,
                splits=list(splits),
                pose=pose,
                samples=samples,
                options_sha256=_options(params),
            )
    except ValidationError as exc:
        field = ".".join(map(str, exc.errors()[0]["loc"]))
        raise InvalidRequestError(f"{location}.{field} 数据集导出参数无效") from exc
    except (InvalidRequestError, ResourceNotFoundError) as exc:
        details = exc.details or {}
        field = "format_id" if "format_id" in details else details.get("field")
        prefix = f"{location}.{field}" if field else location
        raise InvalidRequestError(f"{prefix} · {exc}") from exc
    except OSError as exc:
        raise InvalidRequestError(f"{location}.selection.sample_ids 无法读取样本图片或掩膜") from exc
