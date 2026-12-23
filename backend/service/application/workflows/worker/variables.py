"""由实例管理器持有的本代变量，重建单个组时保留，整实例停止时随句柄释放。"""

from copy import deepcopy
import json
from threading import Lock

from backend.service.application.errors import InvalidRequestError


class InstanceVariables:
    """每次调用只读一个快照，成功后只合并明确写入的键。"""

    def __init__(self) -> None:
        self._lock = Lock()
        self._values: dict[str, object] = {}

    def snapshot(self) -> dict[str, object]:
        """快照与嵌套值一起隔离，避免异步队列序列化期间被后一次调用修改。"""
        with self._lock:
            return deepcopy(self._values)

    def merge(self, changes: object, *, before_apply=None) -> None:
        """以合并后的实例总量为准，一次校验后整体提交本次变更。"""
        if not isinstance(changes, dict) or any(
            not isinstance(key, str) or not key.strip() or key != key.strip() for key in changes
        ):
            raise InvalidRequestError("实例变量变更格式无效")
        if not changes and before_apply is None:
            return
        with self._lock:
            candidate = {**self._values, **changes}
            try:
                payload = json.dumps(candidate, allow_nan=False).encode()
                if len(payload) > 65536:
                    raise InvalidRequestError("实例变量总量超过 64 KiB")
                updated = json.loads(payload)
            except (TypeError, ValueError, RecursionError, OverflowError) as error:
                raise InvalidRequestError("实例变量必须为有界 JSON 值") from error
            if before_apply is not None:
                before_apply()
            self._values = updated
