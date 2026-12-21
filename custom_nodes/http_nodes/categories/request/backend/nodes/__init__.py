"""声明本包处理器，安装校验与执行使用同一份静态登记。"""

from .http_request import NODE_TYPE_ID, handle_node

NODE_HANDLERS = {NODE_TYPE_ID: handle_node}
