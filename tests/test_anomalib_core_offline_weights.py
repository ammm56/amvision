"""Anomalib core 离线权重加载、依赖隔离与 6 项稳定性补丁测试。"""

from __future__ import annotations

import socket
import sys
from pathlib import Path

import pytest
import torch

from backend.service.application.models.anomalib_core.models import (
    AnomalyVFM,
    AnomalyVFMModel,
    Dinomaly,
    DinomalyModel,
    EfficientAd,
    EfficientAdModel,
    FoundAD,
    FoundADModel,
    Fre,
    FREModel,
    Glass,
    GlassModel,
    InpFormer,
    InpFormerModel,
    MHPatchcore,
    MHPatchcoreModel,
    Patchcore,
    PatchcoreModel,
    Supersimplenet,
    SupersimplenetModel,
)
from backend.service.application.models.anomalib_core.models.image.glass.dtd_cache import (
    ensure_local_dtd_extracted,
)
from backend.service.application.models.anomalib_core.offline_weights import (
    load_local_backbone_weights,
)
from backend.service.domain.models.anomaly_model_spec import (
    ANOMALY_PRETRAINED_ASSET_SPECS,
    GLASS_DTD_ARCHIVE_REL,
)

LOCAL_PRETRAINED_ROOT = Path("data/files/models/pretrained/anomaly")


def test_anomalib_core_avoids_forbidden_third_party_imports() -> None:
    """验证导入 anomalib_core 及其全部 10 个异常检测模型不会引入已裁剪依赖。"""

    for symbol in (
        Patchcore,
        MHPatchcore,
        EfficientAd,
        Supersimplenet,
        Dinomaly,
        InpFormer,
        Fre,
        FoundAD,
        AnomalyVFM,
        Glass,
    ):
        assert symbol is not None
    for forbidden in ("FrEIA", "omegaconf", "jsonargparse"):
        assert forbidden not in sys.modules, f"不应导入已裁剪依赖: {forbidden}"
    vfm_source = Path(
        "backend/service/application/models/anomalib_core/models/image/anomalyvfm/torch_model.py"
    ).read_text(encoding="utf-8")
    assert "from huggingface_hub" not in vfm_source
    assert "import huggingface_hub" not in vfm_source
    assert "hf_hub_download" not in vfm_source


def test_offline_loader_rejects_missing_path_and_missing_keys(tmp_path: Path) -> None:
    """验证缺失本地路径或缺失核心骨干键时严格抛出 ValueError。"""

    with pytest.raises(ValueError, match="pretrained_weights_path"):
        PatchcoreModel(layers=["layer2", "layer3"], pre_trained=True, pretrained_weights_path=None)

    with pytest.raises(ValueError, match="找不到本地权重文件"):
        PatchcoreModel(
            layers=["layer2", "layer3"],
            pre_trained=True,
            pretrained_weights_path=tmp_path / "does-not-exist.pth",
        )

    with pytest.raises(ValueError, match="pretrained_weights_path"):
        InpFormerModel(
            encoder_name="vit_small_patch14_reg4_dinov2",
            pre_trained=True,
            pretrained_weights_path=None,
        )

    with pytest.raises(ValueError, match="pretrained_weights_path"):
        FREModel(
            backbone="resnet50.a1_in1k",
            layer="layer3",
            pre_trained=True,
            pretrained_weights_path=None,
        )

    with pytest.raises(ValueError, match="pretrained_weights_path"):
        FoundADModel(
            encoder_name="vit_small_patch14_dinov2.lvd142m",
            pre_trained=True,
            pretrained_weights_path=None,
        )

    with pytest.raises(ValueError, match="weights_path"):
        AnomalyVFMModel(weights_path=None, load_weights=True)

    with pytest.raises(ValueError, match="找不到 AnomalyVFM 本地权重文件"):
        AnomalyVFMModel(weights_path=tmp_path / "missing.safetensors", load_weights=True)

    with pytest.raises(ValueError, match="pretrained_weights_path"):
        GlassModel(
            backbone="wide_resnet50_2",
            pre_trained=True,
            pretrained_weights_path=None,
        )

    with pytest.raises(ValueError, match="找不到本地 DTD 纹理压缩包"):
        ensure_local_dtd_extracted(tmp_path / "missing-dtd.tar.gz", tmp_path / "dtd_cache")

    broken_path = tmp_path / "incomplete.pth"
    torch.save({"unrelated.weight": torch.zeros(2, 2)}, broken_path)
    linear = torch.nn.Linear(4, 2)
    with pytest.raises(ValueError, match="缺少核心骨干参数"):
        load_local_backbone_weights(linear, broken_path, strict_backbone=True)


