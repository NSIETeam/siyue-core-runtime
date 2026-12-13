"""文档归属：绑定老师走 t:<id>，未绑定 staff 走 s:<uuid>。

这条规则解决的是真实人口缺口：389 个可登录老师里只有 16 个在 public.teacher 有行，
其余 369 人原先「能读不能存」。测试要守住两件事：
  1. 有老师的身份行为与以前完全一致；
  2. 没老师的身份能存自己的数据，但看不到别人的。
"""
from __future__ import annotations

import unittest
import uuid

from helper import call, db_available, make_app

SKIP = None if db_available() else "需要 Postgres：设置 SIYUE_TEST_DSN 或起本地实例"


class TestOwnerKey(unittest.TestCase):
    """纯逻辑：不连库也能跑，避免数据库不可用时这层没被测到。"""

    def test_owner_shapes(self):
        from siyue.auth import Principal

        self.assertEqual(Principal(kind="staff", teacher_id=7).owner, "t:7")
        self.assertEqual(Principal(kind="staff", teacher_id=None,
                                   meta={"staff_id": "abc"}).owner, "s:abc")
        # 系统密钥没有归属，不能写"自己的"数据
        self.assertIsNone(Principal(kind="key", teacher_id=None, name="cli").owner)


@unittest.skipIf(SKIP, SKIP)
class TestDocuments(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = make_app()
        cls.ns = "test:owner:" + uuid.uuid4().hex[:8]

    def test_roundtrip_as_teacher(self):
        status, payload = call(self.app, "PUT", f"/documents/{self.ns}/s1",
                               {"payload": {"n": 1}})
        self.assertEqual(status, 200, payload)
        rev = payload["data"]["rev"]

        status, payload = call(self.app, "GET", f"/documents/{self.ns}/s1")
        self.assertEqual(status, 200)
        self.assertEqual(payload["data"]["payload"], {"n": 1})

        # rev 对不上必须 409，并把线上那版带回来
        status, payload = call(self.app, "PUT", f"/documents/{self.ns}/s1",
                               {"payload": {"n": 2}, "rev": rev + 99})
        self.assertEqual(status, 409)
        self.assertEqual(payload["error"]["details"]["rev"], rev)

        status, payload = call(self.app, "GET", f"/documents?namespace={self.ns}")
        self.assertEqual(status, 200)
        self.assertEqual([item["key"] for item in payload["data"]], ["s1"])

        status, _ = call(self.app, "DELETE", f"/documents/{self.ns}/s1")
        self.assertEqual(status, 200)
        status, _ = call(self.app, "GET", f"/documents/{self.ns}/s1")
        self.assertEqual(status, 404)

    def test_key_without_teacher_is_forbidden(self):
        import psycopg

        from helper import DSN
        from siyue import auth

        raw = "sk_test_" + uuid.uuid4().hex
        with psycopg.connect(DSN, autocommit=True) as conn:
            conn.execute("""INSERT INTO core.api_key(name, prefix, key_hash, scopes, teacher_id)
                            VALUES ('test-owner', %s, %s, '{read,write}', NULL)""",
                         (raw[:11], auth.hash_key(raw)))
        try:
            status, payload = call(self.app, "PUT", f"/documents/{self.ns}/k1",
                                   {"payload": {"n": 1}},
                                   headers={"Authorization": "Bearer " + raw})
            self.assertEqual(status, 403, payload)
            self.assertEqual(payload["error"]["code"], "forbidden")
        finally:
            with psycopg.connect(DSN, autocommit=True) as conn:
                conn.execute("DELETE FROM core.api_key WHERE name = 'test-owner'")

    def test_staff_document_invisible_to_teacher(self):
        """未绑定 staff 的数据按 s:<uuid> 独立存放，老师查不到（也就不会串数据）。"""
        import psycopg

        from helper import DSN

        with psycopg.connect(DSN, autocommit=True) as conn:
            conn.execute("""INSERT INTO core.document(owner, teacher_id, namespace, key, payload)
                            VALUES (%s, NULL, %s, 'staff-only', '{"n":9}'::jsonb)""",
                         ("s:" + str(uuid.uuid4()), self.ns))
        status, _ = call(self.app, "GET", f"/documents/{self.ns}/staff-only")
        self.assertEqual(status, 404)
        status, payload = call(self.app, "GET", f"/documents?namespace={self.ns}")
        self.assertEqual([item["key"] for item in payload["data"]], [])
        with psycopg.connect(DSN, autocommit=True) as conn:
            conn.execute("DELETE FROM core.document WHERE namespace = %s", (self.ns,))


if __name__ == "__main__":
    unittest.main()
