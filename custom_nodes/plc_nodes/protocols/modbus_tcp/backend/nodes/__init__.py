"""Modbus TCP 读写与等待节点的静态注册表。"""

from . import read_value, wait_condition, write_result_signals, write_value

NODE_HANDLERS = {
    node.NODE_TYPE_ID: node.handle_node
    for node in (read_value, wait_condition, write_value, write_result_signals)
}
