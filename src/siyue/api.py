"""统一数据接口。

约定（对调用方）：文档见 docs/API.md，机器可读见 GET /openapi.json
- 成功：{"data": ..., "meta": {...}, "request_id": "..."}
- 失败：{"error": {"code","message","details"}, "request_id": "..."}
- 分页：?limit=&cursor=，游标是不透明串，只能原样回传
- 写操作：带 Idempotency-Key 可安全重试；重复提交返回首次结果
"""
from __future__ import annotations

import json
import secrets
from typing import Any

from . import auth
from .db import jsonb, one, rows
from .errors import (BadRequest, Conflict, Forbidden, NotFound, Unprocessable,
                     field)
from .wsgi import Reply, Router, paginate

router = Router()


# ================================================================ 小工具
def _like(term: str) -> str:
    """ILIKE 模式：把用户输入里的通配符转义掉，否则搜 "_" 会匹配任意单字。"""
    safe = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{safe}%"


def _opt(ctx, payload: dict, name: str, *, kind=str, limit=0, choices=None):
    return field(payload, name, kind=kind, required=False, limit=limit, choices=choices)


def _update(ctx, table: str, key_col: str, key_val: Any, payload: dict, allowed: dict[str, callable]):
    """按提供的字段拼 UPDATE。allowed 里的 callable 负责取值与校验。"""
    sets, params = [], []
    for name, getter in allowed.items():
        if name not in payload:
            continue
        sets.append(f"{name} = %s")
        params.append(getter(payload))
    if not sets:
        raise BadRequest("没有可更新的字段")
    sets.append("updated_at = now()")
    params.append(key_val)
    with ctx.conn.cursor() as cur:
        cur.execute(f"UPDATE {table} SET {', '.join(sets)} WHERE {key_col} = %s RETURNING *",
                    params)
        row = one(cur)
    if not row:
        raise NotFound("对象不存在")
    return row


def _owned(ctx, table: str, key_col: str, key_val: Any, teacher_id: int, *, soft: bool = False):
    with ctx.conn.cursor() as cur:
        cur.execute(f"SELECT * FROM {table} WHERE {key_col} = %s", (key_val,))
        row = one(cur)
    if not row:
        raise NotFound("对象不存在")
    owner = row.get("teacher_id")
    if owner is not None and owner != teacher_id:
        raise Forbidden("这个对象不属于当前老师")
    return row


# ================================================================ 元信息
@router.get("/meta")
def meta(ctx):
    with ctx.conn.cursor() as cur:
        cur.execute("""SELECT (SELECT count(*) FROM bank.topic) AS topics,
                              (SELECT count(*) FROM bank.topic_prereq) AS prereqs,
                              (SELECT count(*) FROM bank.question) AS questions,
                              (SELECT count(*) FROM diag.paper) AS papers,
                              (SELECT count(*) FROM diag.profile) AS profiles,
                              (SELECT count(*) FROM edu.lecture) AS lectures,
                              (SELECT count(*) FROM edu.job) AS jobs,
                              (SELECT count(*) FROM core.event) AS events""")
        counts = one(cur)
        cur.execute("SELECT version, applied_at FROM core.schema_migration ORDER BY version")
        migrations = rows(cur)
    return {"counts": counts, "migrations": migrations,
            "principal": {"kind": ctx.principal.kind, "teacher_id": ctx.principal.teacher_id,
                          "name": ctx.principal.name, "scopes": list(ctx.principal.scopes)}}


@router.get("/openapi.json")
def openapi(ctx):
    global _DOC
    if _DOC is None:
        from . import openapi as spec

        _DOC = spec.build(router)
    return _DOC


_DOC: dict | None = None


# ================================================================ 知识点
@router.get("/topics")
def topics_list(ctx):
    limit, cursor = ctx.page()
    where, params = ["TRUE"], []
    if ctx.q("subject"):
        where.append("subject = %s")
        params.append(ctx.q("subject"))
    if ctx.q("stage"):
        where.append("stage = %s")
        params.append(ctx.q("stage"))
    grade = ctx.q_int("grade", 0, lo=0, hi=12)
    if grade:
        where.append("grade = %s")
        params.append(grade)
    if ctx.q("domain"):
        where.append("domain = %s")
        params.append(ctx.q("domain"))
    if ctx.q("q"):
        where.append("(name ILIKE %s OR description ILIKE %s OR key ILIKE %s)")
        params += [_like(ctx.q("q"))] * 3
    if cursor:
        where.append("key > %s")
        params.append(str(cursor))
    with ctx.conn.cursor() as cur:
        cur.execute(f"""SELECT key, name, subject, stage, grade, semester, chapter, domain,
                               kind, external
                        FROM bank.topic WHERE {' AND '.join(where)}
                        ORDER BY key LIMIT %s""", params + [limit + 1])
        items = rows(cur)
    items, meta_ = paginate(items, limit, "key")
    return Reply(data=items, meta=meta_)


@router.get("/topics/{key}")
def topics_show(ctx):
    with ctx.conn.cursor() as cur:
        cur.execute("SELECT * FROM bank.topic WHERE key = %s", (ctx.params["key"],))
        row = one(cur)
        if not row:
            raise NotFound("知识点不存在")
        cur.execute("""SELECT p.prereq_key AS key, t.name, p.strength, p.reason
                       FROM bank.topic_prereq p JOIN bank.topic t ON t.key = p.prereq_key
                       WHERE p.topic_key = %s ORDER BY p.strength, p.prereq_key""",
                    (ctx.params["key"],))
        row["prereqs"] = rows(cur)
        cur.execute("""SELECT key, stem, difficulty, qtype FROM bank.question
                       WHERE topic_key = %s ORDER BY key LIMIT 20""", (ctx.params["key"],))
        row["sample_questions"] = rows(cur)
    return row


