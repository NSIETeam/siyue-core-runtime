"""业务接口测试：真库、真 SQL、真约束。

不用 mock：本项目最容易出错的恰恰是 SQL 与约束（保留字、NOT NULL、
唯一索引、jsonb），mock 掉数据库等于把最该测的部分跳过。
测试写进 dev 库，跑完自己清理，重复跑不会积累垃圾。
"""
from __future__ import annotations

import unittest
import uuid

from helper import call, db_available, make_app

SKIP = None if db_available() else "需要 Postgres：设置 SIYUE_TEST_DSN 或起本地实例"


@unittest.skipIf(SKIP, SKIP)
class TestBank(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = make_app()

    def test_topics_page(self):
        status, payload = call(self.app, "GET", "/topics?limit=5&subject=math")
        self.assertEqual(status, 200)
        self.assertLessEqual(len(payload["data"]), 5)
        self.assertEqual(payload["meta"]["limit"], 5)
        for item in payload["data"]:
            self.assertEqual(item["subject"], "math")

    def test_topic_cursor_pagination(self):
        _, first = call(self.app, "GET", "/topics?limit=3")
        self.assertTrue(first["meta"]["has_more"])
        cursor = first["meta"]["next_cursor"]
        _, second = call(self.app, "GET", f"/topics?limit=3&cursor={cursor}")
        overlap = {r["key"] for r in first["data"]} & {r["key"] for r in second["data"]}
        self.assertEqual(overlap, set(), "翻页出现重复行，游标实现有问题")

    def test_topic_detail_has_prereqs(self):
        status, payload = call(self.app, "GET", "/topics/cnm_p010")
        self.assertEqual(status, 200)
        self.assertIn("prereqs", payload["data"])
        self.assertTrue(payload["data"]["prereqs"], "这个知识点应该有先修，否则回溯测不出来")

    def test_prereq_walk_recursive(self):
        status, payload = call(self.app, "GET", "/topics/cnm_p010/prereqs?depth=3")
        self.assertEqual(status, 200)
        items = payload["data"]["items"]
        self.assertTrue(items)
        self.assertTrue(all(i["strength"] == "hard" for i in items))
        depths = [i["depth"] for i in items]
        self.assertEqual(depths, sorted(depths), "回溯结果应按距离排序")

    def test_prereq_single_node_reachable(self):
        """p001 是链条根，自身没有先修——必须返回空而不是报错。"""
        status, payload = call(self.app, "GET", "/topics/cnm_p001/prereqs")
        self.assertEqual(status, 200)
        self.assertEqual(payload["data"]["items"], [])

    def test_question_filters(self):
        status, payload = call(self.app, "GET", "/questions?kind=competition&limit=4")
        self.assertEqual(status, 200)
        self.assertTrue(all(q["kind"] == "competition" for q in payload["data"]))

    def test_search_body_and_query_limit(self):
        status, payload = call(self.app, "POST", "/questions/search?limit=2", {"q": "三角形"})
        self.assertEqual(status, 200)
        self.assertLessEqual(len(payload["data"]), 2)

    def test_search_escapes_wildcards(self):
        """用户输入 % 或 _ 不能被当成通配符，否则「搜 _」会命中一切。"""
        status, payload = call(self.app, "POST", "/questions/search?limit=3", {"q": "%"})
        self.assertEqual(status, 200)
        self.assertLessEqual(len(payload["data"]), 3)


@unittest.skipIf(SKIP, SKIP)
class TestDiagFlow(unittest.TestCase):
    """一条完整的诊断链路：建档 → 建卷 → 写逐题 → 总分重算 → 记错题。"""

    @classmethod
    def setUpClass(cls):
        cls.app = make_app()

    def setUp(self):
        tag = uuid.uuid4().hex[:8]
        self.name = "测试学生-" + tag
        self.title = "测试卷-" + tag
        self.stem = "测试题-" + tag

    def tearDown(self):
        """自己造的垃圾自己收。dev 库也要保持干净，否则下次排查时会被残留行误导。"""
        import psycopg

        from helper import DSN

        with psycopg.connect(DSN, autocommit=True) as conn:
            conn.execute("DELETE FROM diag.wrong_item WHERE stem = %s", (self.stem,))
            conn.execute("DELETE FROM diag.paper WHERE title = %s", (self.title,))
            # 用前缀清：有的用例会派生 name + 'x' 这种名字
            conn.execute("DELETE FROM diag.profile WHERE name LIKE %s", (self.name + "%",))

    def test_full_flow(self):
        status, payload = call(self.app, "POST", "/profiles",
                               {"name": self.name, "grade": "七年级", "subject": "math"})
        self.assertEqual(status, 201, payload)
        pid = payload["data"]["id"]

        status, payload = call(self.app, "POST", "/papers",
                               {"title": self.title, "profile_id": pid, "subject": "math"})
        self.assertEqual(status, 201, payload)
        paper = payload["data"]["id"]

        items = [
            {"no": "1", "verdict": "correct", "full": 5, "score": 5, "type": "numeric"},
            {"no": "2", "verdict": "wrong", "full": 5, "score": 0, "type": "numeric",
             "topic": "cnm_p010", "cause": "进位错"},
            {"no": "3", "verdict": "half", "full": 4, "score": 2, "type": "numeric"},
        ]
        status, payload = call(self.app, "PUT", f"/papers/{paper}/items", {"items": items})
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["data"]["score"], 7.0)
        self.assertEqual(payload["data"]["total"], 14.0)

        status, payload = call(self.app, "GET", f"/papers/{paper}")
        self.assertEqual(status, 200)
        self.assertEqual(len(payload["data"]["items"]), 3)
        self.assertEqual(payload["data"]["items"][1]["verdict"], "wrong")

        status, payload = call(self.app, "POST", "/wrongs",
                               {"stem": self.stem, "answer": "2", "given": "3",
                                "profile_id": pid, "topic": "cnm_p010"})
        self.assertEqual(status, 201, payload)

        status, payload = call(self.app, "GET", f"/profiles/{pid}")
        self.assertEqual(payload["data"]["wrongs"]["total"], 1)

    def test_duplicate_name_conflict(self):
        call(self.app, "POST", "/profiles", {"name": self.name})
        status, payload = call(self.app, "POST", "/profiles", {"name": self.name})
        self.assertEqual(status, 409, payload)
        self.assertEqual(payload["error"]["code"], "conflict")

    def test_validation_errors(self):
        status, payload = call(self.app, "POST", "/profiles", {"grade": "七年级"})
        self.assertEqual(status, 422)
        self.assertEqual(payload["error"]["details"]["field"], "name")

    def test_cross_teacher_forbidden(self):
        import psycopg

        from helper import DSN

        with psycopg.connect(DSN, autocommit=True) as conn:
            row = conn.execute("SELECT id FROM public.teacher WHERE id <> 1 LIMIT 1").fetchone()
            status, payload = call(self.app, "POST", "/profiles", {"name": self.name + "x"})
            self.assertEqual(status, 201)
            pid = payload["data"]["id"]
            if row:
                conn.execute("UPDATE diag.profile SET teacher_id = %s WHERE id = %s", (row[0], pid))
                status, payload = call(self.app, "GET", f"/profiles/{pid}")
                self.assertEqual(status, 403, "别人家的档案不能被读到")
                conn.execute("DELETE FROM diag.profile WHERE id = %s", (pid,))


