"""WSGI 外壳：路由、统一封套、鉴权、事务、幂等、游标分页。

为什么不用 FastAPI：打印站已有一套 FastAPI，但本仓要能被无依赖部署（诊断站就是纯 WSGI）。
运行时只依赖 psycopg，其余全部标准库；OpenAPI 文档手写并由测试保证「写了的都在、在的都能调」。
"""
from __future__ import annotations

import json
import logging
import re
import time
import traceback
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import parse_qs, unquote

from . import auth
from .db import Pool, decode_cursor, encode_cursor, jsonable, jsonb
from .errors import ApiError, BadRequest, NotFound, TooLarge, Unauthorized
from .settings import Settings

log = logging.getLogger("siyue.api")

ROUTE_TOKEN = re.compile(r"\{([a-z_]+)\}")


@dataclass
class Reply:
    data: Any = None
    meta: dict = field(default_factory=dict)
    status: int = 200
    headers: dict = field(default_factory=dict)


@dataclass
class Ctx:
    settings: Settings
    conn: Any
    principal: auth.Principal
    method: str
    path: str
    params: dict[str, str]
    query: dict[str, list[str]]
    body: dict
    request_id: str

    # ---- 查询参数小工具 ----
    def q(self, name: str, default: str = "") -> str:
        values = self.query.get(name) or []
        return (values[0] if values else default).strip()

    def q_int(self, name: str, default: int = 0, lo: int | None = None,
              hi: int | None = None) -> int:
        raw = self.q(name)
        if not raw:
            return default
        try:
            value = int(raw)
        except ValueError:
            raise BadRequest(f"{name} 必须是整数")
        if lo is not None and value < lo:
            raise BadRequest(f"{name} 不能小于 {lo}")
        if hi is not None and value > hi:
            return hi
        return value

    def q_flag(self, name: str) -> bool | None:
        raw = self.q(name).lower()
        if raw in ("1", "true", "yes"):
            return True
        if raw in ("0", "false", "no"):
            return False
        return None

    def page(self) -> tuple[int, Any]:
        limit = self.q_int("limit", self.settings.page_default, lo=1, hi=self.settings.page_max)
        return limit, decode_cursor(self.q("cursor"))


def paginate(items: list[dict], limit: int, key_field: str) -> tuple[list[dict], dict]:
    """items 必须多取一行用来判断还有没有下一页。"""
    has_more = len(items) > limit
    items = items[:limit]
    meta = {"limit": limit, "has_more": has_more,
            "next_cursor": encode_cursor(items[-1][key_field]) if items and has_more else None}
    return items, meta


class Router:
    def __init__(self):
        self._routes: list[tuple[str, tuple[str, ...], str, Callable]] = []

    def _add(self, method: str, pattern: str, handler: Callable) -> None:
        self._routes.append((method, tuple(p for p in pattern.strip("/").split("/")), pattern, handler))

    def get(self, pattern: str):
        return lambda fn: (self._add("GET", pattern, fn), fn)[1]

    def post(self, pattern: str):
        return lambda fn: (self._add("POST", pattern, fn), fn)[1]

    def put(self, pattern: str):
        return lambda fn: (self._add("PUT", pattern, fn), fn)[1]

    def patch(self, pattern: str):
        return lambda fn: (self._add("PATCH", pattern, fn), fn)[1]

    def delete(self, pattern: str):
        return lambda fn: (self._add("DELETE", pattern, fn), fn)[1]

    def match(self, method: str, path: str):
        parts = [unquote(p) for p in path.strip("/").split("/")]
        allowed = set()
        for m, tmpl, pattern, handler in self._routes:
            if len(tmpl) != len(parts):
                continue
            params = {}
            for got, want in zip(parts, tmpl):
                m2 = ROUTE_TOKEN.fullmatch(want)
                if m2:
                    params[m2.group(1)] = got
                elif got != want:
                    break
            else:
                if m == method:
                    return handler, params
                allowed.add(m)
        if allowed:
            raise ApiError("方法不允许", status=405, code="method_not_allowed",
                           headers={"Allow": ", ".join(sorted(allowed))})
        raise NotFound("接口不存在", details={"path": path})

    def routes(self):
        return list(self._routes)


def _json_response(start, status: int, payload: dict, headers: list[tuple[str, str]], head: bool):
    body = json.dumps(jsonable(payload), ensure_ascii=False).encode("utf-8")
    start(f"{status} {_reason(status)}", [
        ("Content-Type", "application/json; charset=utf-8"),
        ("Content-Length", str(len(body))),
        *headers,
    ])
    if not head:
        return [body]
    return []


_REASONS = {200: "OK", 201: "Created", 204: "No Content", 400: "Bad Request", 401: "Unauthorized",
            403: "Forbidden", 404: "Not Found", 405: "Method Not Allowed", 409: "Conflict",
            413: "Payload Too Large", 422: "Unprocessable Entity", 500: "Internal Server Error",
            503: "Service Unavailable"}


def _reason(status: int) -> str:
    return _REASONS.get(status, "OK")