@router.get("/topics/{key}/prereqs")
def topics_prereqs(ctx):
    depth = ctx.q_int("depth", 3, lo=1, hi=6)
    hard_only = ctx.q_flag("hard_only") is not False
    with ctx.conn.cursor() as cur:
        cur.execute("""
            WITH RECURSIVE walk(key, depth, path, strength) AS (
                SELECT p.prereq_key, 1, ARRAY[t.key, p.prereq_key], p.strength
                  FROM bank.topic t
                  JOIN bank.topic_prereq p ON p.topic_key = t.key
                 WHERE t.key = %s AND (NOT %s OR p.strength = 'hard')
                UNION ALL
                SELECT p.prereq_key, w.depth + 1, w.path || p.prereq_key, p.strength
                  FROM walk w
                  JOIN bank.topic_prereq p ON p.topic_key = w.key
                 WHERE w.depth < %s AND (NOT %s OR p.strength = 'hard')
                   AND NOT p.prereq_key = ANY(w.path)
            )
            SELECT w.key, min(w.depth) AS depth, t.name, t.grade, t.stage, min(w.strength) AS strength
              FROM walk w JOIN bank.topic t ON t.key = w.key
             GROUP BY w.key, t.name, t.grade, t.stage
             ORDER BY depth, w.key""",
            (ctx.params["key"], hard_only, depth, hard_only))
        items = rows(cur)
    return {"root": ctx.params["key"], "depth": depth, "hard_only": hard_only, "items": items}


# ================================================================ 题目
@router.get("/questions")
def questions_list(ctx):
    limit, cursor = ctx.page()
    where, params = ["TRUE"], []
    for col, name in (("topic_key", "topic"), ("stage", "stage"), ("difficulty", "difficulty"),
                      ("kind", "kind"), ("qtype", "type"), ("source_key", "source"),
                      ("subject", "subject")):
        if ctx.q(name):
            where.append(f"{col} = %s")
            params.append(ctx.q(name))
    if ctx.q("q"):
        where.append("(stem ILIKE %s OR answer ILIKE %s)")
        params += [_like(ctx.q("q"))] * 2
    if cursor:
        where.append("key > %s")
        params.append(str(cursor))
    with ctx.conn.cursor() as cur:
        cur.execute(f"""SELECT key, kind, subject, stage, grade, difficulty, qtype, stem,
                               topic_key, source_key
                        FROM bank.question WHERE {' AND '.join(where)}
                        ORDER BY key LIMIT %s""", params + [limit + 1])
        items = rows(cur)
    items, meta_ = paginate(items, limit, "key")
    return Reply(data=items, meta=meta_)


@router.post("/questions/search")
def questions_search(ctx):
    """结构化检索：条件写在 body 里，避免 URL 长度和编码问题。

    分页仍走 query（limit/cursor），和其它接口保持一致——调用方不用记两套规则。
    """
    limit, cursor = ctx.page()
    payload = ctx.body
    where, params = ["TRUE"], []
    for col, name in (("topic_key", "topic"), ("stage", "stage"), ("difficulty", "difficulty"),
                      ("kind", "kind"), ("qtype", "type")):
        value = _opt(ctx, payload, name, limit=64)
        if value:
            where.append(f"{col} = %s")
            params.append(value)
    stem = _opt(ctx, payload, "q", limit=120)
    if stem:
        where.append("(stem ILIKE %s OR solution ILIKE %s)")
        params += [_like(stem)] * 2
    grades = payload.get("grades")
    if isinstance(grades, list) and grades:
        where.append("grade = ANY(%s)")
        params.append([str(g)[:16] for g in grades[:12]])
    if cursor:
        where.append("key > %s")
        params.append(str(cursor))
    with ctx.conn.cursor() as cur:
        cur.execute(f"""SELECT key, kind, stage, grade, difficulty, qtype, stem, topic_key
                        FROM bank.question WHERE {' AND '.join(where)}
                        ORDER BY key LIMIT %s""", params + [limit + 1])
        items = rows(cur)
    items, meta_ = paginate(items, limit, "key")
    return Reply(data=items, meta=meta_)


@router.get("/questions/{key}")
def questions_show(ctx):
    with ctx.conn.cursor() as cur:
        cur.execute("SELECT * FROM bank.question WHERE key = %s", (ctx.params["key"],))
        row = one(cur)
        if not row:
            raise NotFound("题目不存在")
        cur.execute("""SELECT qt.topic_key AS key, qt.role, t.name
                       FROM bank.question_topic qt JOIN bank.topic t ON t.key = qt.topic_key
                       WHERE qt.question_key = %s ORDER BY qt.role, qt.position""", (ctx.params["key"],))
        row["topics"] = rows(cur)
    return row


