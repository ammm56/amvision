"""视频抽帧转受管图片批次的请求与配置契约。"""

from typing import Literal

from pydantic import BaseModel, Field, model_validator

VIDEO_EXTENSIONS = (".mp4", ".avi", ".mov", ".mkv", ".webm")
VIDEO_DEFAULT_MAX_FRAMES = 300
VIDEO_HARD_MAX_FRAMES = 2000


class VideoExtractConfig(BaseModel):
    """视频抽帧采样、时间窗、数量上限与近似帧去重配置。"""

    mode: Literal["interval_frames", "target_fps"] = "interval_frames"
    frame_interval: int = Field(default=15, ge=1, le=10000)
    target_fps: float = Field(default=1.0, gt=0.0, le=60.0)
    start_sec: float | None = Field(default=None, ge=0.0)
    end_sec: float | None = Field(default=None, gt=0.0)
    max_frames: int = Field(
        default=VIDEO_DEFAULT_MAX_FRAMES, ge=1, le=VIDEO_HARD_MAX_FRAMES
    )
    dedup_enabled: bool = True
    dedup_threshold: float = Field(default=4.0, ge=0.5, le=50.0)
    image_format: Literal["jpg", "png"] = "jpg"

    @model_validator(mode="after")
    def validate_time_window(self):
        """起止时间同时指定时，结束秒数必须大于起始秒数。"""
        if (
            self.start_sec is not None
            and self.end_sec is not None
            and self.end_sec <= self.start_sec
        ):
            raise ValueError("结束时间必须大于开始时间")
        return self
