"""本次观测的只读环带；只保存原码和有效环点位图，不保存拟合或插值结果。"""

import numpy as np

from backend.service.application.errors import InvalidRequestError
from backend.service.application.workflows.point_cloud.arrays import OwnedCloudArrays


class ObservedRings:
    """由本次 measured 引用独占；其下游引用只借用，不复制所有权。"""

    def __init__(self, budget, dtype):
        self._budget = budget
        self._dtype = np.dtype(dtype)
        self._sites = {}

    def capture(self, site, mask, raw):
        """保留与测高输入完全相同的行优先像素；按实际原码类型预留容量。"""
        if site in self._sites:
            raise InvalidRequestError("重复的环带来源")
        reservation = self._budget.reserve((mask.size + 7) // 8 + raw.size * self._dtype.itemsize)
        try:
            self._sites[site] = OwnedCloudArrays(
                {"mask": np.packbits(mask), "raw": raw.astype(self._dtype, copy=True)}, reservation
            )
        except BaseException:
            reservation.close()
            raise

    def samples(self, site, half):
        """由原始窗口中心恢复整数列行，不按拟合中心重新选点。"""
        owner = self._sites.get(site)
        if owner is None:
            raise InvalidRequestError("当前观测缺少已记录的环带")
        side = 2 * half + 1
        with owner.borrow() as fields:
            idx = np.flatnonzero(np.unpackbits(fields["mask"], count=side * side))
            raw = fields["raw"].astype(np.float64, copy=True)
        return idx % side + (round(site.x) - half), idx // side + (round(site.y) - half), raw

    def close(self):
        """异常中止或 Scope 结束时释放全部已准入环带。"""
        while self._sites:
            self._sites.popitem()[1].close()
