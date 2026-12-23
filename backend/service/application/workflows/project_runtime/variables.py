"""项目公共变量。发布图决定访问范围，成功回执才向本项目提交新值。"""

import json
from copy import deepcopy
from threading import Lock

from backend.service.application.errors import InvalidRequestError
from backend.service.application.project_bootstrap import build_project_root_object_key

PREFIX = "core.logic.project."
FORMAT = "amvar.workflow-project-values.v1"


def bindings(template):
    """仅从固定图参数确定变量名、保留策略和可执行操作。"""
    result = {}
    for node in template.get("nodes", ()):
        kind = node.get("node_type_id", "")
        if not kind.startswith(PREFIX) or not node.get("enabled", True):
            continue
        params = node["parameters"]
        name = params.get("name")
        if not isinstance(name, str) or not name.strip() or name.strip() != name:
            raise InvalidRequestError("项目变量名称为空或含首尾空格")
        result[node["node_id"]] = (kind[len(PREFIX):], name, params.get("retain", False))
    return result


def _bounded(data):
    """限制单项目总量，拒绝对象句柄、非有限数及损坏的保留值。"""
    try:
        encoded = json.dumps(data, ensure_ascii=False, allow_nan=False).encode()
        if len(encoded) > 65536:
            raise InvalidRequestError("项目变量总量超过 64 KiB")
        return json.loads(encoded)
    except (TypeError, ValueError, RecursionError, OverflowError) as exc:
        raise InvalidRequestError("项目变量必须为有界 JSON 值") from exc


class ProjectVariables:
    """由项目运行时持有，实例停止不清空。合并增量时重新读取当前值。"""

    def __init__(self, storage):
        self.storage = storage
        self._lock = Lock()
        self._projects = {}

    @staticmethod
    def _key(project):
        """项目标识来自运行实例，变量名不用于构造路径。"""
        return f"{build_project_root_object_key(project)}/workflows/project-values.json"

    def _load(self, project):
        """第一次使用时核验项目和格式。损坏的数据不允许静默覆盖。"""
        if project not in self._projects:
            path = self._key(project)
            values = {}
            if self.storage.resolve(path).is_file():
                doc = self.storage.read_json(path)
                if not isinstance(doc, dict) or doc.get("format") != FORMAT or doc.get("project") != project:
                    raise InvalidRequestError("保留变量文件与当前项目或格式不符")
                values = _bounded(doc.get("values"))
                if not isinstance(values, dict) or any(
                    not isinstance(row, dict) or row.get("retain") is not True
                    or "value" not in row
                    for row in values.values()
                ):
                    raise InvalidRequestError("保留变量记录无效")
                values = {name: {"retain": True, "value": row["value"]} for name, row in values.items()}
            self._projects[project] = values
        return self._projects[project]

    def snapshot(self, project, allowed):
        """按实例所属项目和变量名读取，空值与未赋值分别处理。"""
        reads = [(node, name) for node, (op, name, _) in allowed.items() if op == "get"]
        if not reads:
            return {}
        with self._lock:
            values = self._load(project)
            return {node: deepcopy(values[name]["value"]) for node, name in reads if name in values}

    def commit(self, project, allowed, changes):
        """整批校验后写入。累计节点只提交增量，不能用执行前的快照覆盖其他应用。"""
        with self._lock:
            previous = self._load(project)
            values = previous.copy()
            touched = set()
            for node, value in changes:
                if node not in allowed:
                    raise InvalidRequestError("入口无权写入该项目变量")
                op, name, retain = allowed[node]
                touched.add(name)
                if op not in ("set", "increment", "clear"):
                    raise InvalidRequestError("入口无权写入该项目变量")
                current = values.get(name)
                if op == "clear":
                    values.pop(name, None)
                    continue
                if op == "increment":
                    base = current["value"] if current else 0
                    if type(base) is not int or type(value) is not int:
                        raise InvalidRequestError("项目计数只允许整数")
                    value += base
                values[name] = {"retain": retain, "value": value}
            values = _bounded(values)
            # 清除或改为不保留时也要同步磁盘，避免旧值在重启后重新出现。
            if any(table.get(name, {}).get("retain") for name in touched for table in (previous, values)):
                retained = {k: v for k, v in values.items() if v["retain"]}
                self.storage.write_json(self._key(project), {
                    "format": FORMAT, "project": project, "values": retained,
                })
            self._projects[project] = values
            return {name: (previous.get(name), values.get(name)) for name in touched}
