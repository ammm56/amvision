# Copyright (C) 2023-2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""EfficientAd: Accurate Visual Anomaly Detection at Millisecond-Level Latencies.

This module implements the EfficientAd model for fast and accurate anomaly
detection. EfficientAd uses a student-teacher architecture with a pre-trained
EfficientNet backbone to achieve state-of-the-art performance with
millisecond-level inference times.

The model consists of:
    - A pre-trained EfficientNet teacher network
    - A lightweight student network
    - Knowledge distillation training
    - Anomaly detection via feature comparison

Example:
    >>> from anomalib.data import MVTecAD
    >>> from anomalib.models import EfficientAd
    >>> from anomalib.engine import Engine

    >>> datamodule = MVTecAD()
    >>> model = EfficientAd()
    >>> engine = Engine()

    >>> engine.fit(model, datamodule=datamodule)  # doctest: +SKIP
    >>> predictions = engine.predict(model, datamodule=datamodule)  # doctest: +SKIP

Paper:
    "EfficientAd: Accurate Visual Anomaly Detection at
    Millisecond-Level Latencies"
    https://arxiv.org/pdf/2303.14535.pdf

See Also:
    :class:`anomalib.models.image.efficient_ad.torch_model.EfficientAdModel`:
        PyTorch implementation of the EfficientAd model architecture.
