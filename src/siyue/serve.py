"""本地/单机启动器。

优先用 waitress（HTTP/1.1 + 连接复用 + 固定线程池），没有装 waitress 时退回
标准库的多线程 WSGI（HTTP/1.0，每请求一条连接）。

为什么不是「能跑就行」：wsgiref 只讲 HTTP/1.0，nginx 每转一次请求都得新开
一条到 8310 的 TCP，连接来不及复用，四端同时刷新时排队时间肉眼可见。
waitress 一条连接能跑到底，线程池封顶，内存也是常数。
"""
from __future__ import annotations

import logging
import signal
import sys
from socketserver import ThreadingMixIn
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

from .settings import Settings

# 线程数按「四端 + 定时任务同时打」估：8 条够用，再多只会白占栈内存
THREADS = 8
CONNECTION_LIMIT = 128


class _Threading(ThreadingMixIn, WSGIServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 64


class _Quiet(WSGIRequestHandler):
    def log_message(self, fmt, *args):  # 访问日志由 App 自己打，这里静音
        pass


def _serve_waitress(app, settings: Settings) -> bool:
    try:
        from waitress import serve as waitress_serve
    except ImportError:
        return False
    waitress_serve(
        app,
        host=settings.host,
        port=settings.port,
        threads=THREADS,
        connection_limit=CONNECTION_LIMIT,
        channel_timeout=30,
        backlog=128,
        ident=None,
        clear_untrusted_proxy_headers=True,
    )
    return True


def serve(settings: Settings, *, quiet: bool = True) -> None:
    from .wsgi import build

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        datefmt="%H:%M:%S")
    if not settings.dsn:
        raise SystemExit("缺少 SIYUE_DSN")
    app = build(settings)
    logging.getLogger("siyue").info(
        "siyue-core 监听 http://%s:%s（dev=%s, teacher=%s）",
        settings.host, settings.port, settings.dev, settings.dev_teacher or "-")

    if _serve_waitress(app, settings):
        return

    logging.getLogger("siyue").warning("未安装 waitress，退回标准库 WSGI（HTTP/1.0）")
    handler = _Quiet if quiet else WSGIRequestHandler
    httpd = make_server(settings.host, settings.port, app,
                        server_class=_Threading, handler_class=handler)

    def stop(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    try:
        httpd.serve_forever(poll_interval=0.3)
    except KeyboardInterrupt:
        logging.getLogger("siyue").info("收到停止信号，正在退出")
    finally:
        httpd.server_close()


if __name__ == "__main__":
    from .settings import load

    serve(load())
    sys.exit(0)
