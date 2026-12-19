"""MVTec AD 单品类 / 多 SKU 异常数据集导入导出与预训练目录登记测试。"""

from __future__ import annotations

import json
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import numpy as np
import pytest
from PIL import Image

from backend.contracts.datasets.dataset_formats import (
    AMVISION_ANOMALY_DATASET_FORMAT,
    MVTEC_ANOMALY_DATASET_FORMAT,
    get_dataset_format_specification,
    resolve_dataset_format_id,
)
from backend.service.application.datasets.exports.contracts import DatasetExportRequest
from backend.service.application.datasets.exports.formats.mvtec_anomaly import (
    build_mvtec_anomaly_manifest,
)
from backend.service.application.datasets.exports.service import (
    SqlAlchemyDatasetExporter,
)
from backend.service.application.datasets.imports.contracts import DatasetImportRequest
from backend.service.application.datasets.imports.formats.mvtec_anomaly import (
    looks_like_mvtec_anomaly_dataset,
    parse_mvtec_anomaly,
)
from backend.service.application.datasets.imports.formats.sample_media import (
    asset_path,
    parse_sample_media,
)
from backend.service.application.datasets.imports.service import (
    SqlAlchemyDatasetImportService,
)
from backend.service.application.datasets.workspace_analysis import image_path
from backend.service.application.errors import InvalidRequestError
from backend.service.application.models.catalog.anomaly_pretrained_catalog import (
    AnomalyPretrainedModelCatalogSeeder,
)
from backend.service.domain.models.anomaly_model_spec import (
    ANOMALY_PRETRAINED_ASSET_SPECS,
    ANOMALY_PRETRAINED_CATALOG_ROOT,
)
from backend.service.infrastructure.db.schema import initialize_database_schema
from backend.service.infrastructure.db.session import DatabaseSettings, SessionFactory
from backend.service.infrastructure.db.unit_of_work import SqlAlchemyUnitOfWork
from backend.service.infrastructure.object_store.local_dataset_storage import (
    DatasetStorageSettings,
    LocalDatasetStorage,
)


def _png_bytes(width: int = 32, height: int = 24, *, color: tuple[int, int, int] = (120, 130, 140)) -> bytes:
    """生成测试用 RGB PNG 字节。"""

    image = Image.new("RGB", (width, height), color)
    buf = BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


def _mask_bytes(width: int = 32, height: int = 24, *, has_defect: bool = True) -> bytes:
    """生成测试用单通道二值 PNG 掩膜字节。"""

    arr = np.zeros((height, width), dtype=np.uint8)
    if has_defect:
        arr[4:12, 6:16] = 255
    buf = BytesIO()
    Image.fromarray(arr, mode="L").save(buf, format="PNG")
    return buf.getvalue()


def _build_zip_bytes(entries: dict[str, bytes]) -> bytes:
    """将内存路径映射打包为 ZIP 字节。"""

    buf = BytesIO()
    with ZipFile(buf, "w") as archive:
        for rel_path, payload in entries.items():
            archive.writestr(rel_path, payload)
    return buf.getvalue()


def _create_import_export_env(tmp_path: Path):
    """创建隔离的 SQLite 与本地对象存储环境。"""

    db_path = tmp_path / "anomaly_datasets.db"
    factory = SessionFactory(DatabaseSettings(url=f"sqlite+pysqlite:///{db_path.as_posix()}"))
    initialize_database_schema(factory)
    storage = LocalDatasetStorage(DatasetStorageSettings(root_dir=tmp_path / "storage"))
    import_service = SqlAlchemyDatasetImportService(session_factory=factory, dataset_storage=storage)
    export_service = SqlAlchemyDatasetExporter(session_factory=factory, dataset_storage=storage)
    return factory, storage, import_service, export_service


def test_mvtec_format_registered_in_dataset_format_registry() -> None:
    """验证 mvtec-anomaly-v1 与 amvision-anomaly-v1 均已正式登记。"""

    spec = get_dataset_format_specification(MVTEC_ANOMALY_DATASET_FORMAT)
    assert spec is not None
    assert spec.family == "mvtec"
    assert spec.task_type == "anomaly"
    assert spec.import_enabled is True
    assert spec.export_enabled is True
    assert resolve_dataset_format_id(family="mvtec", task_type="anomaly", require_import=True) == MVTEC_ANOMALY_DATASET_FORMAT
    assert resolve_dataset_format_id(family="amvision-media", task_type="anomaly", require_import=True) == AMVISION_ANOMALY_DATASET_FORMAT