def test_patch_specific_stability_fixes() -> None:
    """验证 PatchCore 设备对齐、MH-PatchCore 去 float64、EfficientAD 降级与防除零、Dinomaly topk。"""

    # 1. EfficientAd: batch_imagenet=None 可正常计算训练损失，且 qb == qa 不产生 NaN/Inf
    eff = EfficientAdModel(model_size="small", teacher_out_channels=16)
    x = torch.rand(1, 3, 256, 256)
    eff.train()
    loss_st, loss_ae, loss_stae = eff(batch=x, batch_imagenet=None)
    assert torch.isfinite(loss_st) and torch.isfinite(loss_ae) and torch.isfinite(loss_stae)

    eff.eval()
    eff.quantiles["qa_st"].data.fill_(1.0)
    eff.quantiles["qb_st"].data.fill_(1.0)
    eff.quantiles["qa_ae"].data.fill_(1.0)
    eff.quantiles["qb_ae"].data.fill_(1.0)
    out = eff(batch=x, normalize=True)
    assert out.anomaly_map.shape == (1, 1, 256, 256)
    assert torch.isfinite(out.anomaly_map).all()
    assert torch.isfinite(out.pred_score).all()

    # 2. MH-PatchCore: _compute_anomaly_score 不再强制使用 float64
    from backend.service.application.models.anomalib_core.models.image.mh_patchcore.torch_model import (
        _compute_anomaly_score,
    )

    patch_scores = torch.rand(2, 16, dtype=torch.float32)
    locations = torch.randint(0, 8, (2, 16))
    embeddings = torch.rand(32, 12, dtype=torch.float32)
    memory_bank = torch.rand(8, 12, dtype=torch.float32)
    score = _compute_anomaly_score(patch_scores, locations, embeddings, memory_bank, num_neighbors=4)
    assert score.dtype == torch.float32
    assert score.shape == (2,)
    assert torch.isfinite(score).all()

    # 3. PatchCore: compute_anomaly_score 在 CPU 上行为正常且无设备错配
    pc = PatchcoreModel(layers=["layer2", "layer3"], pre_trained=False, num_neighbors=3)
    pc.memory_bank = torch.rand(12, 8)
    pc_scores = torch.rand(2, 6)
    pc_locs = torch.randint(0, 12, (2, 6))
    pc_emb = torch.rand(12, 8)
    pc_out = pc.compute_anomaly_score(pc_scores, pc_locs, pc_emb)
    assert pc_out.shape == (2,)
    assert torch.isfinite(pc_out).all()

    # 4. Dinomaly 默认预处理强制整图 392x392 且校验 14 倍数
    pre = Dinomaly.configure_pre_processor()
    assert pre(torch.rand(1, 3, 200, 300)).shape == (1, 3, 392, 392)
    with pytest.raises(ValueError, match="14"):
        Dinomaly.configure_pre_processor(image_size=(256, 256))


