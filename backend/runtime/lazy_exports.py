"""为模型包提供按需导出，不在包初始化时加载全部运行时依赖。"""

from importlib import import_module
from typing import Any


def resolve_export(
    name: str,
    exports: dict[str, tuple[str, str]],
    namespace: dict[str, Any],
) -> Any:
    """解析并缓存原对象；保留模块名、对象身份及调用方的显式替换。

    name 为公开导出名，exports 保存模块与属性名，namespace 为调用模块 globals。
    相对模块路径以调用包为基准；未知名称遵守 Python 属性访问约定。
    """
    if name not in exports:
        raise AttributeError(
            f"module {namespace['__name__']!r} has no attribute {name!r}"
        )
    if name not in namespace:
        module_name, attribute = exports[name]
        namespace[name] = getattr(
            import_module(module_name, package=namespace["__name__"]), attribute
        )
    return namespace[name]
