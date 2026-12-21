"""宿主和 SDK 共用的输入、配置错误，节点异常由调用边界统一处理。"""

from collections.abc import Mapping


class ServiceError(Exception):
    """描述可被 API 层稳定映射的服务错误。

    属性：
    - code：稳定错误码。
    - message：对外可见的错误消息。
    - status_code：对应的 HTTP 状态码。
    - details：附加错误细节。
    """

    def __init__(
        self,
        message: str,
        *,
        code: str,
        status_code: int,
        details: Mapping[str, object] | None = None,
    ) -> None:
        """初始化服务错误。

        参数：
        - message：错误消息。
        - code：稳定错误码。
        - status_code：HTTP 状态码。
        - details：附加错误细节。
        """

        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = dict(details or {})


class ServiceConfigurationError(ServiceError):
    """表示服务运行时配置不完整或不合法。"""

    def __init__(
        self,
        message: str = "服务配置不完整",
        *,
        details: Mapping[str, object] | None = None,
    ) -> None:
        """初始化服务配置错误。

        参数：
        - message：错误消息。
        - details：附加错误细节。
        """

        super().__init__(
            message,
            code="service_configuration_error",
            status_code=500,
            details=details,
        )


class InvalidRequestError(ServiceError):
    """表示当前请求内容不合法。"""

    def __init__(
        self,
        message: str = "请求内容不合法",
        *,
        details: Mapping[str, object] | None = None,
    ) -> None:
        """初始化请求内容错误。

        参数：
        - message：错误消息。
        - details：附加错误细节。
        """

        super().__init__(
            message, code="invalid_request", status_code=400, details=details
        )


class WorkflowInputError(ServiceError):
    """表示 Workflow 公开输入没有通过稳定契约校验。"""

    def __init__(
        self,
        message: str,
        *,
        code: str,
        details: Mapping[str, object] | None = None,
    ) -> None:
        """初始化带稳定错误码的 Workflow 输入错误。"""

        if not code.startswith("workflow_input_"):
            raise ValueError("Workflow 输入错误码必须以 workflow_input_ 开头")
        super().__init__(message, code=code, status_code=400, details=details)