# ================================================================ 学生档案（诊断站）
@router.get("/profiles")
def profiles_list(ctx):
    limit, cursor = ctx.page()
    tid = auth.require_teacher(ctx.principal)
    where, params = ["teacher_id = %s"], [tid]
    if ctx.q("q"):
        where.append("name ILIKE %s")
        params.append(_like(ctx.q("q")))
    if ctx.q_flag("archived") is False:
        where.append("archived = false")
    with ctx.conn.cursor() as cur:
        cur.execute(f"""SELECT id, name, grade, subject, note, student_id, archived,
                               created_at, updated_at
                        FROM diag.profile WHERE {' AND '.join(where)}
                          AND (%s::timestamptz IS NULL OR created_at < %s::timestamptz)
                        ORDER BY created_at DESC, id LIMIT %s""",
                    params + [cursor, cursor, limit + 1])
        items = rows(cur)
    has_more = len(items) > limit
    items = items[:limit]
    meta_ = {"limit": limit, "has_more": has_more,
             "next_cursor": items[-1]["created_at"] if items and has_more else None}
    return Reply(data=items, meta=meta_)


@router.post("/profiles")
def profiles_create(ctx):
    auth.require_write(ctx.principal)
    tid = auth.require_teacher(ctx.principal)
    name = field(ctx.body, "name", limit=80)
    with ctx.conn.cursor() as cur:
        try:
            cur.execute("""INSERT INTO diag.profile(teacher_id, student_id, name, grade, subject, note)
                           VALUES (%s,%s,%s,%s,%s,%s) RETURNING *""",
                        (tid, _opt(ctx, ctx.body, "student_id", kind=int), name,
                         _opt(ctx, ctx.body, "grade", limit=16) or "",
                         _opt(ctx, ctx.body, "subject", limit=16) or "math",
                         _opt(ctx, ctx.body, "note", limit=2000) or ""))
        except Exception as exc:
            raise Conflict("同名学生已存在" if "uniq_profile_name" in str(exc) else str(exc)[:200])
        row = one(cur)
    return Reply(data=row, status=201)


@router.get("/profiles/{pid}")
def profiles_show(ctx):
    tid = auth.require_teacher(ctx.principal)
    row = _owned(ctx, "diag.profile", "id", ctx.params["pid"], tid)
    with ctx.conn.cursor() as cur:
        cur.execute("""SELECT id, title, subject, grade, status, score, total, created_at
                       FROM diag.paper WHERE profile_id = %s ORDER BY created_at DESC LIMIT 20""",
                    (ctx.params["pid"],))
        row["papers"] = rows(cur)
        cur.execute("""SELECT count(*) AS total,
                              count(*) FILTER (WHERE state = 'new') AS new
                       FROM diag.wrong_item WHERE profile_id = %s""", (ctx.params["pid"],))
        row["wrongs"] = one(cur)
    return row


@router.patch("/profiles/{pid}")
def profiles_patch(ctx):
    auth.require_write(ctx.principal)
    tid = auth.require_teacher(ctx.principal)
    _owned(ctx, "diag.profile", "id", ctx.params["pid"], tid)
    allowed = {
        "name": lambda p: field(p, "name", limit=80),
        "grade": lambda p: _opt(ctx, p, "grade", limit=16) or "",
        "subject": lambda p: _opt(ctx, p, "subject", limit=16) or "math",
        "note": lambda p: _opt(ctx, p, "note", limit=2000) or "",
        "archived": lambda p: bool(_opt(ctx, p, "archived", kind=bool)),
    }
    return _update(ctx, "diag.profile", "id", ctx.params["pid"], ctx.body, allowed)


@router.delete("/profiles/{pid}")
def profiles_delete(ctx):
    auth.require_write(ctx.principal)
    tid = auth.require_teacher(ctx.principal)
    _owned(ctx, "diag.profile", "id", ctx.params["pid"], tid)
    with ctx.conn.cursor() as cur:
        cur.execute("UPDATE diag.profile SET archived = true, updated_at = now() WHERE id = %s",
                    (ctx.params["pid"],))
    return Reply(data={"archived": ctx.params["pid"]}, status=200)


# ================================================================ 试卷诊断
@router.get("/papers")
def papers_list(ctx):
    limit, cursor = ctx.page()
    tid = auth.require_teacher(ctx.principal)
    where, params = ["teacher_id = %s"], [tid]
    if ctx.q("profile"):
        where.append("profile_id = %s")
        params.append(ctx.q("profile"))
    if ctx.q("status"):
        where.append("status = %s")
        params.append(ctx.q("status"))
    if ctx.q("q"):
        where.append("(title ILIKE %s OR student_name ILIKE %s)")
        params += [_like(ctx.q("q"))] * 2
    if cursor:
        where.append("created_at < %s::timestamptz")
        params.append(cursor)
    with ctx.conn.cursor() as cur:
        cur.execute(f"""SELECT id, profile_id, student_name, title, subject, grade, status,
                               score, total, created_at, updated_at
                        FROM diag.paper WHERE {' AND '.join(where)}
                        ORDER BY created_at DESC LIMIT %s""", params + [limit + 1])
        items = rows(cur)
    has_more = len(items) > limit
    items = items[:limit]
    return Reply(data=items, meta={"limit": limit, "has_more": has_more,
                                   "next_cursor": items[-1]["created_at"] if items and has_more else None})


