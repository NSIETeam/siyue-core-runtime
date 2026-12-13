"""接口契约测试：文档、路由、实际行为三者必须一致。

这条测试的价值在于「防止文档漂移」。手写的 OpenAPI 文档如果没人守，
三个月后调用方会按文档传参数，然后在线上收到 422。
"""
from __future__ import annotations

import unittest

from helper import call, make_app


class TestOpenapi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = make_app()

    def test_doc_route_parity(self):
        """openapi.build 在发现「文档有、代码无」时会直接抛异常。"""
        from siyue import openapi

        doc = openapi.build(__import__("siyue.api", fromlist=["router"]).router)
        self.assertEqual(doc["openapi"], "3.1.0")
        self.assertGreaterEqual(len(doc["paths"]), 20)

    def test_every_operation_documented(self):
        from siyue import openapi
        from siyue.api import router

        ops = {(m, p) for m, _t, p, _h in router.routes()}
        undocumented = [f"{m} {p}" for (m, p) in ops if (m, p) not in openapi.OPS]
        self.assertEqual(undocumented, [], f"这些接口没有文档说明：{undocumented}")

    def test_doc_served_and_paths_resolve(self):
        from siyue.api import router

        status, payload = call(self.app, "GET", "/openapi.json")
        self.assertEqual(status, 200)
        paths = payload["data"]["paths"]
        # 只断言「路由能匹配上」。真的发请求会把「对象不存在」的 404
        # 和「路由不存在」的 404 混在一起，测不出任何有用的东西。
        for path, methods in paths.items():
            probe = (path.replace("{key}", "cnm_p001").replace("{pid}", "x").replace("{wid}", "x")
                     .replace("{lid}", "x").replace("{jid}", "x").replace("{aid}", "1")
                     .replace("{kid}", "1"))
            for method in methods:
                handler, params = router.match(method.upper(), probe)
                self.assertTrue(callable(handler), f"{method.upper()} {path} 没匹配到处理函数")
                for name in params:
                    self.assertIn(name, path, f"{path} 多出了未知路径参数 {name}")


class TestEnvelope(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = make_app()

    def test_success_shape(self):
        status, payload = call(self.app, "GET", "/meta")
        self.assertEqual(status, 200)
        self.assertIn("data", payload)
        self.assertIn("request_id", payload)
        self.assertIn("counts", payload["data"])

    def test_error_shape_and_request_id(self):
        status, payload = call(self.app, "GET", "/topics/不存在")
        self.assertEqual(status, 404)
        self.assertEqual(payload["error"]["code"], "not_found")
        self.assertTrue(payload["request_id"])

    def test_request_id_echoed(self):
        status, payload = call(self.app, "GET", "/meta", headers={"X-Request-Id": "abc123"})
        self.assertEqual(status, 200)
        self.assertEqual(payload["request_id"], "abc123")

    def test_method_not_allowed(self):
        status, payload = call(self.app, "DELETE", "/meta")
        self.assertEqual(status, 405)
        self.assertEqual(payload["error"]["code"], "method_not_allowed")

    def test_bad_json(self):
        import io

        environ = {"REQUEST_METHOD": "POST", "PATH_INFO": "/questions/search",
                   "QUERY_STRING": "", "CONTENT_LENGTH": "3", "CONTENT_TYPE": "application/json",
                   "wsgi.input": io.BytesIO(b"{x}"), "SERVER_NAME": "t", "SERVER_PORT": "0"}
        statuses = []

        def start(status, headers, exc_info=None):
            statuses.append(int(status.split()[0]))

        self.app(environ, start)
        self.assertEqual(statuses[0], 400)


if __name__ == "__main__":
    unittest.main()