class App:
    def __init__(self, settings: Settings, router: Router):
        self.settings = settings
        self.router = router
        self.pool = Pool(settings.dsn, settings.pool_size)

    # ---------------------------------------------------------------- 入口
    def __call__(self, environ, start_response):
        method = (environ.get("REQUEST_METHOD") or "GET").upper()
        head = method == "HEAD"
        if head:
            method = "GET"
        path = environ.get("PATH_INFO") or "/"
        rid = (environ.get("HTTP_X_REQUEST_ID") or "").strip()[:64] or uuid.uuid4().hex[:16]
        started = time.time()
        headers = [("X-Request-Id", rid), ("Cache-Control", "no-store")]
        if self.settings.allowed_origin:
            headers += [("Access-Control-Allow-Origin", self.settings.allowed_origin),
                        ("Access-Control-Allow-Headers", "Authorization, Content-Type, X-API-Key, Idempotency-Key"),
                        ("Access-Control-Allow-Methods", "GET, POST, PUT, PATCH, DELETE, OPTIONS"),
                        ("Vary", "Origin")]

        if method == "OPTIONS":
            start_response("204 No Content", headers + [("Content-Length", "0")])
            return [b""]

        if path.rstrip("/") == "/health":
            return _json_response(start_response, 200, {"data": self.health()}, headers, head)

        conn = None
        try:
            handler, params = self.router.match(method, path)
            body = self._read_body(environ)
            qs = parse_qs(environ.get("QUERY_STRING") or "", keep_blank_values=False)
            conn = self.pool.acquire()
            principal = auth.resolve(conn, _headers(environ), self.settings)
            idem = (environ.get("HTTP_IDEMPOTENCY_KEY") or "").strip()[:120]
            if idem:
                cached = self._idem_get(conn, idem, method, path)
                if cached:
                    return _json_response(start_response, cached["status"], cached["body"], headers, head)
            ctx = Ctx(self.settings, conn, principal, method, path, params, qs, body, rid)
            result = handler(ctx)
            reply = result if isinstance(result, Reply) else Reply(data=result)
            payload = {"data": reply.data}
            if reply.meta:
                payload["meta"] = reply.meta
            payload["request_id"] = rid
            conn.commit()
            if idem:
                self._idem_put(conn, idem, method, path, reply.status, payload)
            merged = headers + list(reply.headers.items())
            return _json_response(start_response, reply.status, payload, merged, head)
        except ApiError as exc:
            if conn:
                conn.rollback()
            payload = {"error": {"code": exc.code, "message": exc.message}, "request_id": rid}
            if exc.details:
                payload["error"]["details"] = exc.details
            merged = headers + list(exc.headers.items())
            return _json_response(start_response, exc.status, payload, merged, head)
        except Exception as exc:  # 兜底：不让堆栈漏到响应里，但日志要全
            if conn:
                conn.rollback()
            log.error("未处理异常 %s %s rid=%s\n%s", method, path, rid, traceback.format_exc())
            payload = {"error": {"code": "internal", "message": "服务内部错误，请把 request_id 报给维护者"},
                       "request_id": rid}
            return _json_response(start_response, 500, payload, headers, head)
        finally:
            if conn is not None:
                self.pool.release(conn)
            log.debug("%s %s %s %.0fms rid=%s", method, path,
                      "ok", (time.time() - started) * 1000, rid)

    # ---------------------------------------------------------------- 内部
    def health(self) -> dict:
        state = {"ok": True, "service": "siyue-core", "db": "unknown"}
        conn = None
        try:
            conn = self.pool.acquire(timeout=2)
            with conn.cursor() as cur:
                cur.execute("SELECT current_database() AS db, "
                            "(SELECT count(*) FROM core.schema_migration) AS migrations")
                row = cur.fetchone()
            state.update(db=row["db"], migrations=row["migrations"])
        except Exception as exc:
            state.update(ok=False, db=f"error: {exc}"[:200])
        finally:
            if conn is not None:
                self.pool.release(conn)
        return state

    def _read_body(self, environ) -> dict:
        try:
            length = int(environ.get("CONTENT_LENGTH") or 0)
        except ValueError:
            raise BadRequest("Content-Length 无效")
        if length <= 0:
            return {}
        if length > self.settings.body_max:
            raise TooLarge(f"请求体超过 {self.settings.body_max} 字节")
        raw = environ["wsgi.input"].read(length)
        try:
            data = json.loads(raw or b"{}")
        except json.JSONDecodeError:
            raise BadRequest("请求体不是合法 JSON")
        if not isinstance(data, dict):
            raise BadRequest("请求体必须是 JSON 对象")
        return data

    def _idem_get(self, conn, key: str, method: str, path: str):
        with conn.cursor() as cur:
            cur.execute("""SELECT status, body, method, path FROM core.idempotency WHERE key = %s""",
                        (key,))
            row = cur.fetchone()
        if not row:
            return None
        if row["method"] != method or row["path"] != path:
            raise ApiError("Idempotency-Key 已用于另一个请求", status=409, code="conflict")
        return {"status": row["status"], "body": row["body"]}

    def _idem_put(self, conn, key: str, method: str, path: str, status: int, payload: dict) -> None:
        with conn.cursor() as cur:
            cur.execute("""INSERT INTO core.idempotency(key, method, path, status, body)
                           VALUES (%s,%s,%s,%s,%s) ON CONFLICT (key) DO NOTHING""",
                        (key, method, path, status, jsonb(payload)))
        conn.commit()


def _headers(environ) -> dict[str, str]:
    out = {"content-type": environ.get("CONTENT_TYPE") or ""}
    for key, value in environ.items():
        if key.startswith("HTTP_"):
            out[key[5:].replace("_", "-").lower()] = value
    return out


def build(settings: Settings) -> App:
    from . import api  # 延迟导入，避免循环

    return App(settings, api.router)
