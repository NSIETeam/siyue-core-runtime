"""导入的幂等性：重复跑不能翻倍，也不能把学科改错。

失败模式很具体：ON CONFLICT 里漏写某一列，第一次导入是对的，
第二次重跑就把那列重置成默认值——而且没人会发现。
"""
from __future__ import annotations

import unittest

from helper import DSN, db_available

SKIP = None if db_available() else "需要 Postgres"


@unittest.skipIf(SKIP, SKIP)
class TestIngest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import psycopg
        from psycopg.rows import dict_row

        cls.conn = psycopg.connect(DSN, autocommit=True, row_factory=dict_row)

    @classmethod
    def tearDownClass(cls):
        cls.conn.close()

    def count(self, sql: str) -> int:
        with self.conn.cursor() as cur:
            cur.execute(sql)
            return cur.fetchone()["n"]

    def test_topics_rerun_is_idempotent(self):
        from pathlib import Path

        from siyue import ingest

        path = ingest.DIAG_ROOT / "data/topics.json"
        if not path.exists():
            self.skipTest("本机没有 topics.json")
        before = self.count("SELECT count(*) AS n FROM bank.topic")
        ingest.ingest_topics(self.conn, path, limit=50)
        mid = self.count("SELECT count(*) AS n FROM bank.topic")
        ingest.ingest_topics(self.conn, path, limit=50)
        after = self.count("SELECT count(*) AS n FROM bank.topic")
        self.assertEqual(mid, after, "同一批数据导两次，行数变了")
        self.assertGreaterEqual(mid, before)

    def test_subject_survives_rerun(self):
        """绕了一圈才发现：upsert 里不写 subject，重跑会把语文改成数学。"""
        from pathlib import Path

        from siyue import ingest

        path = ingest.DIAG_ROOT / "data/topics.json"
        if not path.exists():
            self.skipTest("本机没有 topics.json")
        ingest.ingest_topics(self.conn, path, limit=50)
        with self.conn.cursor() as cur:
            cur.execute("SELECT key, subject FROM bank.topic WHERE key LIKE 'cnc%%' LIMIT 5")
            rows = cur.fetchall()
        if not rows:
            self.skipTest("这批样本里没有语文知识点")
        for row in rows:
            self.assertEqual(row["subject"], "chinese", f"{row['key']} 的学科被改坏了")

    def test_question_kind_counts_stable(self):
        before = self.count("SELECT count(*) AS n FROM bank.question WHERE kind = 'competition'")
        from pathlib import Path

        from siyue import ingest

        folder = ingest.EDU_ROOT / "js"
        if not folder.exists():
            self.skipTest("本机没有教研题库分片")
        ingest.ingest_realbank(self.conn, folder, limit=100)
        after = self.count("SELECT count(*) AS n FROM bank.question WHERE kind = 'competition'")
        self.assertEqual(before, after, "竞赛题重导后条数变了（说明键不稳定）")

    def test_prereq_no_self_loop(self):
        n = self.count("SELECT count(*) AS n FROM bank.topic_prereq WHERE topic_key = prereq_key")
        self.assertEqual(n, 0)

    def test_prereq_endpoints_exist(self):
        """外键保证不会悬空，但如果有人先删了 topic，这里能第一时间发现。"""
        n = self.count("""SELECT count(*) AS n FROM bank.topic_prereq p
                          LEFT JOIN bank.topic t ON t.key = p.prereq_key WHERE t.key IS NULL""")
        self.assertEqual(n, 0)


if __name__ == "__main__":
    unittest.main()
