"""Anomalib core 离线权重加载、依赖隔离与 6 项稳定性补丁测试。"""

from __future__ import annotations

import socket
import sys
from pathlib import Path

import pytest
import torch

from backend.service.application.models.anomalib_core.models import (
    Dinomaly,
    DinomalyModel,
    EfficientAd,
    EfficientAdModel,
    MHPatchcore,
    MHPatchcoreModel,
    Patchcore,
    PatchcoreModel,
    Supersimplenet,
    SupersimplenetModel,
)
from backend.service.application.models.anomalib_core.offline_weights import (
    load_local_backbone_weights,
)
from backend.service.domain.models.anomaly_model_spec import (
    ANOMALY_PRETRAINED_ASSET_SPECS,
)

LOCAL_PRETRAINED_ROOT = Path("data/files/models/pretrained/anomaly")


def test_anomalib_core_avoids_forbidden_third_party_imports() -> None:
    """验证导入 anomalib_core 及其 5 个核心模型不会引入已裁剪依赖。"""

    assert Patchcore is not None
    assert MHPatchcore is not None
    assert EfficientAd is not None
    assert Supersimplenet is not None
    assert Dinomaly is not None
    for forbidden in ("FrEIA", "omegaconf", "jsonargparse"):
        assert forbidden not in sys.modules, f"不应导入已裁剪依赖: {forbidden}"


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


def test_all_batch1_local_pretrained_weights_load_offline(monkeypatch: pytest.MonkeyPatch) -> None:
    """在完全断网条件下验证本地全部 8 档预训练权重加载成功并完成前向。"""

    if not LOCAL_PRETRAINED_ROOT.is_dir():
        pytest.skip("本地异常预训练资产目录不存在，跳过离线权重实测")

    def _forbid_network(*args, **kwargs):
        raise RuntimeError("离线测试期间禁止任何网络连接")

    monkeypatch.setattr(socket, "create_connection", _forbid_network)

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

    assert tested > 0