"""

import logging
import tarfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import torch
import tqdm
from pytorch_lightning.utilities.types import STEP_OUTPUT
from torch.utils.data import DataLoader
from torchvision.datasets import ImageFolder
from torchvision.transforms.v2 import CenterCrop, Compose, Normalize, RandomGrayscale, Resize, ToTensor

from backend.service.application.models.anomalib_core import LearningType
from backend.service.application.models.anomalib_core.data import Batch
from backend.service.application.models.anomalib_core.data.transforms.utils import extract_transforms_by_type
from backend.service.application.models.anomalib_core.metrics import Evaluator
from backend.service.application.models.anomalib_core.models.components import AnomalibModule
from backend.service.application.models.anomalib_core.offline_weights import load_local_backbone_weights
from backend.service.application.models.anomalib_core.post_processing import PostProcessor
from backend.service.application.models.anomalib_core.pre_processing import PreProcessor

from .torch_model import EfficientAdModel, EfficientAdModelSize, reduce_tensor_elems

logger = logging.getLogger(__name__)


def _extract_tar_safely(archive_path: Path, target_dir: Path) -> None:
    """安全解压本地 tar.gz 归档到目标目录，防止路径穿越。"""

    target_root = target_dir.resolve()
    target_root.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive_path, mode="r:*") as archive:
        for member in archive.getmembers():
            member_path = (target_root / member.name).resolve()
            if not member_path.is_relative_to(target_root):
                raise ValueError(f"归档成员路径越界: {member.name}")
        archive.extractall(path=target_root)


class EfficientAd(AnomalibModule):
    """PL Lightning Module for the EfficientAd algorithm.

    The EfficientAd model uses a student-teacher architecture with a pretrained
    EfficientNet backbone for fast and accurate anomaly detection.

    Args:
        imagenet_dir (Path | str): Directory path for the Imagenet dataset.
            Defaults to ``"./datasets/imagenette"``.
        teacher_out_channels (int): Number of convolution output channels.
            Defaults to ``384``.
        model_size (EfficientAdModelSize | str): Size of student and teacher model.
            Defaults to ``EfficientAdModelSize.S``.
        lr (float): Learning rate.
            Defaults to ``0.0001``.
        weight_decay (float): Optimizer weight decay.
            Defaults to ``0.00001``.
        padding (bool): Use padding in convolutional layers.
            Defaults to ``False``.
        pad_maps (bool): Relevant if ``padding=False``. If ``True``, pads the output
            anomaly maps to match size of ``padding=True`` case.
            Defaults to ``True``.
        pre_processor (PreProcessor | bool, optional): Pre-processor used to transform
            input data before passing to model.
            Defaults to ``True``.
        post_processor (PostProcessor | bool, optional): Post-processor used to process
            model predictions.
            Defaults to ``True``.
        evaluator (Evaluator | bool, optional): Evaluator used to compute metrics.
            Defaults to ``True``.
        visualizer (Visualizer | bool, optional): Visualizer used to create
            visualizations.
            Defaults to ``True``.

    Example:
        >>> from anomalib.models import EfficientAd
        >>> model = EfficientAd(
        ...     imagenet_dir="./datasets/imagenette",
        ...     model_size="s",
        ...     lr=1e-4
        ... )

    """

    @classmethod
    def checkpoint_safe_globals(cls) -> Sequence[Any]:
        """Allowlist ``EfficientAdModelSize`` for ``weights_only`` checkpoint loads."""
        return (EfficientAdModelSize,)

    def __init__(
        self,
        imagenet_dir: Path | str | None = None,
        teacher_out_channels: int = 384,
        model_size: EfficientAdModelSize | str = EfficientAdModelSize.S,
        lr: float = 0.0001,
        weight_decay: float = 0.00001,
        padding: bool = False,
        pad_maps: bool = True,
        pre_processor: PreProcessor | bool = True,
        post_processor: PostProcessor | bool = True,
        evaluator: Evaluator | bool = True,
        visualizer: Any = False,
        teacher_weights_path: Path | str | None = None,
        imagenette_archive_path: Path | str | None = None,
        use_penalty_dataset: bool = True,
    ) -> None:
        super().__init__(
            pre_processor=pre_processor,
            post_processor=post_processor,
            evaluator=evaluator,
            visualizer=visualizer,
        )

        self.imagenet_dir = Path(imagenet_dir) if imagenet_dir is not None else None
        self.teacher_weights_path = Path(teacher_weights_path) if teacher_weights_path is not None else None
        self.imagenette_archive_path = Path(imagenette_archive_path) if imagenette_archive_path is not None else None
        self.use_penalty_dataset = bool(use_penalty_dataset)
        if not isinstance(model_size, EfficientAdModelSize):
            model_size = EfficientAdModelSize(model_size)
        self.model_size: EfficientAdModelSize = model_size
        self.model: EfficientAdModel = EfficientAdModel(
            teacher_out_channels=teacher_out_channels,
            model_size=model_size,
            padding=padding,
            pad_maps=pad_maps,
        )
        self.batch_size: int = 1  # imagenet dataloader batch_size is 1 according to the paper
        self.lr: float = lr
        self.weight_decay: float = weight_decay
        self.imagenet_loader: DataLoader | None = None
        self.imagenet_iterator: Any = None

    def prepare_pretrained_model(self) -> None:
        """从显式本地路径离线加载 EfficientAD teacher 权重。"""

        if self.teacher_weights_path is None or not self.teacher_weights_path.is_file():
            raise ValueError(
                f"离线模式下 EfficientAd 必须提供有效的本地 teacher_weights_path: {self.teacher_weights_path}"
            )
        logger.info("Load pretrained teacher model from %s", self.teacher_weights_path)
        load_local_backbone_weights(self.model.teacher, self.teacher_weights_path, strict_backbone=True)
        self.model.teacher.to(self.device)

    def prepare_imagenette_data(self, image_size: tuple[int, int] | torch.Size) -> None:
        """离线准备 ImageNette penalty 数据集；支持关闭 penalty 数据集降级运行。"""

        if not self.use_penalty_dataset:
            self.imagenet_loader = None
            self.imagenet_iterator = None
            return

        self.data_transforms_imagenet = Compose(
            [
                Resize((image_size[0] * 2, image_size[1] * 2)),
                RandomGrayscale(p=0.3),
                CenterCrop((image_size[0], image_size[1])),
                ToTensor(),
            ],
        )

        resolved_dir = self.imagenet_dir
        if resolved_dir is None or not resolved_dir.is_dir() or not any(resolved_dir.iterdir()):
            if self.imagenette_archive_path is None or not self.imagenette_archive_path.is_file():
                raise ValueError(
                    "启用 EfficientAd penalty 数据集时，必须提供已解压的 imagenet_dir 或本地 imagenette_archive_path"
                )
            extract_target = resolved_dir or (self.imagenette_archive_path.parent / "_extracted_imagenette2")
            _extract_tar_safely(self.imagenette_archive_path, extract_target)
            resolved_dir = extract_target

        # 兼容 imagenette2.tgz 解压后存在顶层 imagenette2/train 目录的情况。
        if (resolved_dir / "imagenette2" / "train").is_dir():
            image_folder_root = resolved_dir / "imagenette2" / "train"
        elif (resolved_dir / "train").is_dir():
            image_folder_root = resolved_dir / "train"
        else:
            image_folder_root = resolved_dir

        imagenet_dataset = ImageFolder(image_folder_root, transform=self.data_transforms_imagenet)
        self.imagenet_loader = DataLoader(imagenet_dataset, batch_size=self.batch_size, shuffle=True, pin_memory=False)
        self.imagenet_iterator = iter(self.imagenet_loader)

    @torch.no_grad()
    def teacher_channel_mean_std(self, dataloader: DataLoader) -> dict[str, torch.Tensor]:
        """Calculate channel-wise mean and std of teacher model activations.

        Computes running mean and standard deviation of teacher model feature maps
        over the full dataset.

        Args:
            dataloader (DataLoader): Dataloader for the dataset.

        Returns:
            dict[str, torch.Tensor]: Dictionary containing:
                - ``mean``: Channel-wise means of shape ``(1, C, 1, 1)``
                - ``std``: Channel-wise standard deviations of shape
                  ``(1, C, 1, 1)``

        Raises:
            ValueError: If no data is provided (``n`` remains ``None``).
        """
        arrays_defined = False
        n: torch.Tensor | None = None
        chanel_sum: torch.Tensor | None = None
        chanel_sum_sqr: torch.Tensor | None = None

        for batch in tqdm.tqdm(dataloader, desc="Calculate teacher channel mean & std", position=0, leave=True):
            y = self.model.teacher(batch.image.to(self.device))
            if not arrays_defined:
                _, num_channels, _, _ = y.shape
                n = torch.zeros((num_channels,), dtype=torch.int64, device=y.device)
                chanel_sum = torch.zeros((num_channels,), dtype=torch.float32, device=y.device)
                chanel_sum_sqr = torch.zeros((num_channels,), dtype=torch.float32, device=y.device)
                arrays_defined = True

            n += y[:, 0].numel()
            chanel_sum += torch.sum(y, dim=[0, 2, 3])
            chanel_sum_sqr += torch.sum(y**2, dim=[0, 2, 3])

        if n is None:
            msg = "The value of 'n' cannot be None."
            raise ValueError(msg)

        channel_mean = chanel_sum / n

        channel_std = (torch.sqrt((chanel_sum_sqr / n) - (channel_mean**2))).float()[None, :, None, None]
        channel_mean = channel_mean.float()[None, :, None, None]

        return {"mean": channel_mean, "std": channel_std}

    @torch.no_grad()
    def map_norm_quantiles(
        self,
        dataloader: DataLoader,
        *,
        fallback_dataloader: DataLoader | None = None,
    ) -> dict[str, torch.Tensor]:
        """计算正常样本上的特征图分位数；若验证集不含正常样本则自动回退到训练集正常样本。"""

        maps_st: list[torch.Tensor] = []
        maps_ae: list[torch.Tensor] = []

        def _collect(loader: DataLoader) -> None:
            for batch in loader:
                labels = batch.gt_label if batch.gt_label is not None else torch.zeros(len(batch.image), dtype=torch.int64)
                for img, label in zip(batch.image, labels, strict=True):
                    if int(label) == 0:
                        map_st, map_ae = self.model.get_maps(img.unsqueeze(0).to(self.device), normalize=False)
                        maps_st.append(map_st)
                        maps_ae.append(map_ae)

        _collect(dataloader)
        if not maps_st and fallback_dataloader is not None:
            logger.warning("验证集缺少正常样本，EfficientAd 分位数统计回退至训练集正常样本")
            _collect(fallback_dataloader)
        if not maps_st:
            raise ValueError("无法计算 EfficientAd 归一化分位数：验证集与回退数据集中均无正常样本")

        qa_st, qb_st = self._get_quantiles_of_maps(maps_st)
        qa_ae, qb_ae = self._get_quantiles_of_maps(maps_ae)
        return {"qa_st": qa_st, "qa_ae": qa_ae, "qb_st": qb_st, "qb_ae": qb_ae}

    def _get_quantiles_of_maps(self, maps: list[torch.Tensor]) -> tuple[torch.Tensor, torch.Tensor]:
        """Calculate quantiles of anomaly maps.

        Computes the 90% and 99.5% quantiles of the given anomaly maps. If total
        number of elements exceeds 16777216, uses a random subset.

        Args:
            maps (list[torch.Tensor]): List of anomaly maps.

        Returns:
            tuple[torch.Tensor, torch.Tensor]: Tuple containing:
                - 90% quantile scalar
                - 99.5% quantile scalar
        """
        maps_flat = reduce_tensor_elems(torch.cat(maps))
        qa = torch.quantile(maps_flat, q=0.9).to(self.device)
        qb = torch.quantile(maps_flat, q=0.995).to(self.device)
        return qa, qb

    @classmethod
    def configure_pre_processor(cls, image_size: tuple[int, int] | None = None) -> PreProcessor:
        """Configure default pre-processor for EfficientAd.

        Note that ImageNet normalization is applied in the forward pass, not here.

        Args:
            image_size (tuple[int, int] | None, optional): Target image size.
                Defaults to ``(256, 256)``.

        Returns:
            PreProcessor: Configured pre-processor with resize transform.
        """
        image_size = image_size or (256, 256)
        transform = Compose([Resize(image_size, antialias=True)])
        return PreProcessor(transform=transform)

    def configure_optimizers(self) -> torch.optim.Optimizer:
        """Configure optimizers for training.

        Sets up Adam optimizer with learning rate scheduler that decays LR by 0.1
        at 95% of training.

        Returns:
            dict: Dictionary containing:
                - ``optimizer``: Adam optimizer
                - ``lr_scheduler``: StepLR scheduler

        Raises:
            ValueError: If neither ``max_epochs`` nor ``max_steps`` is defined.
        """
        optimizer = torch.optim.Adam(
            list(self.model.student.parameters()) + list(self.model.ae.parameters()),
            lr=self.lr,
            weight_decay=self.weight_decay,
        )

        if self.trainer.max_epochs < 0 and self.trainer.max_steps < 0:
            msg = "A finite number of steps or epochs must be defined"
            raise ValueError(msg)

        # lightning stops training when either 'max_steps' or 'max_epochs' is reached (earliest),
        # so actual training steps need to be determined here
        if self.trainer.max_epochs < 0:
            # max_epochs not set
            num_steps = self.trainer.max_steps
        elif self.trainer.max_steps < 0:
            # max_steps not set -> determine steps as 'max_epochs' * 'steps in a single training epoch'
            num_steps = self.trainer.max_epochs * len(self.trainer.datamodule.train_dataloader())
        else:
            num_steps = min(
                self.trainer.max_steps,
                self.trainer.max_epochs * len(self.trainer.datamodule.train_dataloader()),
            )

        scheduler = torch.optim.lr_scheduler.StepLR(optimizer, step_size=int(0.95 * num_steps), gamma=0.1)
        return {"optimizer": optimizer, "lr_scheduler": scheduler}

    def on_train_start(self) -> None:
        """Set up model before training begins.

        Performs the following steps:
        1. Validates training parameters (batch size=1, no normalization)
        2. Sets up pretrained teacher model
        3. Prepares ImageNette dataset
        4. Calculates channel statistics

        Raises:
            ValueError: If ``train_batch_size != 1`` or transforms contain
                normalization.
        """
        if self.trainer.datamodule.train_batch_size != 1:
            msg = "train_batch_size for EfficientAd should be 1."
            raise ValueError(msg)

        if self.pre_processor and extract_transforms_by_type(self.pre_processor.transform, Normalize):
            msg = "Transforms for EfficientAd should not contain Normalize."
            raise ValueError(msg)

        sample = next(iter(self.trainer.train_dataloader))
        image_size = sample.image.shape[-2:]
        if min(int(image_size[0]), int(image_size[1])) < 256:
            raise ValueError(f"EfficientAd 编码器要求输入最小边不能小于 256，当前为 {tuple(image_size)}")
        self.prepare_pretrained_model()
        self.prepare_imagenette_data(image_size)
        if not self.model.is_set(self.model.mean_std):
            channel_mean_std = self.teacher_channel_mean_std(self.trainer.datamodule.train_dataloader())
            self.model.mean_std.update(channel_mean_std)

    def __getstate__(self) -> dict:
        """Modifies the python objects __getstate__ method.

        To ensure that the imagenet iterator instance will not get pickled
        when the model is saved, it needs to be removed from the objects dict.
        """
        state = self.__dict__.copy()
        state.pop("imagenet_iterator", None)
        return state

    def training_step(self, batch: Batch, *args, **kwargs) -> dict[str, torch.Tensor]:
        """Perform training step.

        Computes student, autoencoder and combined losses using both the input
        batch and a batch from ImageNette.

        Args:
            batch (Batch): Input batch containing image and labels
            *args: Additional arguments (unused)
            **kwargs: Additional keyword arguments (unused)

        Returns:
            dict[str, torch.Tensor]: Dictionary containing total loss
        """
        del args, kwargs  # These variables are not used.

        batch_imagenet: torch.Tensor | None = None
        if self.imagenet_loader is not None:
            try:
                # infinite dataloader; [0] getting the image not the label
                batch_imagenet = next(self.imagenet_iterator)[0].to(self.device)
            except StopIteration:
                self.imagenet_iterator = iter(self.imagenet_loader)
                batch_imagenet = next(self.imagenet_iterator)[0].to(self.device)

        loss_st, loss_ae, loss_stae = self.model(batch=batch.image, batch_imagenet=batch_imagenet)

        loss = loss_st + loss_ae + loss_stae
        self.log("train_st", loss_st.item(), on_epoch=True, prog_bar=True, logger=True)
        self.log("train_ae", loss_ae.item(), on_epoch=True, prog_bar=True, logger=True)
        self.log("train_stae", loss_stae.item(), on_epoch=True, prog_bar=True, logger=True)
        self.log("train_loss", loss.item(), on_epoch=True, prog_bar=True, logger=True)
        return {"loss": loss}

    def on_validation_start(self) -> None:
        """Calculate feature map statistics before validation.

        Computes quantiles of feature maps on validation set and updates model.
        """
        map_norm_quantiles = self.map_norm_quantiles(
            self.trainer.datamodule.val_dataloader(),
            fallback_dataloader=self.trainer.datamodule.train_dataloader(),
        )
        self.model.quantiles.update(map_norm_quantiles)

    def validation_step(self, batch: Batch, *args, **kwargs) -> STEP_OUTPUT:
        """Perform validation step.

        Generates anomaly maps for the input batch.

        Args:
            batch (Batch): Input batch
            *args: Additional arguments (unused)
            **kwargs: Additional keyword arguments (unused)

        Returns:
            STEP_OUTPUT: Batch with added predictions
        """
        del args, kwargs  # These variables are not used.

        predictions = self.model(batch.image)
        return batch.update(**predictions._asdict())

    @property
    def trainer_arguments(self) -> dict[str, Any]:
        """Get trainer arguments.

        Returns:
            dict[str, Any]: Dictionary with trainer arguments:
                - ``num_sanity_val_steps``: 0
        """
        return {"num_sanity_val_steps": 0}

    @property
    def learning_type(self) -> LearningType:
        """Get model's learning type.

        Returns:
            LearningType: Always ``LearningType.ONE_CLASS``
        """
        return LearningType.ONE_CLASS