def test_batch2_patch_specific_stability_fixes(tmp_path: Path) -> None:
    """验证第二批 10 项离线与稳定性补丁：INP-Former、FRE、FoundAD、AnomalyVFM、GLASS。"""

    # 1. INP-Former: large 目标层索引、矩形 14 倍数输入、loss 防除零与默认预处理
    inp_large = InpFormerModel(
        encoder_name="vit_large_patch14_reg4_dinov2",
        pre_trained=False,
    ).eval()
    assert inp_large.target_layers == [4, 6, 8, 10, 12, 14, 16, 18]

    inp_small = InpFormerModel(
        encoder_name="vit_small_patch14_reg4_dinov2",
        pre_trained=False,
    ).eval()
    x_rect = torch.rand(1, 3, 224, 308)
    with torch.no_grad():
        inp_out = inp_small(x_rect)
    assert inp_out.pred_score.shape == (1,)
    assert inp_out.anomaly_map.shape == (1, 1, 224, 308)
    assert torch.isfinite(inp_out.pred_score).all()
    assert torch.isfinite(inp_out.anomaly_map).all()

    identical_en = [torch.ones(1, 8, 4, 4)]
    identical_de = [torch.ones(1, 8, 4, 4, requires_grad=True)]
    loss_val = inp_small.loss(identical_en, identical_de, torch.tensor(0.0))
    assert torch.isfinite(loss_val)

    inp_pre = InpFormer.configure_pre_processor()
    assert inp_pre(torch.rand(1, 3, 200, 300)).shape == (1, 3, 392, 392)
    with pytest.raises(ValueError, match="14"):
        InpFormer.configure_pre_processor(image_size=(256, 256))

    # 2. FRE: 动态推导非 256x256 输入维度且自动钳位过大的 latent_dim
    fre_model = FREModel(
        backbone="resnet50.a1_in1k",
        layer="layer3",
        input_dim=None,
        latent_dim=999_999,
        pre_trained=False,
        pooling_kernel_size=2,
        input_size=(192, 256),
    ).eval()
    assert fre_model.input_dim == 1024 * 6 * 8
    assert fre_model.latent_dim == fre_model.input_dim
    with torch.no_grad():
        fre_out = fre_model(torch.rand(1, 3, 192, 256))
    assert fre_out.pred_score.shape == (1,)
    assert fre_out.anomaly_map.shape == (1, 1, 192, 256)
    assert torch.isfinite(fre_out.anomaly_map).all()

    # 3. FoundAD: 推理路径纯前向无增强，输出 [B, 1, H, W]
    foundad_model = FoundADModel(
        encoder_name="vit_small_patch14_dinov2.lvd142m",
        pred_depth=2,
        pred_emb_dim=192,
        image_size=(224, 224),
        pre_trained=False,
    ).eval()
    with torch.no_grad():
        foundad_out = foundad_model(torch.rand(1, 3, 224, 224))
    assert foundad_out.pred_score.shape == (1,)
    assert foundad_out.anomaly_map.shape == (1, 1, 224, 224)
    assert torch.isfinite(foundad_out.anomaly_map).all()

    # 4. AnomalyVFM: CPU 下忽略 fp16 隐式 autocast，返回规范 InferenceBatch(float32)
    vfm_model = AnomalyVFMModel(load_weights=False, precision="float16").eval()
    with torch.no_grad():
        vfm_out = vfm_model(torch.rand(1, 3, 128, 128))
    assert vfm_out.pred_score.shape == (1,)
    assert vfm_out.anomaly_map.shape == (1, 1, 128, 128)
    assert vfm_out.pred_score.dtype == torch.float32
    assert vfm_out.anomaly_map.dtype == torch.float32
    assert torch.isfinite(vfm_out.anomaly_map).all()

    # 5. GLASS: 字典批次 calculate_center、无 DTD 降级训练及动态尺寸 [B, 1, H, W] 推理
    glass_model = GlassModel(
        input_shape=(128, 128),
        anomaly_source_path=None,
        backbone="wide_resnet50_2",
        pre_trained=False,
        step=2,
        pretrain_embed_dim=64,
        target_embed_dim=64,
        discriminator_hidden=64,
    )
    dict_loader = [{"image": torch.rand(2, 3, 128, 128)}]
    glass_model.calculate_center(dict_loader, torch.device("cpu"))
    assert glass_model.center is not None

    glass_model.train()
    true_loss, gaus_loss, bce_loss, focal_loss, total_loss = glass_model(torch.rand(2, 3, 128, 128))
    assert all(torch.isfinite(v) for v in (true_loss, gaus_loss, bce_loss, focal_loss, total_loss))

    glass_model.eval()
    with torch.no_grad():
        glass_out = glass_model(torch.rand(1, 3, 128, 128))
    assert glass_out.pred_score.shape == (1,)
    assert glass_out.anomaly_map.shape == (1, 1, 128, 128)
    assert torch.isfinite(glass_out.anomaly_map).all()

    # 6. 本地 DTD 压缩包安全解压与缓存复用
    dtd_archive = LOCAL_PRETRAINED_ROOT / GLASS_DTD_ARCHIVE_REL
    if dtd_archive.is_file():
        cache_dir = tmp_path / "dtd_cache"
        images_dir = ensure_local_dtd_extracted(dtd_archive, cache_dir)
        assert images_dir.is_dir()
        assert any(images_dir.rglob("*.jpg"))
        assert ensure_local_dtd_extracted(dtd_archive, cache_dir) == images_dir


