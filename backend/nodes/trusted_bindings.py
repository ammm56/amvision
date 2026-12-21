"""宿主审核过的外部 Python 绑定。授权表随宿主交付，节点不能指定路径或模块名。"""

import os
import sys
from hashlib import sha256
from pathlib import Path
from threading import RLock
from types import ModuleType

# 仅允许使用已复核的系统安装目录、加载顺序和文件摘要。新增版本需重新核对。
_TRUSTED = {
    "hikrobot.mvs.nodes": (
        "MVCAM_COMMON_RUNENV",
        "Samples/Python/MvImport",
        (
            (
                "PixelType_header",
                "c0855ddf57f535f297b0c8db56458915b8b6ee5026cf9bedd1c71e8b35f98bc5",
            ),
            (
                "CameraParams_const",
                "afb28ca23e9cf4030c94e775540cf2bd4c95d057575f2ade39dbb18d6b0b626d",
            ),
            (
                "CameraParams_header",
                "7b94f4527f3a2d81fcd49a7c6ddf003b0b5fb271154397c129078f6b772fbe49",
            ),
            (
                "MvErrorDefine_const",
                "2074578c88b2fa185b5014f73c1f9f47c1389cadfe160030107658daf277a7ee",
            ),
            (
                "MvCameraControl_class",
                "ad5eea96322c659ea492638f3cdb6a8602480dcf8f5c1a45998feaf92bdd599e",
            ),
        ),
    ),
}
_LOCK = RLock()
_LOADED: dict[str, tuple[Path, dict[str, ModuleType]]] = {}


def binding_loader(pack_id: str):
    """只为授权包构造无参数入口。安装、注册和未调用设备时不访问本机驱动。"""
    if pack_id not in _TRUSTED:
        return None
    variable, relative, files = _TRUSTED[pack_id]

    def load():
        """先检查整组文件，再执行已核验的字节，绝不搜索路径或读取 pyc。"""
        root = Path(os.environ[variable]) / relative
        if not root.is_absolute():
            raise ValueError("外部依赖目录无效")
        root = root.resolve(strict=True)
        with _LOCK:
            sources = {}
            previous, modules = _LOADED.get(pack_id, (root, {}))
            for name, digest in files:
                path = root / (name + ".py")
                if (
                    previous != root
                    or path.resolve(strict=True) != path
                    or name in sys.modules
                    or path.stat().st_size > 4 * 1024**2
                ):
                    raise ValueError("外部绑定目录或模块名冲突")
                source = path.read_bytes()
                if sha256(source).hexdigest() != digest:
                    raise ValueError("外部绑定摘要不符")
                sources[name] = (path, source)
            if not modules:
                # 部分厂商文件按顶层名称互相引用，只向本组开放已核验的依赖。
                def resolve(name, globals=None, locals=None, fromlist=(), level=0):
                    """仅解析先前已核验的同组模块和标准库。"""
                    if not level and name in modules:
                        return modules[name]
                    if level or name.partition(".")[0] not in sys.stdlib_module_names:
                        raise ImportError("外部依赖未授权")
                    return __import__(name, globals, locals, fromlist, level)

                import builtins

                for name, (path, source) in sources.items():
                    module = ModuleType(name)
                    module.__file__ = str(path)
                    module.__builtins__ = {**vars(builtins), "__import__": resolve}
                    exec(
                        compile(source, str(path), "exec", dont_inherit=True),
                        vars(module),
                    )
                    modules[name] = module
                _LOADED[pack_id] = root, modules
            return modules[files[-1][0]]

    return load