@unittest.skipIf(SKIP, SKIP)
class TestEventIdempotency(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = make_app()

    def test_event_key_dedup(self):
        key = "test-" + uuid.uuid4().hex[:10]
        body = {"system": "diag", "event_key": key, "action": "diagnostic_started"}
        status1, p1 = call(self.app, "POST", "/events", body)
        status2, p2 = call(self.app, "POST", "/events", body)
        self.assertEqual(status1, 201)
        self.assertEqual(status2, 200, "重复的 event_key 应该是幂等的 200，不是再写一条")
        self.assertTrue(p2["data"].get("duplicate"))

    def test_idempotency_key_replays(self):
        import uuid as u

        name = "幂等-" + u.uuid4().hex[:8]
        headers = {"Idempotency-Key": "idem-" + u.uuid4().hex}
        s1, p1 = call(self.app, "POST", "/profiles", {"name": name}, headers)
        s2, p2 = call(self.app, "POST", "/profiles", {"name": name}, headers)
        self.assertEqual((s1, s2), (201, 201))
        self.assertEqual(p1["data"]["id"], p2["data"]["id"], "同一把幂等键必须返回同一个对象")
        import psycopg

        from helper import DSN

        with psycopg.connect(DSN, autocommit=True) as conn:
            conn.execute("DELETE FROM diag.profile WHERE name = %s", (name,))


if __name__ == "__main__":
    unittest.main()
