"""把三套系统的存量数据灌进统一库。

原则：
- **只读源文件**。原仓库一个字节都不改，导错了重跑即可。
- **幂等**。全部 ON CONFLICT DO UPDATE，重复执行不会翻倍。
- **不猜关联**。教研竞赛题的知识点是中文名，没有 ID；名字唯一才建链，否则只留 meta。
  猜错的代价是诊断时给学生指错知识点，比不关联更坏。
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from pathlib import Path

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

BATCH = 500

# 原始数据的位置：默认指向本机现有仓库，可用 --from 覆盖
DIAG_ROOT = Path("/Users/a1/Desktop/项目/中小学数学知识图谱诊断项目")
EDU_ROOT = Path("/Users/a1/WorkBuddy/2026-12-02-18-16-52/教研系统原型")

SOURCES = [
    ("cnm-graph", "思跃知识图谱", "graph", "CC BY-NC 4.0", "https://www.siyuejn.com/diagnostics/",
     "4000+ 知识点与 6400+ 先修边，对齐国家课标与人教版/统编版教材"),
    ("cnm-diag", "诊断题库", "bank", "CC BY-NC 4.0", "", "按知识点组织的诊断题，含答案与解析"),
    ("tal-scq5k", "TAL-SCQ5K", "bank", "MIT", "https://github.com/math-aether/TAL-SCQ5K",
     "好未来数学竞赛题集，已按题干归一化去重"),
    ("cmath", "CMATH", "bank", "CC BY-NC 4.0", "", "小学应用题中文题"),
    ("manual", "人工录入", "manual", "", "", "运营与教师手工录入"),
]


# 知识点 ID 的前缀就是学科：cnm 数学 / cnc 语文 / cne 英语 / cnp 物理 / cnk 化学 /
# cnb 生物 / cnh 历史 / cng 地理 / cns 科学 / cnd 道德与法治。
# 不按前缀分学科的话，语文和英语的题会全被标成数学，按学科统计直接错。
SUBJECT_BY_PREFIX = {"cnm": "math", "cnc": "chinese", "cne": "english", "cnp": "physics",
                     "cnk": "chemistry", "cnb": "biology", "cnh": "history",
                     "cng": "geography", "cns": "science", "cnd": "morality"}


def subject_of(topic_key: str) -> str:
    return SUBJECT_BY_PREFIX.get(str(topic_key or "").split("_")[0], "math")


def stage_of(grade) -> str:
    if isinstance(grade, int):
        return "小学" if grade <= 6 else "初中" if grade <= 9 else "高中" if grade <= 12 else ""
    text = str(grade or "").strip()
    if text in ("小学", "初中", "高中"):
        return text
    for stage, prefix in (("高中", "高"), ("初中", "初")):
        if text.startswith(prefix):
            return stage
    for stage, names in (("小学", "一二三四五六"), ("初中", "七八九")):
        if any(text.startswith(n + "年级") for n in names) or any(text.startswith(n) for n in names):
            return stage
    return ""


def jsonb(value):
    return Jsonb(value, dumps=lambda v: json.dumps(v, ensure_ascii=False))


def connect(dsn: str):
    return psycopg.connect(dsn, autocommit=False, connect_timeout=10)


# ================================================================ 来源
def seed_sources(conn) -> None:
    with conn.cursor() as cur:
        cur.executemany(
            """INSERT INTO bank.source(key, name, kind, license, url, note)
               VALUES (%s,%s,%s,%s,%s,%s)
               ON CONFLICT (key) DO UPDATE SET name = EXCLUDED.name, license = EXCLUDED.license,
                   url = EXCLUDED.url, note = EXCLUDED.note""", SOURCES)
    conn.commit()
    print(f"来源 {len(SOURCES)} 条")


# ================================================================ 知识点
def ingest_topics(conn, path: Path, limit: int = 0) -> int:
    data = json.loads(path.read_text(encoding="utf-8"))
    if limit:
        data = data[:limit]
    params = []
    for row in data:
        grade = row.get("grade")
        params.append((
            row["id"], row.get("name") or "", subject_of(row["id"]), stage_of(grade),
            grade if isinstance(grade, int) and 1 <= grade <= 12 else None,
            row.get("semester") or "", row.get("chapter") or "", row.get("domain") or "",
            row.get("type") or "", row.get("description") or "", row.get("root_reason") or "",
            jsonb(row.get("mastery_criteria") or []),
            jsonb(row["diagnostic_question"]) if row.get("diagnostic_question") else None,
            jsonb(row.get("standards") or []),
            bool(row.get("external")), "cnm-graph"))
    with conn.cursor() as cur:
        cur.executemany(
            """INSERT INTO bank.topic(key, name, subject, stage, grade, semester, chapter, domain,
                                     kind, description, root_reason, mastery_criteria, diagnostic,
                                     standards, external, source_key)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
               ON CONFLICT (key) DO UPDATE SET
                   name = EXCLUDED.name, subject = EXCLUDED.subject,
                   stage = EXCLUDED.stage, grade = EXCLUDED.grade,
                   semester = EXCLUDED.semester, chapter = EXCLUDED.chapter,
                   domain = EXCLUDED.domain, kind = EXCLUDED.kind,
                   description = EXCLUDED.description, root_reason = EXCLUDED.root_reason,
                   mastery_criteria = EXCLUDED.mastery_criteria, diagnostic = EXCLUDED.diagnostic,
                   standards = EXCLUDED.standards, external = EXCLUDED.external,
                   source_key = EXCLUDED.source_key, updated_at = now()""", params)
    conn.commit()
    print(f"知识点 {len(params)} 条")
    return len(params)


# ================================================================ 先修
def ingest_prereqs(conn, path: Path) -> int:
    data = json.loads(path.read_text(encoding="utf-8"))
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT key FROM bank.topic")
        known = {r["key"] for r in cur.fetchall()}
    rows, dropped, seen = [], 0, set()
    for row in data:
        a, b = row.get("topicId"), row.get("prerequisiteId")
        if not a or not b or a == b or a not in known or b not in known or (a, b) in seen:
            dropped += 1
            continue
        seen.add((a, b))
        rows.append((a, b, "soft" if row.get("strength") == "soft" else "hard",
                     (row.get("reason") or "")[:500]))
    with conn.cursor() as cur:
        cur.executemany(
            """INSERT INTO bank.topic_prereq(topic_key, prereq_key, strength, reason)
               VALUES (%s,%s,%s,%s)
               ON CONFLICT (topic_key, prereq_key) DO UPDATE
                  SET strength = EXCLUDED.strength, reason = EXCLUDED.reason""", rows)
    conn.commit()
    print(f"先修 {len(rows)} 条" + (f"（跳过 {dropped} 条：端点不存在或重复）" if dropped else ""))
    return len(rows)


# ================================================================ 诊断题库
def ingest_questions(conn, path: Path, limit: int = 0) -> int:
    data = json.loads(path.read_text(encoding="utf-8"))
    if limit:
        data = data[:limit]
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT key, stage, grade, subject FROM bank.topic")
        topics = {r["key"]: (r["stage"], r["grade"], r["subject"]) for r in cur.fetchall()}
    rows = []
    for q in data:
        topic = q.get("topicId")
        stage, grade, subject = topics.get(topic, ("", None, subject_of(topic)))
        rows.append((
            q["id"], "cnm-diag", "knowledge", subject, stage,
            str(grade or ""), "", "", "", "zh",
            q.get("difficulty") or "", q.get("type") or "",
            (q.get("prompt") or "").strip(), jsonb([]),
            str(q.get("answer") or ""), str(q.get("explanation") or ""),
            str(q.get("verify") or ""), topic if topic in topics else None,
            jsonb({"topicId": topic} if topic else {})))
    with conn.cursor() as cur:
        cur.executemany(
            """INSERT INTO bank.question(key, source_key, kind, subject, stage, grade, year, contest,
                                         domain, lang, difficulty, qtype, stem, options, answer,
                                         solution, verify, topic_key, meta)
               VALUES (%s,%s,%s,%s,%s,%s,NULLIF(%s,'')::smallint,%s,%s,%s,%s,%s,%s,%s,%s,%s,
                       %s,%s,%s)
               ON CONFLICT (key) DO UPDATE SET
                   subject = EXCLUDED.subject,
                   stage = EXCLUDED.stage, grade = EXCLUDED.grade, difficulty = EXCLUDED.difficulty,
                   qtype = EXCLUDED.qtype, stem = EXCLUDED.stem, answer = EXCLUDED.answer,
                   solution = EXCLUDED.solution, verify = EXCLUDED.verify,
                   topic_key = EXCLUDED.topic_key, meta = EXCLUDED.meta""", rows)
    conn.commit()
    print(f"诊断题库 {len(rows)} 条")
    return len(rows)


# ================================================================ 教研竞赛题库
CHUNK = re.compile(r"window\.REAL_CHUNKS\[\"(\w+)\"\]\s*=\s*(\[.*\])\s*;?\s*$", re.S)


def _parse_chunks(folder: Path) -> list[list]:
    out = []
    for path in sorted(folder.glob("realbank.p*.js")):
        text = path.read_text(encoding="utf-8")
        start = text.index("=[") + 1
        end = text.rindex("];") + 1
        payload = json.loads(text[start:end])
        if not isinstance(payload, list):
            raise ValueError(f"{path.name} 结构不对")
        out.extend(payload)
    return out


def ingest_realbank(conn, folder: Path, limit: int = 0) -> int:
    chunks = _parse_chunks(folder)
    if limit:
        chunks = chunks[:limit]
    # 知识点按中文名匹配：只认唯一的
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute("""SELECT name, min(key) AS key FROM bank.topic
                       GROUP BY name HAVING count(*) = 1""")
        by_name = {r["name"]: r["key"] for r in cur.fetchall()}

    rows, links, linked = [], [], 0
    for row in chunks:
        if not (isinstance(row, list) and len(row) >= 13):
            continue
        key, lang, grade, year, contest, domain, difficulty, stem, options, answer, chain, solution, stage = row[:13]
        if not isinstance(stem, str) or not stem.strip():
            continue
        chain = [c for c in (chain or []) if isinstance(c, str) and c.strip()]
        topic_key = by_name.get(chain[-1]) if chain else None
        if topic_key:
            linked += 1
            for pos, name in enumerate(chain):
                tk = by_name.get(name)
                if tk:
                    links.append((key, tk, "primary" if name == chain[-1] else "chain", pos))
        rows.append((
            key, "tal-scq5k", "competition", "math",
            stage if stage in ("小学", "初中", "高中") else stage_of(grade),
            str(grade or ""), int(year) if str(year).isdigit() and int(year) > 0 else None,
            contest or "", domain or "", lang or "zh", str(difficulty or ""), "choice",
            stem.strip(), jsonb(options or []), str(answer or ""),
            (solution or ""), "", topic_key,
            jsonb({"chain_names": chain, "linked": bool(topic_key)})))

    # 去重：同一题号可能跨分片重复
    uniq = {}
    for r in rows:
        uniq[r[0]] = r
    rows = list(uniq.values())
    with conn.cursor() as cur:
        cur.executemany(
            """INSERT INTO bank.question(key, source_key, kind, subject, stage, grade, year, contest,
                                         domain, lang, difficulty, qtype, stem, options, answer,
                                         solution, verify, topic_key, meta)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
               ON CONFLICT (key) DO UPDATE SET
                   stage = EXCLUDED.stage, grade = EXCLUDED.grade, year = EXCLUDED.year,
                   contest = EXCLUDED.contest, domain = EXCLUDED.domain,
                   difficulty = EXCLUDED.difficulty, stem = EXCLUDED.stem,
                   options = EXCLUDED.options, answer = EXCLUDED.answer,
                   solution = EXCLUDED.solution, topic_key = EXCLUDED.topic_key,
                   meta = EXCLUDED.meta""", rows)
        cur.executemany(
            """INSERT INTO bank.question_topic(question_key, topic_key, role, position)
               VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING""", links)
    conn.commit()
    print(f"竞赛题库 {len(rows)} 条，其中 {linked} 条按唯一名称挂上知识点（链 {len(links)} 条）")
    return len(rows)


# ================================================================ 诊断站旧库
def ingest_roster(conn) -> int:
    """打印站花名册（public.student）→ 诊断档案（diag.profile）。

    为什么要有这一步：打印站按班级管学生，诊断要按人建档。两边各存一份，同一个孩子
    就会变成两条记录，错题和报告对不上。这里按「老师 + 姓名」对齐（和前端原来的去重
    语义一致），把 student_id 挂上去；老师手工建过的档案只补 id 与年级，不覆盖姓名。

    幂等：可反复跑。已经绑过某个学生的档案不会再被第二任老师重复建——
    孩子换班时保留原来那份，历史错题跟着走。
    """
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute("""
            INSERT INTO diag.profile(teacher_id, student_id, name, grade)
            SELECT tid, student_id, name, grade FROM (
                /* 同一老师名下有同名孩子（亲兄弟、同名同姓）时，一条语句只能落一行：
                   先按 (老师, 姓名) 去重，留 student_id 最小的那个，另一份不硬塞 */
                SELECT DISTINCT ON (tid, name)
                       coalesce(k.teacher_id, k.owner_teacher_id) AS tid,
                       s.id AS student_id,
                       btrim(s.name) AS name,
                       coalesce(nullif(c.grade, 'Synthetic'), '') AS grade
                  FROM public.student s
                  JOIN public.klass k ON k.id = s.klass_id
                  LEFT JOIN public.course c ON c.id = k.course_id
                 WHERE s.active
                   AND coalesce(k.teacher_id, k.owner_teacher_id) IS NOT NULL
                   AND btrim(s.name) <> ''
                   AND NOT EXISTS (SELECT 1 FROM diag.profile p
                                    WHERE p.student_id = s.id AND NOT p.archived)
                 ORDER BY tid, btrim(s.name), s.id
            ) t
            ON CONFLICT (teacher_id, name) WHERE NOT archived
            DO UPDATE SET student_id = coalesce(diag.profile.student_id, EXCLUDED.student_id),
                          grade = CASE WHEN diag.profile.grade = '' THEN EXCLUDED.grade
                                       ELSE diag.profile.grade END,
                          updated_at = now()
            RETURNING (xmax = 0) AS inserted
        """)
        rows = cur.fetchall()
    conn.commit()
    added = sum(1 for r in rows if r["inserted"])
    print(f"花名册：新建档案 {added} 条，对齐已有档案 {len(rows) - added} 条")
    return len(rows)


def ingest_sqlite(conn, path: Path) -> int:
    if not path.exists():
        print(f"跳过：{path} 不存在")
        return 0
    src = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    src.row_factory = sqlite3.Row
    events, papers = [], 0

    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT staff_id, teacher_id FROM core.identity")
        staff_map = {r["staff_id"]: r["teacher_id"] for r in cur.fetchall()}

    for row in src.execute("SELECT * FROM activity"):
        events.append((
            "diag", staff_map.get(row["staff"]), row["actor"] or "", row["event_id"],
            row["action"], row["subject"] or "", row["quantity"], row["at"],
            jsonb({"legacy_staff": row["staff"]})))
    if events:
        with conn.cursor() as cur:
            cur.executemany(
                """INSERT INTO core.event(system, teacher_id, actor_name, event_key, action,
                                          subject, quantity, at, meta)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s::timestamptz,%s)
                   ON CONFLICT (system, event_key) DO NOTHING""", events)
        conn.commit()

    for row in src.execute("SELECT * FROM paper"):
        with conn.cursor() as cur:
            cur.execute(
                """INSERT INTO diag.paper(id, teacher_id, student_name, title, subject, grade,
                                          status, score, total, note, report, share_token)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (id) DO NOTHING""",
                (row["id"], staff_map.get(row["staff"]) or 1, row["student_name"] or "",
                 row["title"] or "", row["subject"] or "math", row["grade"] or "",
                 row["status"] if row["status"] in ("draft", "done", "archived") else "draft",
                 row["score"], row["total"], row["note"] or "",
                 jsonb(json.loads(row["report"])) if row["report"] else None,
                 row["share_token"]))
        papers += 1
    conn.commit()
    src.close()
    print(f"旧库：事件 {len(events)} 条，试卷 {papers} 份"
          f"（未匹配到 staff 的历史事件 teacher_id 置空，仍保留原始 staff）")
    return len(events) + papers


# ================================================================ 入口
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="把存量数据导入统一库")
    ap.add_argument("what", choices=["sources", "topics", "prereqs", "questions", "realbank",
                                     "sqlite", "roster", "all"])
    ap.add_argument("--dsn", default="")
    ap.add_argument("--from", dest="src", default="", help="源文件或目录")
    ap.add_argument("--limit", type=int, default=0, help="只导前 N 条，调试用")
    args = ap.parse_args(argv)

    import os

    dsn = args.dsn or os.environ.get("SIYUE_DSN", "")
    if not dsn:
        print("缺少 DSN：--dsn 或 SIYUE_DSN")
        return 2
    conn = connect(dsn)
    try:
        if args.what in ("sources", "all"):
            seed_sources(conn)
        if args.what in ("topics", "all"):
            ingest_topics(conn, Path(args.src or DIAG_ROOT / "data/topics.json"), args.limit)
        if args.what in ("prereqs", "all"):
            ingest_prereqs(conn, Path(args.src or DIAG_ROOT / "data/dependencies.json"))
        if args.what in ("questions", "all"):
            ingest_questions(conn, Path(args.src or DIAG_ROOT / "data/questions.json"), args.limit)
        if args.what in ("realbank", "all"):
            ingest_realbank(conn, Path(args.src or EDU_ROOT / "js"), args.limit)
        if args.what in ("sqlite", "all"):
            ingest_sqlite(conn, Path(args.src or DIAG_ROOT / "deploy/local/activity.sqlite3"))
        if args.what in ("roster", "all"):
            ingest_roster(conn)
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