def test_all_batch1_local_pretrained_weights_load_offline(monkeypatch: pytest.MonkeyPatch) -> None:
    """在完全断网条件下验证本地全部 18 档（第一批 + 第二批）预训练权重加载成功并完成前向。"""

    if not LOCAL_PRETRAINED_ROOT.is_dir():
        pytest.skip("本地异常预训练资产目录不存在，跳过离线权重实测")

    def _forbid_network(*args, **kwargs):
        raise RuntimeError("离线测试期间禁止任何网络连接")

    monkeypatch.setattr(socket, "create_connection", _forbid_network)

    x128 = torch.rand(1, 3, 128, 128)
    x224 = torch.rand(1, 3, 224, 224)
    x256 = torch.rand(1, 3, 256, 256)
    x392 = torch.rand(1, 3, 392, 392)
    tested = 0

    for asset in ANOMALY_PRETRAINED_ASSET_SPECS:
        weight_path = LOCAL_PRETRAINED_ROOT / asset.weight_relative_path
        if not weight_path.is_file():
            continue
        tested += 1
        if asset.model_type == "patchcore":
            model = PatchcoreModel(
                layers=["layer2", "layer3"],
                backbone=asset.backbone,
                pre_trained=True,
                pretrained_weights_path=weight_path,
            )
            with torch.no_grad():
                feats = model.feature_extractor(x256)
            assert set(feats.keys()) == {"layer2", "layer3"}
        elif asset.model_type == "mh-patchcore":
            model = MHPatchcoreModel(
                backbone=asset.backbone,
                layers=("layer2", "layer3"),
                pre_trained=True,
                pretrained_weights_path=weight_path,
            )
            with torch.no_grad():
                feats = model.feature_extractor(x256)
            assert set(feats.keys()) == {"layer2", "layer3"}
        elif asset.model_type == "efficient-ad":
            lit = EfficientAd(
                model_size=asset.model_scale,
                teacher_weights_path=weight_path,
                use_penalty_dataset=False,
            )
            lit.prepare_pretrained_model()
            lit.model.eval()
            with torch.no_grad():
                out = lit.model(x256)
            assert out.anomaly_map.shape == (1, 1, 256, 256)
            assert torch.isfinite(out.anomaly_map).all()
        elif asset.model_type == "supersimplenet":
            model = SupersimplenetModel(
                backbone=asset.backbone,
                pre_trained=True,
                pretrained_weights_path=weight_path,
            ).eval()
            with torch.no_grad():
                out = model(x256)
            assert out.anomaly_map.shape == (1, 1, 256, 256)
            assert torch.isfinite(out.anomaly_map).all()
        elif asset.model_type == "dinomaly":
            model = DinomalyModel(
                encoder_name=asset.backbone,
                pre_trained=True,
                pretrained_weights_path=weight_path,
            ).eval()
            with torch.no_grad():
                out = model(x392)
            assert out.anomaly_map.shape == (1, 1, 392, 392)
            assert torch.isfinite(out.anomaly_map).all()
        elif asset.model_type == "inp-former":
            model = InpFormerModel(
                encoder_name=asset.backbone,
                pre_trained=True,
                pretrained_weights_path=weight_path,
            ).eval()
            with torch.no_grad():
                out = model(x224)
            assert out.anomaly_map.shape == (1, 1, 224, 224)
            assert torch.isfinite(out.anomaly_map).all()
        elif asset.model_type == "fre":
            model = FREModel(
                backbone=asset.backbone,
                layer="layer3",
                input_dim=None,
                pooling_kernel_size=2,
                input_size=(256, 256),
                pre_trained=True,
                pretrained_weights_path=weight_path,
            ).eval()
            with torch.no_grad():
                out = model(x256)
            assert out.anomaly_map.shape == (1, 1, 256, 256)
            assert torch.isfinite(out.anomaly_map).all()
        elif asset.model_type == "foundad":
            sample = x256 if "dinov3" in asset.backbone else x224
            sample_size = (sample.shape[2], sample.shape[3])
            model = FoundADModel(
                encoder_name=asset.backbone,
                image_size=sample_size,
                pre_trained=True,
                pretrained_weights_path=weight_path,
            ).eval()
            with torch.no_grad():
                out = model(sample)
            assert out.anomaly_map.shape == (1, 1, *sample_size)
            assert torch.isfinite(out.anomaly_map).all()
        elif asset.model_type == "anomalyvfm":
            model = AnomalyVFMModel(
                weights_path=weight_path,
                load_weights=True,
                precision="float32",
            ).eval()
            with torch.no_grad():
                out = model(x128)
            assert out.pred_score.shape == (1,)
            assert out.anomaly_map.shape == (1, 1, 128, 128)
            assert torch.isfinite(out.anomaly_map).all()
        elif asset.model_type == "glass":
            model = GlassModel(
                input_shape=(256, 256),
                anomaly_source_path=None,
                backbone=asset.backbone,
                pre_trained=True,
                pretrained_weights_path=weight_path,
            ).eval()
            with torch.no_grad():
                out = model(x256)
            assert out.pred_score.shape == (1,)
            assert out.anomaly_map.shape == (1, 1, 256, 256)
            assert torch.isfinite(out.anomaly_map).all()

    assert tested == len(ANOMALY_PRETRAINED_ASSET_SPECS)
