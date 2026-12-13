"""花名册 → 诊断档案的映射规则。

打印站按班级管人，诊断按人建档；两边都存就会同一个孩子两条记录。
这里锁住三条：同一人只建一份、重复跑不涨数、老师手工建过的档案不被改名。
"""
from __future__ import annotations

import unittest

from psycopg.rows import dict_row

from helper import DSN, db_available

from siyue.ingest import connect, ingest_roster

COURSE_ID = 999001


@unittest.skipUnless(db_available(), "需要开发库 SIYUE_DSN")
class TestRoster(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.conn = connect(DSN)
        with cls.conn.cursor(row_factory=dict_row) as cur:
            cur.execute("SELECT id FROM public.teacher WHERE active ORDER BY id LIMIT 1")
            row = cur.fetchone()
            if not row:
                raise unittest.SkipTest("开发库没有 public.teacher")
            cls.teacher = row["id"]
            cur.execute("""INSERT INTO public.course(id, code, grade, term, track)
                           VALUES (%s, 't-roster', '七年级', '单测学期', '单测')
                           ON CONFLICT (id) DO NOTHING""", (COURSE_ID,))
            cur.execute("""INSERT INTO public.klass(course_id, teacher_id, name)
                           VALUES (%s, %s, '单测班') RETURNING id""", (COURSE_ID, cls.teacher))
            cls.klass = cur.fetchone()["id"]
            cur.execute("""INSERT INTO public.student(klass_id, name, active)
                           VALUES (%s, '单测学生甲', true), (%s, '单测学生乙', true),
                                  (%s, '单测学生甲', true)
                           RETURNING id""", (cls.klass, cls.klass, cls.klass))
            cls.students = [r["id"] for r in cur.fetchall()]
            cur.execute("DELETE FROM diag.profile WHERE name LIKE '单测学生%'")
        cls.conn.commit()

    @classmethod
    def tearDownClass(cls):
        with cls.conn.cursor(row_factory=dict_row) as cur:
            cur.execute("DELETE FROM diag.profile WHERE name LIKE '单测学生%'")
            cur.execute("DELETE FROM public.student WHERE id = ANY(%s)", (cls.students,))
            cur.execute("DELETE FROM public.klass WHERE id = %s", (cls.klass,))
            cur.execute("DELETE FROM public.course WHERE id = %s", (COURSE_ID,))
        cls.conn.commit()
        cls.conn.close()

    def setUp(self):
        with self.conn.cursor(row_factory=dict_row) as cur:
            cur.execute("DELETE FROM diag.profile WHERE name LIKE '单测学生%'")
        self.conn.commit()

    def test_maps_roster_to_profile(self):
        ingest_roster(self.conn)
        with self.conn.cursor(row_factory=dict_row) as cur:
            cur.execute("""SELECT name, student_id, teacher_id FROM diag.profile
                            WHERE name LIKE '单测学生%' ORDER BY name""")
            rows = cur.fetchall()
        self.assertEqual(len(rows), 2, "两个学生各一份；同名的那位不再建第二条")
        # 三个花名册学生里两个同名：只留 id 较小的甲 + 乙，第二份甲不硬塞
        self.assertEqual({r["student_id"] for r in rows},
                         {self.students[0], self.students[1]})
        self.assertTrue(all(r["teacher_id"] == self.teacher for r in rows))

    def test_same_name_same_teacher(self):
        """同一位老师名下有同名孩子：只能落一份，且不报错（生产上真撞过）。"""
        ingest_roster(self.conn)
        with self.conn.cursor(row_factory=dict_row) as cur:
            cur.execute("""SELECT count(*) AS n FROM diag.profile
                            WHERE name = '单测学生甲' AND teacher_id = %s""", (self.teacher,))
            self.assertEqual(cur.fetchone()["n"], 1)

    def test_idempotent(self):
        ingest_roster(self.conn)
        ingest_roster(self.conn)
        with self.conn.cursor(row_factory=dict_row) as cur:
            cur.execute("SELECT count(*) AS n FROM diag.profile WHERE name LIKE '单测学生%'")
            self.assertEqual(cur.fetchone()["n"], 2, "重复跑不该涨数")

    def test_keeps_manual_profile(self):
        with self.conn.cursor(row_factory=dict_row) as cur:
            # 老师手工建过同名档案，还没挂 student_id
            cur.execute("""INSERT INTO diag.profile(teacher_id, name, grade)
                           VALUES (%s, '单测学生甲', '')""", (self.teacher,))
        self.conn.commit()

        ingest_roster(self.conn)
        with self.conn.cursor(row_factory=dict_row) as cur:
            cur.execute("""SELECT count(*) AS n, max(student_id) AS sid FROM diag.profile
                            WHERE teacher_id = %s AND name = '单测学生甲'""", (self.teacher,))
            row = cur.fetchone()
        self.assertEqual(row["n"], 1, "不该为同一个人再建第二条")
        self.assertEqual(row["sid"], self.students[0], "应该把 student_id 补到已有档案上")


if __name__ == "__main__":
    unittest.main()