@router.post("/papers")
def papers_create(ctx):
    auth.require_write(ctx.principal)
    tid = auth.require_teacher(ctx.principal)
    pid = _opt(ctx, ctx.body, "id", limit=64) or secrets.token_hex(8)
    with ctx.conn.cursor() as cur:
        cur.execute("""INSERT INTO diag.paper(id, teacher_id, profile_id, student_name, title,
                                              subject, grade, status, source)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
                    (pid, tid, _opt(ctx, ctx.body, "profile_id", limit=64),
                     _opt(ctx, ctx.body, "student_name", limit=80) or "",
                     field(ctx.body, "title", limit=200),
                     _opt(ctx, ctx.body, "subject", limit=16) or "math",
                     _opt(ctx, ctx.body, "grade", limit=16) or "",
                     _opt(ctx, ctx.body, "status", choices=("draft", "done", "archived")) or "draft",
                     _opt(ctx, ctx.body, "source", limit=32) or "upload"))
        row = one(cur)
    return Reply(data=row, status=201)


@router.get("/papers/{pid}")
def papers_show(ctx):
    tid = auth.require_teacher(ctx.principal)
    row = _owned(ctx, "diag.paper", "id", ctx.params["pid"], tid)
    with ctx.conn.cursor() as cur:
        cur.execute("""SELECT role, seq, file, mime, bytes FROM diag.paper_page
                       WHERE paper_id = %s ORDER BY role, seq""", (ctx.params["pid"],))
        row["pages"] = rows(cur)
        cur.execute("""SELECT seq, item_no, verdict, qtype, full_score, score, topic_key,
                              cause, note, ai_assisted
                       FROM diag.paper_item WHERE paper_id = %s ORDER BY seq""", (ctx.params["pid"],))
        row["items"] = rows(cur)
    return row


@router.patch("/papers/{pid}")
def papers_patch(ctx):
    auth.require_write(ctx.principal)
    tid = auth.require_teacher(ctx.principal)
    _owned(ctx, "diag.paper", "id", ctx.params["pid"], tid)
    allowed = {
        "student_name": lambda p: _opt(ctx, p, "student_name", limit=80) or "",
        "title": lambda p: field(p, "title", limit=200),
        "subject": lambda p: _opt(ctx, p, "subject", limit=16) or "math",
        "grade": lambda p: _opt(ctx, p, "grade", limit=16) or "",
        "status": lambda p: _opt(ctx, p, "status", choices=("draft", "done", "archived")) or "draft",
        "note": lambda p: _opt(ctx, p, "note", limit=4000) or "",
        "score": lambda p: _opt(ctx, p, "score", kind=int),
        "total": lambda p: _opt(ctx, p, "total", kind=int),
        "report": lambda p: jsonb(p["report"]) if isinstance(p.get("report"), (dict, list)) else None,
        "share_token": lambda p: _opt(ctx, p, "share_token", limit=64),
    }
    return _update(ctx, "diag.paper", "id", ctx.params["pid"], ctx.body, allowed)


@router.put("/papers/{pid}/items")
def papers_items_put(ctx):
    """整份覆盖逐题结果。诊断报告每次重算都会全量回写，按批替换比逐题 diff 简单可靠。"""
    auth.require_write(ctx.principal)
    tid = auth.require_teacher(ctx.principal)
    _owned(ctx, "diag.paper", "id", ctx.params["pid"], tid)
    items = ctx.body.get("items")
    if not isinstance(items, list):
        raise Unprocessable("items 必须是数组")
    if len(items) > 300:
        raise Unprocessable("单份试卷最多 300 题")
    with ctx.conn.cursor() as cur:
        cur.execute("DELETE FROM diag.paper_item WHERE paper_id = %s", (ctx.params["pid"],))
        for seq, item in enumerate(items, start=1):
            if not isinstance(item, dict):
                raise Unprocessable(f"第 {seq} 项不是对象")
            cur.execute("""INSERT INTO diag.paper_item(paper_id, seq, item_no, verdict, qtype,
                                                      full_score, score, topic_key, cause, note,
                                                      ai_assisted)
                           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                        (ctx.params["pid"], seq,
                         str(item.get("no") or "")[:32],
                         field(item, "verdict", choices=("correct", "half", "wrong", "blank")),
                         str(item.get("type") or "")[:32],
                         float(item.get("full") or 0), float(item.get("score") or 0),
                         item.get("topic") or None,
                         str(item.get("cause") or "")[:200],
                         str(item.get("note") or "")[:2000],
                         bool(item.get("ai"))))
        cur.execute("""UPDATE diag.paper SET
                         score = (SELECT coalesce(sum(score),0) FROM diag.paper_item WHERE paper_id = %s),
                         total = (SELECT coalesce(sum(full_score),0) FROM diag.paper_item WHERE paper_id = %s),
                         updated_at = now()
                       WHERE id = %s""", (ctx.params["pid"], ctx.params["pid"], ctx.params["pid"]))
        cur.execute("SELECT score, total FROM diag.paper WHERE id = %s", (ctx.params["pid"],))
        totals = one(cur)
    return {"paper": ctx.params["pid"], "items": len(items), **totals}


# ================================================================ 错题本
@router.get("/wrongs")
def wrongs_list(ctx):
    limit, cursor = ctx.page()
    tid = auth.require_teacher(ctx.principal)
    where, params = ["teacher_id = %s"], [tid]
    for col, name in (("state", "state"), ("topic_key", "topic"), ("profile_id", "profile")):
        if ctx.q(name):
            where.append(f"{col} = %s")
            params.append(ctx.q(name))
    if ctx.q("q"):
        where.append("(stem ILIKE %s OR answer ILIKE %s)")
        params += [_like(ctx.q("q"))] * 2
    if cursor:
        where.append("created_at < %s::timestamptz")
        params.append(cursor)
    with ctx.conn.cursor() as cur:
        cur.execute(f"""SELECT id, profile_id, paper_id, question_key, topic_key, stem, answer,
                               given, source, state, created_at, reviewed_at
                        FROM diag.wrong_item WHERE {' AND '.join(where)}
                        ORDER BY created_at DESC LIMIT %s""", params + [limit + 1])
        items = rows(cur)
    has_more = len(items) > limit
    items = items[:limit]
    return Reply(data=items, meta={"limit": limit, "has_more": has_more,
                                   "next_cursor": items[-1]["created_at"] if items and has_more else None})


