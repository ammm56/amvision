"""每天指定分钟触发一次。时间以节点的 UTC 偏移为准，不依赖系统语言。"""

from hashlib import sha256
from time import time_ns

from backend.contracts.workflows.resource_semantics import (
    build_workflow_app_runtime_snapshot_object_key,
)
from backend.service.application.errors import InvalidRequestError


def utc_minute():
    """取得当前 UTC 分钟。固定周期定时器不使用此时钟。"""
    return time_ns() // 60_000_000_000


class DailySchedule:
    """启动不补发，受理前记录日期，时钟回拨和重启不会重发已登记日期。"""

    def __init__(self, storage, runtime_id, clock=utc_minute):
        self.storage = storage
        self.runtime_id = runtime_id
        self.clock = clock
        self.started = clock()
        self.previous = {}

    def claim(self, spec):
        """仅在进入目标分钟时调用一次。只在当天触发前读写状态文件。"""
        key = spec["key"]
        now = self.clock()
        previous = self.previous.get(key, self.started)
        if previous == now:
            return False
        self.previous[key] = now
        day, minute = divmod(now + spec["offset_minutes"], 1440)
        if now != previous + 1 or minute != spec["minute"]:
            return False
        digest = sha256(key.encode()).hexdigest()
        path = build_workflow_app_runtime_snapshot_object_key(self.runtime_id, f"daily-{digest}.json")
        if self.storage.resolve(path).is_file():
            marker = self.storage.read_json(path)
            if (not isinstance(marker, dict) or marker.get("entry") != key
                    or type(marker.get("day")) is not int):
                raise InvalidRequestError("定时入口日期记录无效")
            if marker["day"] >= day:
                return False
        self.storage.write_json(path, {"entry": key, "day": day})
        return True
