"""数据库访问层。

三件事：
1. 一个有界连接池。WSGI 是多线程的，每个请求新建连接在 200 QPS 下会把
   PG 的 backend 打满，所以复用；池空就阻塞等，等不到就 503 而不是无限排队。
2. 类型转换。psycopg 回的是 datetime/Decimal/UUID，直接 json.dumps 会炸，
   统一在出口处转成 JSON 可表示的类型。
3. 游标分页。用 keyset 而不是 OFFSET：偏移量分页在数据变动时会漏行/重行。
"""
from __future__ import annotations

import base64
import decimal
import json
import queue
import threading
import uuid
from datetime import date, datetime, time
from typing import Any, Iterable

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .errors import Unavailable

# schema 顺序固定，避免 search_path 影响函数解析
SEARCH_PATH = "core,bank,edu,diag,public"


class Pool:
    """极简连接池：懒创建、用完归还、拿不到就报 503。"""

    def __init__(self, dsn: str, size: int = 8):
        self.dsn = dsn
        self.size = max(1, size)
        self._q: queue.LifoQueue = queue.LifoQueue(maxsize=self.size)
        self._made = 0
        self._lock = threading.Lock()

    def _new(self):
        conn = psycopg.connect(
            self.dsn, row_factory=dict_row, autocommit=False, connect_timeout=10,
            options=f"-c search_path={SEARCH_PATH}")
        with self._lock:
            self._made += 1
        return conn

    def acquire(self, timeout: float = 5.0):
        try:
            return self._q.get_nowait()
        except queue.Empty:
            pass
        with self._lock:
            can_grow = self._made < self.size
            if can_grow:
                self._made += 1          # 先占位，避免并发下超建
        if can_grow:
            try:
                return self._new()
            except Exception as exc:
                with self._lock:
                    self._made -= 1
                raise Unavailable(f"连不上数据库：{exc}") from exc
        try:
            return self._q.get(timeout=timeout)
        except queue.Empty:
            raise Unavailable("数据库连接池已满，请稍后重试")

    def release(self, conn) -> None:
        if conn is None:
            return
        broken = getattr(conn, "closed", False) or conn.broken
        if broken:
            with self._lock:
                self._made -= 1
            return
        try:
            conn.rollback()              # 归还前清掉未提交的事务，防止脏状态串到下一个请求
        except Exception:
            with self._lock:
                self._made -= 1
            return
        try:
            self._q.put_nowait(conn)
        except queue.Full:
            conn.close()
            with self._lock:
                self._made -= 1

    def close_all(self) -> None:
        while True:
            try:
                self._q.get_nowait().close()
            except queue.Empty:
                return


def jsonable(value: Any) -> Any:
    """把 psycopg 返回的类型转成能进 JSON 的类型。"""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, decimal.Decimal):
        return float(value)
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, dict):
        return {k: jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(v) for v in value]
    if isinstance(value, memoryview):
        return base64.b64encode(bytes(value)).decode()
    return str(value)


def rows(cur) -> list[dict]:
    return [{k: jsonable(v) for k, v in row.items()} for row in cur.fetchall()]


def one(cur) -> dict | None:
    row = cur.fetchone()
    return {k: jsonable(v) for k, v in row.items()} if row else None


def encode_cursor(value: Any) -> str | None:
    if value is None:
        return None
    raw = json.dumps(jsonable(value), separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def decode_cursor(cursor: str | None) -> Any:
    if not cursor:
        return None
    pad = "=" * (-len(cursor) % 4)
    try:
        return json.loads(base64.urlsafe_b64decode(cursor + pad))
    except Exception:
        raise Unavailable("分页游标无效") from None


def jsonb(value: Any) -> Jsonb:
    return Jsonb(value, dumps=lambda v: json.dumps(v, ensure_ascii=False))


def placeholders(items: Iterable[Any]) -> str:
    return ",".join(["%s"] * len(list(items)))