def test_single_sku_mvtec_import_and_roundtrip_export(tmp_path: Path) -> None:
    """验证单品类 MVTec ZIP 自动识别导入，以及 mvtec-anomaly-v1 / amvision-anomaly-v1 往返导出一致。"""

    factory, storage, import_service, export_service = _create_import_export_env(tmp_path)
    try:
        zip_bytes = _build_zip_bytes(
            {
                "bottle/train/good/000.png": _png_bytes(32, 24),
                "bottle/train/good/001.png": _png_bytes(32, 24),
                "bottle/test/good/002.png": _png_bytes(32, 24),
                "bottle/test/scratch/003.png": _png_bytes(32, 24),
                "bottle/ground_truth/scratch/003_mask.png": _mask_bytes(32, 24, has_defect=True),
            }
        )
        result = import_service.import_dataset(
            DatasetImportRequest(
                project_id="project-1",
                dataset_id="ds-bottle",
                package_file_name="bottle.zip",
                task_type="anomaly",
                format_type=None,
            ),
            package_file=BytesIO(zip_bytes),
        )
        assert result.dataset_import.format_type == "mvtec"
        assert result.sample_count == 4
        assert set(result.split_names) == {"train", "test"}

        samples = result.dataset_version.samples
        by_name = {s.file_name: s for s in samples}
        assert by_name["000.png"].metadata["sample_media"]["label"] == "normal"
        assert by_name["000.png"].metadata["sample_media"]["category"] == "bottle"
        assert by_name["003.png"].metadata["sample_media"]["label"] == "anomaly"
        assert by_name["003.png"].metadata["sample_media"]["defect"] == "scratch"
        assert set(by_name["003.png"].metadata["sample_media"]["assets"]) == {"mask", "mask-preview"}

        # 导出为 mvtec-anomaly-v1 并重新解析验证往返一致。
        mvtec_export = export_service.export_dataset(
            DatasetExportRequest(
                project_id="project-1",
                dataset_id="ds-bottle",
                dataset_version_id=result.dataset_version.dataset_version_id,
                format_id=MVTEC_ANOMALY_DATASET_FORMAT,
                include_test_split=True,
            )
        )
        assert mvtec_export.sample_count == 4
        export_root = storage.resolve(mvtec_export.export_path)
        assert (export_root / "manifest.json").is_file()
        assert (export_root / "ground_truth" / "scratch" / "003_mask.png").is_file()
        assert looks_like_mvtec_anomaly_dataset(export_root) is True
        reparsed = parse_mvtec_anomaly(
            export_root,
            DatasetImportRequest("project-1", "ds-bottle", "reimport.zip", "anomaly"),
        )
        assert len(reparsed.samples) == 4
        anomaly_reparsed = [s for s in reparsed.samples if s.sample.metadata["sample_media"]["label"] == "anomaly"]
        assert len(anomaly_reparsed) == 1
        assert asset_path(anomaly_reparsed[0].source_image_path, "mask").is_file()

        # 同时验证可无缝导出为平台原生 amvision-anomaly-v1。
        native_export = export_service.export_dataset(
            DatasetExportRequest(
                project_id="project-1",
                dataset_id="ds-bottle",
                dataset_version_id=result.dataset_version.dataset_version_id,
                format_id=AMVISION_ANOMALY_DATASET_FORMAT,
                include_test_split=True,
            )
        )
        native_root = storage.resolve(native_export.export_path)
        reparsed_native = parse_sample_media(
            native_root,
            DatasetImportRequest("project-1", "ds-bottle", "native.zip", "anomaly"),
        )
        assert len(reparsed_native.samples) == 4
    finally:
        factory.engine.dispose()


