"""测试脚手架：把 WSGI 应用当函数直接调，不起端口。

不起服务的好处是失败信息干净（没有「端口被占用」这种噪音），
而且能精确构造请求头去测鉴权分支。
"""
from __future__ import annotations

import io
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

DSN = os.environ.get("SIYUE_TEST_DSN",
                     "postgresql://postgres@127.0.0.1:55432/siyue_unify_dev")
DEV_TEACHER = int(os.environ.get("SIYUE_TEST_TEACHER", "1"))


def make_app():
    os.environ.setdefault("SIYUE_DSN", DSN)
    os.environ.setdefault("SIYUE_DEV", "1")
    os.environ.setdefault("SIYUE_DEV_TEACHER", str(DEV_TEACHER))
    from siyue.settings import load
    from siyue.wsgi import build

    return build(load())


def call(app, method: str, path: str, body=None, headers=None):
    """返回 (状态码, 解析后的 JSON)。"""
    raw = b""
    if body is not None:
        raw = json.dumps(body).encode()
    path_only, _, query = path.partition("?")
    environ = {
        "REQUEST_METHOD": method.upper(),
        "PATH_INFO": path_only,
        "QUERY_STRING": query,
        "CONTENT_LENGTH": str(len(raw)),
        "CONTENT_TYPE": "application/json",
        "wsgi.input": io.BytesIO(raw),
        "SERVER_NAME": "127.0.0.1",
        "SERVER_PORT": "0",
        "wsgi.url_scheme": "http",
    }
    for key, value in (headers or {}).items():
        environ["HTTP_" + key.upper().replace("-", "_")] = value
    captured = {}

    def start_response(status, response_headers, exc_info=None):
        captured["status"] = int(status.split()[0])
        captured["headers"] = dict(response_headers)

    payload = b"".join(app(environ, start_response))
    try:
        return captured["status"], json.loads(payload or b"{}")
    except json.JSONDecodeError:
        return captured["status"], {"raw": payload.decode("utf-8", "replace")}


def db_available() -> bool:
    try:
        import psycopg

        psycopg.connect(DSN, connect_timeout=3).close()
        return True
    except Exception:
        return False