@router.post("/wrongs")
def wrongs_create(ctx):
    auth.require_write(ctx.principal)
    tid = auth.require_teacher(ctx.principal)
    with ctx.conn.cursor() as cur:
        cur.execute("""INSERT INTO diag.wrong_item(teacher_id, profile_id, paper_id, question_key,
                                                   topic_key, stem, answer, given, source)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
                    (tid, _opt(ctx, ctx.body, "profile_id", limit=64),
                     _opt(ctx, ctx.body, "paper_id", limit=64),
                     _opt(ctx, ctx.body, "question_key", limit=64),
                     _opt(ctx, ctx.body, "topic", limit=64),
                     _opt(ctx, ctx.body, "stem", limit=4000) or "",
                     _opt(ctx, ctx.body, "answer", limit=1000) or "",
                     _opt(ctx, ctx.body, "given", limit=1000) or "",
                     _opt(ctx, ctx.body, "source", limit=64) or ""))
        row = one(cur)
    return Reply(data=row, status=201)


@router.patch("/wrongs/{wid}")
def wrongs_patch(ctx):
    auth.require_write(ctx.principal)
    tid = auth.require_teacher(ctx.principal)
    _owned(ctx, "diag.wrong_item", "id", ctx.params["wid"], tid)
    allowed = {
        "state": lambda p: field(p, "state", choices=("new", "reviewing", "mastered")),
        "given": lambda p: _opt(ctx, p, "given", limit=1000) or "",
        "note": lambda p: _opt(ctx, p, "note", limit=2000) or "",
        "topic": lambda p: _opt(ctx, p, "topic", limit=64),
    }
    row = _update(ctx, "diag.wrong_item", "id", ctx.params["wid"], ctx.body, allowed)
    if ctx.body.get("state") == "mastered":
        with ctx.conn.cursor() as cur:
            cur.execute("UPDATE diag.wrong_item SET reviewed_at = now() WHERE id = %s", (ctx.params["wid"],))
    return row


@router.delete("/wrongs/{wid}")
def wrongs_delete(ctx):
    auth.require_write(ctx.principal)
    tid = auth.require_teacher(ctx.principal)
    _owned(ctx, "diag.wrong_item", "id", ctx.params["wid"], tid)
    with ctx.conn.cursor() as cur:
        cur.execute("DELETE FROM diag.wrong_item WHERE id = %s", (ctx.params["wid"],))
    return Reply(data={"deleted": ctx.params["wid"]})


# ================================================================ 讲义（教研室）
@router.get("/lectures")
def lectures_list(ctx):
    limit, cursor = ctx.page()
    tid = auth.require_teacher(ctx.principal)
    where, params = ["teacher_id = %s"], [tid]
    if ctx.q("course"):
        where.append("course_code = %s")
        params.append(ctx.q("course"))
    if ctx.q("status"):
        where.append("status = %s")
        params.append(ctx.q("status"))
    if cursor:
        where.append("created_at < %s::timestamptz")
        params.append(cursor)
    with ctx.conn.cursor() as cur:
        cur.execute(f"""SELECT id, course_code, lesson_no, version, title, subject, stage, status,
                               created_at, updated_at
                        FROM edu.lecture WHERE {' AND '.join(where)}
                        ORDER BY created_at DESC LIMIT %s""", params + [limit + 1])
        items = rows(cur)
    has_more = len(items) > limit
    items = items[:limit]
    return Reply(data=items, meta={"limit": limit, "has_more": has_more,
                                   "next_cursor": items[-1]["created_at"] if items and has_more else None})


@router.post("/lectures")
def lectures_create(ctx):
    auth.require_write(ctx.principal)
    tid = auth.require_teacher(ctx.principal)
    with ctx.conn.cursor() as cur:
        cur.execute("""INSERT INTO edu.lecture(teacher_id, course_code, lesson_no, title, subject,
                                               stage, status, payload)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
                    (tid,
                     _opt(ctx, ctx.body, "course_code", limit=64) or "",
                     _opt(ctx, ctx.body, "lesson_no", kind=int),
                     _opt(ctx, ctx.body, "title", limit=200) or "",
                     _opt(ctx, ctx.body, "subject", limit=16) or "math",
                     _opt(ctx, ctx.body, "stage", limit=16) or "",
                     _opt(ctx, ctx.body, "status", choices=("draft", "generated", "edited", "archived")) or "draft",
                     jsonb(ctx.body.get("payload") or {})))
        row = one(cur)
    return Reply(data=row, status=201)


@router.get("/lectures/{lid}")
def lectures_show(ctx):
    tid = auth.require_teacher(ctx.principal)
    row = _owned(ctx, "edu.lecture", "id", ctx.params["lid"], tid)
    with ctx.conn.cursor() as cur:
        cur.execute("""SELECT seq, question_key, role, note FROM edu.lecture_item
                       WHERE lecture_id = %s ORDER BY seq""", (ctx.params["lid"],))
        row["items"] = rows(cur)
    return row


