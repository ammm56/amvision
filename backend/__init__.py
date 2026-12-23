"""amvar 后端。为独立 SDK 提供宿主资源根目录，开发与发行使用相同相对布局。"""

import os
from pathlib import Path

os.environ.setdefault("AMVAR_PRETRAINED_ROOT", str(Path(__file__).resolve().parents[1] / "data/files/models/pretrained"))