def test_multi_sku_mvtec_import_and_roundtrip_export(tmp_path: Path) -> None:
    """验证多 SKU MVTec ZIP 正确保留各 SKU category 与缺陷 defect 子类。"""

    factory, storage, import_service, export_service = _create_import_export_env(tmp_path)
    try:
        zip_bytes = _build_zip_bytes(
            {
                "screw/train/good/s0.png": _png_bytes(32, 24),
                "screw/test/bent/s1.png": _png_bytes(32, 24),
                "screw/ground_truth/bent/s1_mask.png": _mask_bytes(32, 24, has_defect=True),
                "nut/train/good/n0.png": _png_bytes(32, 24),
                "nut/val/good/n1.png": _png_bytes(32, 24),
                "nut/test/crack/n2.png": _png_bytes(32, 24),
                "nut/ground_truth/crack/n2.png": _mask_bytes(32, 24, has_defect=True),
            }
        )
        result = import_service.import_dataset(
            DatasetImportRequest(
                project_id="project-1",
                dataset_id="ds-multi-sku",
                package_file_name="multi.zip",
                task_type="anomaly",
                format_type="mvtec",
            ),
            package_file=BytesIO(zip_bytes),
        )
        assert result.sample_count == 5
        assert set(result.split_names) == {"train", "val", "test"}
        sku_set = {s.metadata["sample_media"]["category"] for s in result.dataset_version.samples}
        assert sku_set == {"screw", "nut"}
        defect_set = {
            s.metadata["sample_media"].get("defect")
            for s in result.dataset_version.samples
            if s.metadata["sample_media"]["label"] == "anomaly"
        }
        assert defect_set == {"bent", "crack"}

        exported = export_service.export_dataset(
            DatasetExportRequest(
                project_id="project-1",
                dataset_id="ds-multi-sku",
                dataset_version_id=result.dataset_version.dataset_version_id,
                format_id=MVTEC_ANOMALY_DATASET_FORMAT,
                include_test_split=True,
            )
        )
        export_root = storage.resolve(exported.export_path)
        assert (export_root / "screw" / "ground_truth" / "bent" / "s1_mask.png").is_file()
        assert (export_root / "nut" / "ground_truth" / "crack" / "n2_mask.png").is_file()
    finally:
        factory.engine.dispose()


def test_mvtec_train_only_zip_preserves_single_split(tmp_path: Path) -> None:
    """单目录外层可移除，唯一的 train/good 划分必须保留。"""
    factory, _, importer, _ = _create_import_export_env(tmp_path)
    try:
        result = importer.import_dataset(
            DatasetImportRequest("project-1", "ds-train", "train.zip", "anomaly"),
            package_file=BytesIO(_build_zip_bytes({"bottle/train/good/000.png": _png_bytes()})),
        )
        (sample,) = result.dataset_version.samples
        assert sample.split == "train"
        assert sample.metadata["sample_media"]["category"] == "bottle"
        assert sample.metadata["sample_media"]["label"] == "normal"
    finally:
        factory.engine.dispose()


def test_mvtec_reimport_preserves_sku_and_distinct_masks(tmp_path: Path) -> None:
    """同一 SKU 下不同划分的同名图和 _mask 同名图不能共享缺陷掩膜。"""
    factory, storage, importer, exporter = _create_import_export_env(tmp_path)
    try:
        samples = []
        entries = {}
        for split, name in (("train", "000.png"), ("val", "000.png"), ("test", "000_mask.png")):
            path = f"{split}/{name}"
            entries[path] = _png_bytes()
            samples.append({
                "id": split, "split": split, "image": path, "category": "bottle",
                "defect": "scratch", "label": "anomaly",
            })
            if split != "test":
                samples[-1]["mask"] = f"{split}/mask.png"
                entries[f"{split}/mask.png"] = _mask_bytes(width=32, has_defect=split == "train")
        entries["samples.json"] = json.dumps({
            "format_id": "amvision.sample-media.v1", "task_type": "anomaly", "samples": samples,
        }).encode()
        source = importer.import_dataset(
            DatasetImportRequest("project-1", "ds-source", "native.zip", "anomaly"),
            package_file=BytesIO(_build_zip_bytes(entries)),
        )
        exported = exporter.export_dataset(
            DatasetExportRequest(
                project_id="project-1", dataset_id="ds-source",
                dataset_version_id=source.dataset_version.dataset_version_id,
                format_id=MVTEC_ANOMALY_DATASET_FORMAT, include_test_split=True,
            )
        )
        root = storage.resolve(exported.export_path)
        files = {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}
        assert len([path for path in files if path.startswith("ground_truth/")]) == 2
        result = importer.import_dataset(
            DatasetImportRequest("project-1", "ds-restored", "mvtec.zip", "anomaly"),
            package_file=BytesIO(_build_zip_bytes(files)),
        )
        assert result.sample_count == 3
        for sample in result.dataset_version.samples:
            media = sample.metadata["sample_media"]
            assert (media["category"], media["defect"], media["label"]) == ("bottle", "scratch", "anomaly")
            assert ("mask" in media["assets"]) == (sample.split != "test")
            if sample.split != "test":
                path = image_path(storage, result.dataset_version, sample)
                with Image.open(asset_path(path, "mask")) as mask:
                    assert mask.getpixel((8, 6)) == (255 if sample.split == "train" else 0)
    finally:
        factory.engine.dispose()