@router.put("/lectures/{lid}/items")
def lectures_items_put(ctx):
    auth.require_write(ctx.principal)
    tid = auth.require_teacher(ctx.principal)
    _owned(ctx, "edu.lecture", "id", ctx.params["lid"], tid)
    items = ctx.body.get("items")
    if not isinstance(items, list):
        raise Unprocessable("items 必须是数组")
    with ctx.conn.cursor() as cur:
        cur.execute("DELETE FROM edu.lecture_item WHERE lecture_id = %s", (ctx.params["lid"],))
        for seq, item in enumerate(items, start=1):
            if not isinstance(item, dict):
                raise Unprocessable(f"第 {seq} 项不是对象")
            cur.execute("""INSERT INTO edu.lecture_item(lecture_id, seq, question_key, role, note)
                           VALUES (%s,%s,%s,%s,%s)""",
                        (ctx.params["lid"], seq, item.get("key") or None,
                         field(item, "role", choices=("example", "practice", "homework", "warmup")
                               ) if item.get("role") else "example",
                         str(item.get("note") or "")[:500]))
        cur.execute("UPDATE edu.lecture SET updated_at = now() WHERE id = %s", (ctx.params["lid"],))
    return {"lecture": ctx.params["lid"], "items": len(items)}


# ================================================================ 任务
@router.get("/jobs")
def jobs_list(ctx):
    limit, cursor = ctx.page()
    tid = auth.require_teacher(ctx.principal)
    where, params = ["teacher_id = %s"], [tid]
    if ctx.q("status"):
        where.append("status = %s")
        params.append(ctx.q("status"))
    if cursor:
        where.append("created_at < %s::timestamptz")
        params.append(cursor)
    with ctx.conn.cursor() as cur:
        cur.execute(f"""SELECT id, kind, status, note, cancel, cost, calls, total,
                               created_at, finished_at
                        FROM edu.job WHERE {' AND '.join(where)}
                        ORDER BY created_at DESC LIMIT %s""", params + [limit + 1])
        items = rows(cur)
    has_more = len(items) > limit
    items = items[:limit]
    return Reply(data=items, meta={"limit": limit, "has_more": has_more,
                                   "next_cursor": items[-1]["created_at"] if items and has_more else None})


@router.get("/jobs/{jid}")
def jobs_show(ctx):
    tid = auth.require_teacher(ctx.principal)
    row = _owned(ctx, "edu.job", "id", ctx.params["jid"], tid)
    with ctx.conn.cursor() as cur:
        cur.execute("""SELECT seq, key, title, status, result, cost, calls, note
                       FROM edu.job_item WHERE job_id = %s ORDER BY seq""", (ctx.params["jid"],))
        row["items"] = rows(cur)
    return row


@router.post("/jobs/{jid}/cancel")
def jobs_cancel(ctx):
    auth.require_write(ctx.principal)
    tid = auth.require_teacher(ctx.principal)
    _owned(ctx, "edu.job", "id", ctx.params["jid"], tid)
    with ctx.conn.cursor() as cur:
        cur.execute("""UPDATE edu.job SET cancel = true, updated_at = now()
                       WHERE id = %s AND status IN ('queued','running') RETURNING id, status""",
                    (ctx.params["jid"],))
        row = one(cur)
    if not row:
        raise Conflict("任务已经结束，无法取消")
    return row


# ================================================================ 事件与批注
@router.get("/events")
def events_list(ctx):
    limit, cursor = ctx.page()
    where, params = ["TRUE"], []
    if ctx.q("system"):
        where.append("system = %s")
        params.append(ctx.q("system"))
    if ctx.q("action"):
        where.append("action = %s")
        params.append(ctx.q("action"))
    if ctx.q("teacher"):
        where.append("teacher_id = %s")
        params.append(ctx.q_int("teacher"))
    elif ctx.principal.teacher_id and ctx.principal.kind != "key":
        where.append("teacher_id = %s")
        params.append(ctx.principal.teacher_id)
    if cursor:
        where.append("id < %s")
        params.append(int(cursor))
    with ctx.conn.cursor() as cur:
        cur.execute(f"""SELECT id, system, teacher_id, actor_name, event_key, action, subject,
                               quantity, at, meta
                        FROM core.event WHERE {' AND '.join(where)}
                        ORDER BY id DESC LIMIT %s""", params + [limit + 1])
        items = rows(cur)
    has_more = len(items) > limit
    items = items[:limit]
    return Reply(data=items, meta={"limit": limit, "has_more": has_more,
                                   "next_cursor": items[-1]["id"] if items and has_more else None})


@router.post("/events")
def events_create(ctx):
    auth.require_write(ctx.principal)
    tid = auth.require_teacher(ctx.principal)
    system = field(ctx.body, "system", choices=("diag", "edu", "print"))
    with ctx.conn.cursor() as cur:
        cur.execute("""INSERT INTO core.event(system, teacher_id, actor_name, event_key, action,
                                              subject, quantity, meta)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
                       ON CONFLICT (system, event_key) DO NOTHING
                       RETURNING id, at""",
                    (system, tid, ctx.principal.name,
                     field(ctx.body, "event_key", limit=120),
                     field(ctx.body, "action", limit=80),
                     _opt(ctx, ctx.body, "subject", limit=64) or "",
                     _opt(ctx, ctx.body, "quantity", kind=int),
                     jsonb(ctx.body.get("meta") or {})))
        row = one(cur)
    return Reply(data=row or {"duplicate": True}, status=201 if row else 200)


