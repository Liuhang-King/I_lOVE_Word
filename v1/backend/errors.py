# -*- coding: utf-8 -*-
"""业务异常定义，由 HTTP 分发层统一转换为契约响应包装。"""

from .constants import ERR_INTERNAL, HTTP_STATUS_BY_CODE


class ApiError(Exception):
    """带错误码与中文提示的业务异常。"""

    def __init__(self, code: int, message: str, http_status: int = None, data=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status or HTTP_STATUS_BY_CODE.get(code, 500)
        self.data = data

    def to_response(self):
        return {"code": self.code, "message": self.message, "data": self.data}


def internal_error(exc: Exception) -> ApiError:
    """将未预期异常包装为 5000 服务内部错误。"""
    return ApiError(ERR_INTERNAL, "服务内部错误：%s" % exc)