def test_mvtec_rejects_good_as_defect_name() -> None:
    """拒绝导出会被 MVTec 误判为正常的异常目录。"""
    sample = SimpleNamespace(
        sample_id="ng", file_name="ng.png",
        metadata={"sample_media": {"label": "anomaly", "defect": "Good"}},
    )
    with pytest.raises(InvalidRequestError, match="good"):
        build_mvtec_anomaly_manifest(
            dataset_version=SimpleNamespace(dataset_version_id="version"),
            split_samples=(("test", (sample,)),), category_names=(), metadata={},
        )


def test_mvtec_rejects_mismatched_mask_size_and_normal_nonempty_mask(tmp_path: Path) -> None:
    """验证异常掩膜尺寸错配与正常样本非空掩膜会被严格拒绝。"""

    bad_size_root = tmp_path / "bad_size"
    (bad_size_root / "train" / "good").mkdir(parents=True)
    (bad_size_root / "test" / "scratch").mkdir(parents=True)
    (bad_size_root / "ground_truth" / "scratch").mkdir(parents=True)
    (bad_size_root / "train" / "good" / "ok.png").write_bytes(_png_bytes(32, 24))
    (bad_size_root / "test" / "scratch" / "ng.png").write_bytes(_png_bytes(32, 24))
    (bad_size_root / "ground_truth" / "scratch" / "ng_mask.png").write_bytes(_mask_bytes(16, 16))

    with pytest.raises(InvalidRequestError, match="尺寸"):
        parse_mvtec_anomaly(
            bad_size_root,
            DatasetImportRequest("project-1", "ds-bad", "bad.zip", "anomaly"),
        )

    normal_root = tmp_path / "bad_normal"
    (normal_root / "train" / "good").mkdir(parents=True)
    (normal_root / "ground_truth" / "good").mkdir(parents=True)
    (normal_root / "train" / "good" / "ok.png").write_bytes(_png_bytes())
    (normal_root / "ground_truth" / "good" / "ok_mask.png").write_bytes(_mask_bytes())
    with pytest.raises(InvalidRequestError, match="正常样本"):
        parse_mvtec_anomaly(
            normal_root,
            DatasetImportRequest("project-1", "ds-bad", "bad.zip", "anomaly"),
        )


def test_anomaly_pretrained_catalog_seeder_is_idempotent_and_skips_missing(tmp_path: Path) -> None:
    """验证预训练目录登记器在部分权重存在时幂等登记且缺失权重安全跳过。"""

    db_path = tmp_path / "seeder.db"
    factory = SessionFactory(DatabaseSettings(url=f"sqlite+pysqlite:///{db_path.as_posix()}"))
    initialize_database_schema(factory)
    storage = LocalDatasetStorage(DatasetStorageSettings(root_dir=tmp_path / "storage"))
    try:
        runtime = SimpleNamespace(session_factory=factory, dataset_storage=storage)
        seeder = AnomalyPretrainedModelCatalogSeeder()
        # 明确创建空目录，避免缺失目录触发开发机默认离线权重回退。
        storage.resolve(ANOMALY_PRETRAINED_CATALOG_ROOT).mkdir(parents=True, exist_ok=True)
        seeder.seed(runtime)

        # 写入第一批其中两个模拟权重文件
        for spec in ANOMALY_PRETRAINED_ASSET_SPECS[:2]:
            target = storage.resolve(f"{ANOMALY_PRETRAINED_CATALOG_ROOT}/{spec.weight_relative_path}")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"stub-weights")

        seeder.seed(runtime)
        seeder.seed(runtime)  # 重复执行幂等

        uow = SqlAlchemyUnitOfWork(factory.create_session())
        try:
            models = uow.models.list_models(task_type="anomaly")
            versions = [
                version
                for model in models
                for version in uow.models.list_model_versions(model_id=model.model_id)
            ]
        finally:
            uow.close()
        # PatchCore 和 GLASS 共用骨干，按可用文件对应的所有版本核对幂等性。
        available = {spec.weight_relative_path for spec in ANOMALY_PRETRAINED_ASSET_SPECS[:2]}
        expected_ids = {
            spec.model_version_id
            for spec in ANOMALY_PRETRAINED_ASSET_SPECS
            if spec.weight_relative_path in available
        }
        assert len(versions) == len(expected_ids)
        assert {v.model_version_id for v in versions} == expected_ids
    finally:
        factory.engine.dispose()