@router.get("/annotations")
def annotations_list(ctx):
    limit, cursor = ctx.page()
    where, params = ["TRUE"], []
    if ctx.q("system"):
        where.append("system = %s")
        params.append(ctx.q("system"))
    if ctx.q("page"):
        where.append("page = %s")
        params.append(ctx.q("page"))
    if ctx.q("status"):
        where.append("status = %s")
        params.append(ctx.q("status"))
    if cursor:
        where.append("id < %s")
        params.append(int(cursor))
    with ctx.conn.cursor() as cur:
        cur.execute(f"""SELECT id, system, ext_id, teacher_id, page, tag, body, status,
                               created_at, updated_at
                        FROM core.annotation WHERE {' AND '.join(where)}
                        ORDER BY id DESC LIMIT %s""", params + [limit + 1])
        items = rows(cur)
    has_more = len(items) > limit
    items = items[:limit]
    return Reply(data=items, meta={"limit": limit, "has_more": has_more,
                                   "next_cursor": items[-1]["id"] if items and has_more else None})


@router.post("/annotations")
def annotations_create(ctx):
    auth.require_write(ctx.principal)
    with ctx.conn.cursor() as cur:
        cur.execute("""INSERT INTO core.annotation(system, ext_id, teacher_id, page, tag, body)
                       VALUES (%s,%s,%s,%s,%s,%s) RETURNING *""",
                    (field(ctx.body, "system", choices=("diag", "edu")),
                     _opt(ctx, ctx.body, "ext_id", limit=64),
                     ctx.principal.teacher_id,
                     field(ctx.body, "page", limit=120),
                     _opt(ctx, ctx.body, "tag", limit=32) or "",
                     _opt(ctx, ctx.body, "body", limit=4000) or ""))
        row = one(cur)
    return Reply(data=row, status=201)


@router.patch("/annotations/{aid}")
def annotations_patch(ctx):
    auth.require_write(ctx.principal)
    allowed = {
        "status": lambda p: field(p, "status", choices=("open", "done", "wontfix")),
        "body": lambda p: _opt(ctx, p, "body", limit=4000) or "",
    }
    return _update(ctx, "core.annotation", "id", int(ctx.params["aid"]), ctx.body, allowed)


@router.delete("/annotations/{aid}")
def annotations_delete(ctx):
    auth.require_write(ctx.principal)
    with ctx.conn.cursor() as cur:
        cur.execute("DELETE FROM core.annotation WHERE id = %s RETURNING id", (int(ctx.params["aid"]),))
        row = one(cur)
    if not row:
        raise NotFound("批注不存在")
    return {"deleted": row["id"]}


# ================================================================ 密钥
@router.get("/keys")
def keys_list(ctx):
    if "admin" not in ctx.principal.scopes:
        raise Forbidden("只有管理员能查看密钥")
    with ctx.conn.cursor() as cur:
        cur.execute("""SELECT id, name, prefix, scopes, teacher_id, created_at, last_used_at, revoked_at
                       FROM core.api_key ORDER BY id DESC LIMIT 200""")
        return rows(cur)


@router.post("/keys")
def keys_create(ctx):
    if "admin" not in ctx.principal.scopes:
        raise Forbidden("只有管理员能签发密钥")
    name = field(ctx.body, "name", limit=80)
    scopes = ctx.body.get("scopes") or ["read"]
    if not isinstance(scopes, list) or not set(scopes) <= {"read", "write", "admin"}:
        raise Unprocessable("scopes 只能是 read/write/admin 的子集")
    raw = "sk_" + secrets.token_urlsafe(32)
    with ctx.conn.cursor() as cur:
        cur.execute("""INSERT INTO core.api_key(name, prefix, key_hash, scopes, teacher_id)
                       VALUES (%s,%s,%s,%s,%s) RETURNING id, name, prefix, scopes, teacher_id""",
                    (name, raw[:11], auth.hash_key(raw), scopes,
                     _opt(ctx, ctx.body, "teacher_id", kind=int) or ctx.principal.teacher_id))
        row = one(cur)
    # 明文只在这里出现一次，库里只留 sha256
    return Reply(data={**row, "key": raw}, status=201,
                 headers={"Cache-Control": "no-store"})


@router.delete("/keys/{kid}")
def keys_revoke(ctx):
    if "admin" not in ctx.principal.scopes:
        raise Forbidden("只有管理员能撤销密钥")
    with ctx.conn.cursor() as cur:
        cur.execute("""UPDATE core.api_key SET revoked_at = now()
                       WHERE id = %s AND revoked_at IS NULL RETURNING id""", (int(ctx.params["kid"]),))
        row = one(cur)
    if not row:
        raise NotFound("密钥不存在或已撤销")
    return {"revoked": row["id"]}


