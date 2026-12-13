"""线上用哪个 WSGI 服务器。

wsgiref 只讲 HTTP/1.0，nginx 到 8310 的每条连接都用一次就关；四端同时刷新时
连接建立 + 单线程排队的开销会体现在首字节上。waitress 讲 HTTP/1.1、固定线程池、
连接可复用，内存是常数。

测两件事：
  1. 装了 waitress 就走 waitress（这里用假模块验证调用参数，不真的监听端口）；
  2. 没装 waitress 不能崩，要静默退回标准库实现。
"""
from __future__ import annotations

import sys
import types
import unittest

from siyue import serve as serve_mod


class TestWaitressPreferred(unittest.TestCase):
    def setUp(self):
        self._saved = sys.modules.get("waitress")

    def tearDown(self):
        if self._saved is None:
            sys.modules.pop("waitress", None)
        else:
            sys.modules["waitress"] = self._saved

    def test_uses_waitress_with_bounded_pool(self):
        calls = {}
        fake = types.ModuleType("waitress")

        def fake_serve(app, **kw):
            calls["app"] = app
            calls.update(kw)

        fake.serve = fake_serve
        sys.modules["waitress"] = fake

        settings = types.SimpleNamespace(host="127.0.0.1", port=8310)
        ok = serve_mod._serve_waitress(object(), settings)

        self.assertTrue(ok)
        self.assertEqual(calls["host"], "127.0.0.1")
        self.assertEqual(calls["port"], 8310)
        self.assertEqual(calls["threads"], serve_mod.THREADS)
        self.assertEqual(calls["connection_limit"], serve_mod.CONNECTION_LIMIT)
        self.assertEqual(calls["channel_timeout"], 30)

    def test_falls_back_without_waitress(self):
        sys.modules["waitress"] = None  # import 会抛 ImportError
        settings = types.SimpleNamespace(host="127.0.0.1", port=8310)
        self.assertFalse(serve_mod._serve_waitress(object(), settings))


if __name__ == "__main__":
    unittest.main()
