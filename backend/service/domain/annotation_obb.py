"""旋转框使用原图像素和顺时针角度，内部 XYWH 为旋转前的局部矩形。"""

from math import atan2, cos, degrees, hypot, isfinite, radians, sin

from backend.service.application.errors import InvalidRequestError


def corners(bbox, angle):
    """按周界顺序返回绕中心旋转后的四角。"""
    x, y, w, h = bbox
    cx, cy = x + w / 2, y + h / 2
    c, s = cos(radians(angle)), sin(radians(angle))
    return [
        (cx + u * c - v * s, cy + u * s + v * c)
        for u, v in ((-w / 2, -h / 2), (w / 2, -h / 2), (w / 2, h / 2), (-w / 2, h / 2))
    ]


def from_polygon(polygon):
    """从四个相邻顶点恢复宽高与角度，拒绝退化和非矩形四边形。"""
    return from_polygon_with_tolerance(polygon, min_tol=0.001, tol_scale=1e-6)


def from_polygon_with_tolerance(polygon, *, min_tol: float = 0.001, tol_scale: float = 1e-6):
    """按给定浮点容差从四个相邻顶点恢复宽高与角度，兼容外部文本量化。"""
    if (
        not polygon
        or len(polygon) != 8
        or not all(isinstance(n, (int, float)) and isfinite(n) for n in polygon)
    ):
        raise InvalidRequestError("复制旋转框需要四个有效顶点")
    a, b, c, d = list(zip(polygon[::2], polygon[1::2], strict=True))
    ux, uy = b[0] - a[0], b[1] - a[1]
    vx, vy = d[0] - a[0], d[1] - a[1]
    w, h = hypot(ux, uy), hypot(vx, vy)
    # 容差限于坐标序列化造成的小数误差。
    tolerance = max(min_tol, max(w, h) * tol_scale)
    if (
        min(w, h) <= 0
        or abs(ux * vx + uy * vy) > tolerance * min(w, h)
        or hypot(a[0] + ux + vx - c[0], a[1] + uy + vy - c[1]) > tolerance
    ):
        raise InvalidRequestError("来源四边形不是有效旋转矩形")
    cx, cy = (a[0] + c[0]) / 2, (a[1] + c[1]) / 2
    return (cx - w / 2, cy - h / 2, w, h), degrees(atan2(uy, ux))