# ================================================================ 统计
@router.get("/stats/overview")
def stats_overview(ctx):
    """日报口径：老师每天做了什么。诊断站与教研室的看板都从这里取数。"""
    tid = ctx.principal.teacher_id
    days = ctx.q_int("days", 7, lo=1, hi=90)
    with ctx.conn.cursor() as cur:
        cur.execute("""SELECT current_date - g AS day
                       FROM generate_series(0, %s - 1) g""", (days,))
        calendar = [r["day"] for r in rows(cur)]
        cur.execute("""
            SELECT at::date AS day, system, action, count(*) AS n
              FROM core.event
             WHERE at >= current_date - %s
               AND (%s::bigint IS NULL OR teacher_id = %s)
             GROUP BY 1, 2, 3 ORDER BY 1 DESC""", (days, tid, tid))
        by_action = rows(cur)
        cur.execute("""
            SELECT count(*) AS papers,
                   coalesce(round(avg(CASE WHEN total > 0 THEN score / total * 100 END), 1), 0) AS avg_rate
              FROM diag.paper
             WHERE created_at >= current_date - %s
               AND (%s::bigint IS NULL OR teacher_id = %s)""", (days, tid, tid))
        papers = one(cur)
        cur.execute("""
            SELECT verdict, count(*) AS n FROM diag.paper_item i
              JOIN diag.paper p ON p.id = i.paper_id
             WHERE p.created_at >= current_date - %s
               AND (%s::bigint IS NULL OR p.teacher_id = %s)
             GROUP BY 1""", (days, tid, tid))
        verdicts = {r["verdict"]: r["n"] for r in rows(cur)}
        cur.execute("""
            SELECT coalesce(sum(cost),0) AS cost, coalesce(sum(calls),0) AS calls
              FROM edu.llm_usage
             WHERE day >= current_date - %s AND (%s::bigint IS NULL OR teacher_id = %s)""",
                    (days, tid, tid))
        llm = one(cur)
    return {"days": days, "calendar": calendar, "events": by_action, "papers": papers,
            "verdicts": verdicts, "llm": llm}


# ================================================================ 文档（过渡层）
# 前端把 localStorage 的命名空间整体搬到这里：key 一一对应，payload 是原来的 JSON。
# 真正需要统计的数据不要停在这儿——用上面 profiles / papers / wrongs / lectures，
# 否则一年后你会得到第二个没人敢删的 localStorage。
@router.get("/documents")
def documents_list(ctx):
    limit, cursor = ctx.page()
    owner = auth.require_owner(ctx.principal)
    where, params = ["owner = %s"], [owner]
    if ctx.q("namespace"):
        where.append("namespace = %s")
        params.append(ctx.q("namespace"))
    if cursor:
        where.append("(namespace, key) > (%s, %s)")
        params += cursor
    with ctx.conn.cursor() as cur:
        cur.execute(f"""SELECT namespace, key, rev, updated_at,
                               length(payload::text) AS bytes
                        FROM core.document WHERE {' AND '.join(where)}
                        ORDER BY namespace, key LIMIT %s""", params + [limit + 1])
        items = rows(cur)
    has_more = len(items) > limit
    items = items[:limit]
    return Reply(data=items, meta={
        "limit": limit, "has_more": has_more,
        "next_cursor": [items[-1]["namespace"], items[-1]["key"]] if items and has_more else None})


@router.get("/documents/{namespace}/{key}")
def documents_get(ctx):
    owner = auth.require_owner(ctx.principal)
    with ctx.conn.cursor() as cur:
        cur.execute("""SELECT namespace, key, rev, payload, updated_at FROM core.document
                       WHERE owner = %s AND namespace = %s AND key = %s""",
                    (owner, ctx.params["namespace"], ctx.params["key"]))
        row = one(cur)
    if not row:
        raise NotFound("文档不存在")
    return row


@router.put("/documents/{namespace}/{key}")
def documents_put(ctx):
    """带 rev 的写入：rev 对不上就 409，把线上那版一起返回。

    前端两个标签页同时改同一个命名空间时，没有这个检查就是后写的覆盖先写的，
    而且用户永远不知道自己丢了什么。
    """
    auth.require_write(ctx.principal)
    owner = auth.require_owner(ctx.principal)
    payload = ctx.body.get("payload")
    if payload is None:
        raise Unprocessable("缺少 payload")
    if len(json.dumps(payload, ensure_ascii=False)) > 200_000:
        raise Unprocessable("单个文档超过 200KB，请拆成多个 key")
    expect = _opt(ctx, ctx.body, "rev", kind=int)
    ns, key = ctx.params["namespace"][:64], ctx.params["key"][:120]
    with ctx.conn.cursor() as cur:
        cur.execute("""SELECT rev FROM core.document
                       WHERE owner = %s AND namespace = %s AND key = %s""", (owner, ns, key))
        current = one(cur)
        if current:
            if expect is not None and expect != current["rev"]:
                raise Conflict("版本不一致，请刷新后再改",
                               details={"rev": current["rev"]})
            cur.execute("""UPDATE core.document SET payload = %s, rev = rev + 1, updated_at = now()
                           WHERE owner = %s AND namespace = %s AND key = %s
                           RETURNING namespace, key, rev, updated_at""",
                        (jsonb(payload), owner, ns, key))
        else:
            cur.execute("""INSERT INTO core.document(owner, teacher_id, namespace, key, payload)
                           VALUES (%s,%s,%s,%s,%s) RETURNING namespace, key, rev, updated_at""",
                        (owner, ctx.principal.teacher_id, ns, key, jsonb(payload)))
        row = one(cur)
    return row


@router.delete("/documents/{namespace}/{key}")
def documents_delete(ctx):
    auth.require_write(ctx.principal)
    owner = auth.require_owner(ctx.principal)
    with ctx.conn.cursor() as cur:
        cur.execute("""DELETE FROM core.document WHERE owner = %s AND namespace = %s AND key = %s
                       RETURNING key""", (owner, ctx.params["namespace"], ctx.params["key"]))
        row = one(cur)
    if not row:
        raise NotFound("文档不存在")
    return {"deleted": row["key"]}
