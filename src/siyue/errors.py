"""统一错误模型。

对外只暴露 code + message，绝不把 SQL 或堆栈吐给调用方——那既是安全问题，
也让 CLI 的报错处理无从下手（每次文案不同就没法判类型）。
"""
from __future__ import annotations


class ApiError(Exception):
    status = 500
    code = "internal"

    def __init__(self, message: str = "", *, details=None, status: int | None = None,
                 code: str | None = None, headers: dict[str, str] | None = None):
        super().__init__(message or self.code)
        self.message = message or self.code
        self.details = details
        self.status = status or self.status
        self.code = code or self.code
        self.headers = headers or {}


class BadRequest(ApiError):
    status, code = 400, "bad_request"


class Unauthorized(ApiError):
    status, code = 401, "unauthorized"


class Forbidden(ApiError):
    status, code = 403, "forbidden"


class NotFound(ApiError):
    status, code = 404, "not_found"


class Conflict(ApiError):
    status, code = 409, "conflict"


class TooLarge(ApiError):
    status, code = 413, "too_large"


class Unprocessable(ApiError):
    status, code = 422, "unprocessable"


class Unavailable(ApiError):
    status, code = 503, "unavailable"


def field(payload: dict, name: str, *, kind: type | tuple = str, required: bool = True,
          default=None, choices: tuple | None = None, limit: int = 0):
    """取一个入参并校验。失败直接抛 422，附带字段名——CLI 靠这个定位问题。"""
    value = payload.get(name, default)
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise Unprocessable(f"缺少字段 {name}", details={"field": name})
        return None
    if kind is int:
        try:
            value = int(value)
        except (TypeError, ValueError):
            raise Unprocessable(f"{name} 必须是整数", details={"field": name})
    elif kind is bool:
        if not isinstance(value, bool):
            raise Unprocessable(f"{name} 必须是布尔值", details={"field": name})
    elif kind is str:
        value = str(value).strip()
        if limit and len(value) > limit:
            raise Unprocessable(f"{name} 超长（上限 {limit}）", details={"field": name})
    if choices and value not in choices:
        raise Unprocessable(f"{name} 只能是 {'/'.join(choices)}", details={"field": name})
    return value
