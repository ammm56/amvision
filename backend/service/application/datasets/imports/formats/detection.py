"""数据集导入格式识别逻辑。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TypedDict

from backend.contracts.datasets.dataset_formats import get_dataset_format_specification
from backend.service.application.errors import (
    InvalidRequestError,
    UnsupportedDatasetFormatError,
)
from backend.service.domain.datasets.dataset_import import (
    IMPLEMENTED_DATASET_IMPORT_FORMAT_TYPES_BY_TASK_TYPE,
    DatasetFormatType,
    DatasetImportTaskType,
)


class DatasetExportMetadata(TypedDict, total=False):
    """导入所需的格式、任务与有序类别，不沿用导出端路径。"""

    format_id: str
    task_type: str
    category_names: list[str]
    single_sku_name: str


class DatasetImportFormatDetectorMixin:
    """按格式拆分的数据集导入解析逻辑。"""

    def _read_export_manifest(self, dataset_root: Path) -> DatasetExportMetadata:
        """识别本项目的版本化导出清单，不使用源环境中的绝对路径或对象键。"""
        path = dataset_root / "manifest.json"
        if not path.is_file():
            return {}
        try:
            manifest = json.loads(self._read_import_text(path, file_kind="metadata", encoding="utf-8-sig"))
        except (json.JSONDecodeError, UnicodeDecodeError) as error:
            raise InvalidRequestError("数据集 manifest.json 解析失败") from error
        if not isinstance(manifest, dict):
            return {}
        format_id = str(manifest.get("format_id") or "")
        spec = get_dataset_format_specification(format_id)
        if spec is None:
            if format_id.startswith(("amvision.", "imagenet-", "dota-", "coco-", "yolo-", "voc-", "mvtec-")):
                raise UnsupportedDatasetFormatError("不支持此数据集清单格式", details={"format_id": format_id})
            return {}
        names = manifest.get("category_names", [])
        if (
            not isinstance(names, list)
            or any(not isinstance(name, str) or not name.strip() for name in names)
            or len(set(names)) != len(names)
        ):
            raise InvalidRequestError("数据集清单中的类别名称无效或重复")
        metadata = DatasetExportMetadata(
            format_id=format_id,
            task_type=manifest.get("task_type", spec.task_type),
            category_names=names,
        )
        if spec.family == "mvtec" and manifest.get("sku_layout") == "single-sku":
            skus = manifest.get("sku_names")
            if not isinstance(skus, list) or len(skus) != 1 or not isinstance(skus[0], str) or not skus[0].strip():
                raise InvalidRequestError("单品类 MVTec 清单需要一个有效的 SKU 名称")
            metadata["single_sku_name"] = skus[0].strip()
        return metadata

    def _detect_format(
        self,
        *,
        dataset_root: Path,
        requested_format_type: DatasetFormatType | None,
        task_type: DatasetImportTaskType,
        export_manifest: DatasetExportMetadata | None = None,
    ) -> DatasetFormatType:
        """根据目录签名识别导入内容格式。

        参数：
        - dataset_root：解压后的数据集根目录。
        - requested_format_type：显式指定的格式类型。
        - task_type：当前导入请求的任务类型。
        - export_manifest：已读取的导出清单，未传入时从目录读取。

        返回：
        - 识别出的格式类型。
        """

        if export_manifest is None:
            export_manifest = self._read_export_manifest(dataset_root)
        spec = get_dataset_format_specification(str(export_manifest.get("format_id") or ""))
        if spec is not None:
            # ImageNet、DOTA、YOLO OBB 都可能含 annotations/*.json，不能据此推断为 COCO。
            if (
                not spec.import_enabled
                or task_type != spec.task_type
                or export_manifest.get("task_type", spec.task_type) != spec.task_type
                or requested_format_type not in (None, spec.family)
            ):
                raise InvalidRequestError(
                    f"导入任务或格式与清单不一致，{spec.format_id} 需要 {spec.task_type} / {spec.family}",
                    details={"task_type": task_type, "format_type": requested_format_type, "format_id": spec.format_id},
                )
            # 后续仍由对应的解析器校验目录、图片和标注。
            return spec.family
        supported_format_types = IMPLEMENTED_DATASET_IMPORT_FORMAT_TYPES_BY_TASK_TYPE[task_type]
        if supported_format_types == ("amvision-media",):
            if requested_format_type not in (None, "amvision-media") or not (dataset_root / "samples.json").is_file():
                raise InvalidRequestError("此任务需要含 samples.json 的专用样本 ZIP")
            return "amvision-media"
        candidates: list[DatasetFormatType] = []
        if (dataset_root / "samples.json").is_file():
            candidates.append("amvision-media")
        if "mvtec" in supported_format_types or requested_format_type == "mvtec":
            from .mvtec_anomaly import looks_like_mvtec_anomaly_dataset

            if looks_like_mvtec_anomaly_dataset(dataset_root):
                candidates.append("mvtec")
        if self._collect_coco_manifest_paths(dataset_root):
            candidates.append("coco")

        if self._looks_like_voc_dataset(dataset_root):
            candidates.append("voc")
        if self._looks_like_yolo_dataset(dataset_root):
            candidates.append("yolo")
        if self._looks_like_imagenet_dataset(dataset_root):
            candidates.append("imagenet")
        if self._looks_like_dota_dataset(dataset_root):
            candidates.append("dota")

        supported_candidates = [
            candidate for candidate in candidates if candidate in supported_format_types
        ]
        task_exclusive_mismatches: list[DatasetFormatType] = []
        if "imagenet" in candidates and task_type != "classification" and "mvtec" not in supported_candidates:
            task_exclusive_mismatches.append("imagenet")
        if "dota" in candidates and task_type != "obb":
            task_exclusive_mismatches.append("dota")

        if requested_format_type is not None:
            if requested_format_type not in candidates:
                raise InvalidRequestError(
                    "导入包结构与 format_type 不匹配",
                    details={
                        "format_type": requested_format_type,
                        "detected_candidates": candidates,
                    },
                )
            return requested_format_type

        if task_exclusive_mismatches:
            raise InvalidRequestError(
                "导入包识别结果与 task_type 不匹配",
                details={
                    "task_type": task_type,
                    "detected_candidates": task_exclusive_mismatches,
                    "supported_format_types": list(supported_format_types),
                },
            )
        if len(supported_candidates) == 1:
            return supported_candidates[0]
        if len(supported_candidates) > 1:
            raise InvalidRequestError(
                "导入包命中了多个候选格式，需要显式指定 format_type",
                details={
                    "task_type": task_type,
                    "detected_candidates": supported_candidates,
                    "supported_format_types": list(supported_format_types),
                },
            )
        if not candidates:
            raise UnsupportedDatasetFormatError(
                "当前只支持 COCO、Pascal VOC、YOLO、ImageNet classification 和 DOTA OBB",
                details={"dataset_root": str(dataset_root)},
            )

        raise InvalidRequestError(
            "导入包识别结果与 task_type 不匹配",
            details={
                "task_type": task_type,
                "detected_candidates": candidates,
                "supported_format_types": list(supported_format_types),
            },
        )
