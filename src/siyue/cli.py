"""siyue —— 统一后端命令行。

两类命令，边界很清楚：

  运维类（直连数据库，需要 DSN）
    serve / db / import / identity / export / doctor
    —— 迁移、批量导入、身份绑定、备份，这些不该开放成 HTTP 接口。

  数据类（走 /api，需要 --api 与 --token）
    meta / topics / questions / search / profiles / papers / wrongs /
    lectures / jobs / events / keys / stats
    —— 和外部集成走同一条路。这也意味着 CLI 本身就是接口契约的回归测试：
       接口改坏了，CLI 立刻跑不动。

退出码：0 成功 · 2 用法错 · 3 无权限 · 4 对象不存在 · 5 服务端错误 · 6 连不上
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

EXIT = {"ok": 0, "usage": 2, "auth": 3, "missing": 4, "server": 5, "network": 6}


class CliError(Exception):
    def __init__(self, message: str, code: str = "usage", details: Any = None):
        super().__init__(message)
        self.message = message
        self.code = code
        self.details = details


# ================================================================ HTTP 客户端
class Client:
    def __init__(self, base: str, token: str):
        self.base = base.rstrip("/")
        self.token = token

    def _call(self, method: str, path: str, body: dict | None = None) -> Any:
        url = self.base + path
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method, headers={
            "Authorization": "Bearer " + self.token,
            "Accept": "application/json",
            "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as res:
                payload = json.loads(res.read() or b"{}")
        except urllib.error.HTTPError as exc:
            raw = exc.read() or b"{}"
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError:
                raise CliError(f"HTTP {exc.code}", "server")
            err = payload.get("error") or {}
            code = {401: "auth", 403: "auth", 404: "missing"}.get(exc.code, "server")
            message = err.get("message") or f"HTTP {exc.code}"
            rid = payload.get("request_id")
            raise CliError(f"{message}（{err.get('code') or exc.code}"
                           + (f"，request_id {rid}" if rid else "") + "）", code,
                           err.get("details"))
        except urllib.error.URLError as exc:
            raise CliError(f"连不上 {self.base}：{exc.reason}", "network")
        return payload.get("data")

    def get(self, path, **params):
        query = "&".join(f"{k}={urllib.parse.quote(str(v))}" for k, v in params.items()
                         if v not in (None, ""))
        return self._call("GET", path + ("?" + query if query else ""))

    def post(self, path, body=None):
        return self._call("POST", path, body or {})

    def patch(self, path, body=None):
        return self._call("PATCH", path, body or {})

    def put(self, path, body=None):
        return self._call("PUT", path, body or {})

    def delete(self, path):
        return self._call("DELETE", path)


# ================================================================ 输出
def _w(text: str) -> int:
    """终端显示宽度：中日韩字符占两格。"""
    return sum(2 if ord(ch) > 0x2E80 else 1 for ch in text)


def _fit(text: str, maxw: int) -> str:
    if maxw <= 0 or _w(text) <= maxw:
        return text
    out, used = [], 0
    for ch in text:
        w = 2 if ord(ch) > 0x2E80 else 1
        if used + w > maxw - 1:
            break
        out.append(ch)
        used += w
    return "".join(out) + "…"


def _cell(value: Any, maxw: int = 0) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, (dict, list)):
        return _fit(json.dumps(value, ensure_ascii=False), maxw or 60)
    return _fit(str(value), maxw)


def render_table(items: list[dict], columns: list[str] | None = None,
                 max_width: int = 40) -> str:
    """默认把超长列（题干）截到 40 格：整段题干铺满屏幕反而看不清。

    要完整内容用 --json。
    """
    if not items:
        return "（空）"
    if not isinstance(items, list):
        items = [items]
    columns = columns or [k for k in items[0].keys()]
    rows = [[_cell(item.get(c), max_width) for c in columns] for item in items]
    width = _w
    widths = [max(width(str(c)), *(width(r[i]) for r in rows)) for i, c in enumerate(columns)]
    line = "  ".join(str(c).ljust(widths[i]) for i, c in enumerate(columns))
    out = [line, "  ".join("─" * w for w in widths)]
    for r in rows:
        out.append("  ".join(r[i] + " " * (widths[i] - width(r[i])) for i in range(len(columns))))
    return "\n".join(out)


def emit(data: Any, args, columns: list[str] | None = None) -> None:
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    elif args.csv:
        rows = data if isinstance(data, list) else [data]
        if not rows:
            return
        writer = csv.DictWriter(sys.stdout, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        for row in rows:
            writer.writerow({k: _cell(v) for k, v in row.items()})
    elif isinstance(data, list):
        print(render_table(data, columns))
        print(f"\n{len(data)} 条")
    elif isinstance(data, dict):
        print(render_table([data], columns))
    else:
        print(data)


# ================================================================ 配置
def settings_from(args):
    from .settings import load

    s = load()
    dsn = args.dsn or s.dsn
    base = args.api or f"http://{s.host}:{s.port}"
    token = args.token or os.environ.get("SIYUE_TOKEN", "")
    return s, dsn, base, token


def api(args) -> Client:
    _, _, base, token = settings_from(args)
    if not token:
        raise CliError("数据命令需要 --token 或环境变量 SIYUE_TOKEN（用 siyue keys create 签发）")
    return Client(base, token)


def db_conn(args, required: bool = True):
    import psycopg
    from psycopg.rows import dict_row

    _, dsn, _, _ = settings_from(args)
    if not dsn:
        if required:
            raise CliError("这个命令需要数据库连接：--dsn 或 SIYUE_DSN")
        return None
    try:
        return psycopg.connect(dsn, row_factory=dict_row, autocommit=True)
    except Exception as exc:
        raise CliError(f"连不上数据库：{exc}", "network")


# ================================================================ 命令：运维
def cmd_serve(args) -> int:
    from .serve import serve
    from .settings import load

    s = load()
    if args.host or args.port:
        from dataclasses import replace

        s = replace(s, host=args.host or s.host, port=args.port or s.port)
    serve(s)
    return 0


def cmd_db(args) -> int:
    from . import migrate

    _, dsn, _, _ = settings_from(args)
    return migrate.run(args.action, dsn, args.to)


def cmd_import(args) -> int:
    from . import ingest

    _, dsn, _, _ = settings_from(args)
    if not dsn:
        raise CliError("导入需要数据库连接：--dsn 或 SIYUE_DSN")
    argv = [args.what]
    if args.src:
        argv += ["--from", args.src]
    if args.limit:
        argv += ["--limit", str(args.limit)]
    return ingest.main(argv + ["--dsn", dsn])


def cmd_identity(args) -> int:
    conn = db_conn(args)
    with conn:
        cur = conn.cursor()
        if args.action == "list":
            cur.execute("""SELECT i.staff_id, i.name, i.teacher_id, t.username, i.last_seen
                           FROM core.identity i LEFT JOIN public.teacher t ON t.id = i.teacher_id
                           ORDER BY i.last_seen DESC LIMIT 100""")
            emit([dict(r) for r in cur.fetchall()], args)
        elif args.action == "bind":
            if not args.staff:
                raise CliError("bind 需要 --staff")
            if args.teacher:
                cur.execute("SELECT id, username FROM public.teacher WHERE id = %s", (args.teacher,))
                row = cur.fetchone()
                if not row:
                    raise CliError(f"没有 ID 为 {args.teacher} 的老师", "missing")
            try:
                cur.execute("""INSERT INTO core.identity(staff_id, name, teacher_id, notes)
                               VALUES (%s,'',%s,%s)
                               ON CONFLICT (staff_id) DO UPDATE
                                  SET teacher_id = EXCLUDED.teacher_id,
                                      notes = EXCLUDED.notes, last_seen = now()
                               RETURNING staff_id, teacher_id""",
                            (args.staff, args.teacher, args.note or ""))
            except Exception as exc:
                raise CliError(f"绑定失败：{exc}")
            print(f"已绑定 {args.staff} → teacher {args.teacher}")
        elif args.action == "unbind":
            if not args.staff:
                raise CliError("unbind 需要 --staff")
            cur.execute("UPDATE core.identity SET teacher_id = NULL WHERE staff_id = %s", (args.staff,))
            print(f"已解绑 {args.staff}")
    return 0


def cmd_export(args) -> int:
    conn = db_conn(args)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    tables = {
        "bank.topic": "SELECT * FROM bank.topic ORDER BY key",
        "bank.topic_prereq": "SELECT * FROM bank.topic_prereq",
        "bank.question": "SELECT * FROM bank.question ORDER BY key",
        "diag.paper": "SELECT * FROM diag.paper",
        "diag.wrong_item": "SELECT * FROM diag.wrong_item",
        "edu.lecture": "SELECT * FROM edu.lecture",
        "core.event": "SELECT * FROM core.event ORDER BY id",
    }
    with conn:
        cur = conn.cursor()
        for name, sql in tables.items():
            path = out / (name.replace(".", "_") + ".jsonl")
            cur.execute(sql)
            n = 0
            with path.open("w", encoding="utf-8") as fh:
                for row in cur:
                    fh.write(json.dumps({k: str(v) if not isinstance(
                        v, (int, float, bool, type(None), dict, list)) else v
                        for k, v in dict(row).items()}, ensure_ascii=False) + "\n")
                    n += 1
            print(f"  {path.name}  {n} 行")
    print(f"导出完成：{out}")
    return 0


def cmd_doctor(args) -> int:
    """上线前先跑这个。它查的是「会真的出事」的项，不是好看的健康分。"""
    problems: list[str] = []
    notes: list[str] = []
    conn = db_conn(args, required=False)
    if conn is None:
        problems.append("没有 DSN，无法检查数据库")
    else:
        with conn:
            cur = conn.cursor()
            from . import migrate

            cur.execute("SELECT tablename FROM pg_tables WHERE schemaname='public'")
            have = {r["tablename"] for r in cur.fetchall()}
            missing = [t for t in migrate.REQUIRED_PUBLIC if t not in have]
            if missing:
                problems.append(f"public 缺少 {', '.join(missing)}：这不是打印站主库")
            cur.execute("SELECT version FROM core.schema_migration ORDER BY version")
            applied = [r["version"] for r in cur.fetchall()]
            expected = [p.name for p in sorted(migrate.MIGRATIONS.glob("*.sql"))]
            for name in expected:
                if name not in applied:
                    problems.append(f"迁移 {name} 还没应用")
            cur.execute("SELECT count(*) AS n FROM bank.question WHERE topic_key IS NULL")
            orphan_q = cur.fetchone()["n"]
            if orphan_q:
                notes.append(f"{orphan_q} 道题没有挂知识点（检索得到，诊断用不上）")
            cur.execute("""SELECT count(*) AS n FROM bank.topic t
                           WHERE NOT EXISTS (SELECT 1 FROM bank.question q WHERE q.topic_key = t.key)""")
            empty_topic = cur.fetchone()["n"]
            if empty_topic:
                notes.append(f"{empty_topic} 个知识点没有题（诊断时出不了题）")
            cur.execute("SELECT count(*) AS n FROM core.identity WHERE teacher_id IS NULL")
            unbound = cur.fetchone()["n"]
            if unbound:
                notes.append(f"{unbound} 个 staff 身份还没绑定老师（这些账号只能读）")
            for label, sql in (
                ("题库", "SELECT count(*) AS n FROM bank.question"),
                ("知识点", "SELECT count(*) AS n FROM bank.topic"),
                ("先修", "SELECT count(*) AS n FROM bank.topic_prereq"),
                ("试卷", "SELECT count(*) AS n FROM diag.paper"),
                ("事件", "SELECT count(*) AS n FROM core.event"),
            ):
                cur.execute(sql)
                notes.append(f"{label} {cur.fetchone()['n']} 行")
    _, _, base, token = settings_from(args)
    try:
        with urllib.request.urlopen(base + "/health", timeout=5) as res:
            health = json.loads(res.read())
        notes.append(f"接口 {base} 在线（{health['data'].get('db')}）")
    except Exception:
        notes.append(f"接口 {base} 没响应（只在跑本机服务时需要它在线）")

    print("检查结果：")
    for item in notes:
        print("  ·", item)
    if problems:
        print("\n必须处理：")
        for item in problems:
            print("  ✗", item)
        return EXIT["server"]
    print("\n没有阻塞问题。")
    return 0


# ================================================================ 命令：数据
def cmd_meta(args) -> int:
    data = api(args).get("/meta")
    emit(data["counts"] | {"principal": data["principal"]}, args)
    return 0


def cmd_topics(args) -> int:
    c = api(args)
    if args.action == "show":
        emit(c.get(f"/topics/{args.key}"), args)
    elif args.action == "prereqs":
        data = c.get(f"/topics/{args.key}/prereqs", depth=args.depth)
        emit(data["items"], args, ["depth", "key", "name", "grade", "stage", "strength"])
    else:
        emit(c.get("/topics", subject=args.subject, stage=args.stage, grade=args.grade,
                   q=args.q, limit=args.limit), args)
    return 0


def cmd_questions(args) -> int:
    c = api(args)
    if args.action == "show":
        emit(c.get(f"/questions/{args.key}"), args)
    else:
        emit(c.get("/questions", topic=args.topic, stage=args.stage, difficulty=args.difficulty,
                   kind=args.kind, q=args.q, limit=args.limit), args,
             ["key", "kind", "stage", "grade", "difficulty", "qtype", "stem"])
    return 0


def cmd_search(args) -> int:
    term = " ".join(args.term).strip()
    data = api(args).post(f"/questions/search?limit={args.limit}",
                          {"q": term, "stage": args.stage, "topic": args.topic})
    emit(data, args, ["key", "stage", "grade", "difficulty", "qtype", "stem"])
    return 0


def cmd_profiles(args) -> int:
    c = api(args)
    if args.action == "list":
        emit(c.get("/profiles", q=args.q, limit=args.limit), args,
             ["id", "name", "grade", "subject", "created_at"])
    elif args.action == "show":
        emit(c.get(f"/profiles/{args.pid}"), args)
    elif args.action == "add":
        emit(c.post("/profiles", {"name": args.name, "grade": args.grade or "",
                                     "subject": args.subject or "math",
                                     "note": args.note or ""}), args)
    elif args.action == "archive":
        emit(c.delete(f"/profiles/{args.pid}"), args)
    return 0


def cmd_papers(args) -> int:
    c = api(args)
    if args.action == "list":
        emit(c.get("/papers", status=args.status, q=args.q, limit=args.limit), args,
             ["id", "student_name", "title", "status", "score", "total", "created_at"])
    else:
        emit(c.get(f"/papers/{args.pid}"), args)
    return 0


def cmd_wrongs(args) -> int:
    c = api(args)
    if args.action == "list":
        emit(c.get("/wrongs", state=args.state, topic=args.topic, limit=args.limit), args,
             ["id", "stem", "answer", "given", "state", "created_at"])
    else:
        emit(c.post("/wrongs", {"stem": args.stem, "answer": args.answer or "",
                                   "given": args.given or "", "topic": args.topic or None,
                                   "profile_id": args.profile or None}), args)
    return 0


def cmd_lectures(args) -> int:
    c = api(args)
    if args.action == "list":
        emit(c.get("/lectures", course=args.course, limit=args.limit), args,
             ["id", "course_code", "lesson_no", "title", "status", "updated_at"])
    else:
        emit(c.get(f"/lectures/{args.lid}"), args)
    return 0


def cmd_jobs(args) -> int:
    c = api(args)
    if args.action == "list":
        emit(c.get("/jobs", status=args.status, limit=args.limit), args,
             ["id", "kind", "status", "total", "cost", "created_at"])
    elif args.action == "show":
        emit(c.get(f"/jobs/{args.jid}"), args)
    else:
        emit(c.post(f"/jobs/{args.jid}/cancel"), args)
    return 0


def cmd_events(args) -> int:
    emit(api(args).get("/events", system=args.system, action=args.action,
                       limit=args.limit), args,
         ["id", "at", "system", "teacher_id", "action", "subject", "quantity"])
    return 0


def _keys_offline(args) -> int:
    """不经 HTTP，直接读写 core.api_key。

    存在的理由：在线签发要求调用者自己持有 admin 密钥，而全新部署时库里一个
    密钥都没有，于是卡成「没有 key 就签不出 key」，第一次上线永远走不通。
    这条路径不扩大攻击面——手上能拿到 DSN 的人本来就有整库权限。
    """
    import secrets

    from . import auth

    conn = db_conn(args)
    COLS = ["id", "name", "prefix", "scopes", "teacher_id",
            "created_at", "last_used_at", "revoked_at"]
    try:
        if args.action == "list":
            rows = conn.execute(
                f"""SELECT {', '.join(COLS)} FROM core.api_key
                    ORDER BY id DESC LIMIT 200""").fetchall()
            emit(list(rows), args, COLS)
            return 0

        if args.action == "create":
            name = (args.name or "").strip()
            if not name:
                raise CliError("签发密钥需要 --name")
            scopes = list(args.scope or ["read"])
            bad = set(scopes) - {"read", "write", "admin"}
            if bad:
                raise CliError("scopes 只能取 read/write/admin，不认识："
                               + ", ".join(sorted(bad)))
            raw = "sk_" + secrets.token_urlsafe(32)
            row = conn.execute(
                """INSERT INTO core.api_key(name, prefix, key_hash, scopes, teacher_id)
                   VALUES (%s,%s,%s,%s,%s)
                   RETURNING id, name, prefix, scopes, teacher_id""",
                (name, raw[:11], auth.hash_key(raw), scopes,
                 args.teacher or None)).fetchone()
            # 明文只出现这一次，库里只留 sha256（与服务端 keys_create 行为一致）
            print("密钥（只显示这一次，之后库里只有哈希）：\n")
            print(f"  {raw}\n")
            print(f"  id={row['id']} name={row['name']} "
                  f"scopes={','.join(row['scopes'])}")
            print("\n用法：export SIYUE_TOKEN='" + raw + "'")
            return 0

        if not args.kid:
            raise CliError("撤销密钥需要密钥 id：siyue keys revoke <id>")
        row = conn.execute(
            """UPDATE core.api_key SET revoked_at = now()
               WHERE id = %s AND revoked_at IS NULL RETURNING id""",
            (int(args.kid),)).fetchone()
        if not row:
            raise CliError("密钥不存在或已撤销", "not_found")
        print(f"已撤销 id={row['id']}")
        return 0
    finally:
        conn.close()


def cmd_keys(args) -> int:
    # 没 token 但有 DSN 时走离线路径（首次部署的唯一入口）
    _, dsn, _, _ = settings_from(args)
    if not (args.token or os.environ.get("SIYUE_TOKEN")) and dsn:
        return _keys_offline(args)

    c = api(args)
    if args.action == "list":
        emit(c.get("/keys"), args, ["id", "name", "prefix", "scopes", "teacher_id",
                                      "created_at", "revoked_at"])
    elif args.action == "create":
        data = c.post("/keys", {"name": args.name, "scopes": args.scope or ["read"],
                                   "teacher_id": args.teacher or None})
        print(f"密钥（只显示这一次，之后库里只有哈希）：\n\n  {data['key']}\n")
        print(f"  id={data['id']} name={data['name']} scopes={','.join(data['scopes'])}")
        print("\n用法：export SIYUE_TOKEN='" + data["key"] + "'")
    else:
        emit(c.delete(f"/keys/{args.kid}"), args)
    return 0


def cmd_stats(args) -> int:
    data = api(args).get("/stats/overview", days=args.days)
    if args.json:
        emit(data, args)
        return 0
    print(f"近 {data['days']} 天")
    print(f"  试卷 {data['papers']['papers']} 份 · 平均得分率 {data['papers']['avg_rate']}%")
    if data["verdicts"]:
        v = data["verdicts"]
        print(f"  逐题：对 {v.get('correct', 0)} · 半对 {v.get('half', 0)} · "
              f"错 {v.get('wrong', 0)} · 空 {v.get('blank', 0)}")
    print(f"  模型：{data['llm']['calls']} 次 · ¥{data['llm']['cost']}")
    if data["events"]:
        print("\n  操作：")
        print(render_table(data["events"], ["day", "system", "action", "n"]))
    return 0


# ================================================================ 参数
def _common() -> argparse.ArgumentParser:
    """全局参数。子命令里也能写，日常都是 `siyue doctor --dsn ...` 这种顺序。

    SUPPRESS 是必须的：子命令那份默认值不能覆盖写在命令前面的同名参数，
    否则 `siyue --dsn A doctor` 会被子命令的 None 抹掉。
    """
    p = argparse.ArgumentParser(add_help=False)
    p.add_argument("--dsn", default=argparse.SUPPRESS, help="PostgreSQL DSN（运维命令用）")
    p.add_argument("--api", default=argparse.SUPPRESS, help="接口地址，默认按 SIYUE_CORE_HOST/PORT")
    p.add_argument("--token", default=argparse.SUPPRESS, help="接口令牌，或环境变量 SIYUE_TOKEN")
    p.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="输出原始 JSON")
    p.add_argument("--csv", action="store_true", default=argparse.SUPPRESS, help="输出 CSV")
    return p


def build_parser() -> argparse.ArgumentParser:
    common = _common()
    ap = argparse.ArgumentParser(prog="siyue", description="思跃统一后端 CLI",
                                 formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog=__doc__, parents=[common])
    ap.add_argument("--version", action="version", version="siyue-core 1.0.0")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def subcmd(name: str, **kw):
        return sub.add_parser(name, parents=[common], **kw)

    p = subcmd("serve", help="启动 API 服务")
    p.add_argument("--host")
    p.add_argument("--port", type=int)
    p.set_defaults(func=cmd_serve)

    p = subcmd("db", help="迁移")
    p.add_argument("action", choices=["status", "up", "check"])
    p.add_argument("--to")
    p.set_defaults(func=cmd_db)

    p = subcmd("import", help="导入存量数据")
    p.add_argument("what", choices=["sources", "topics", "prereqs", "questions",
                                    "realbank", "sqlite", "roster", "all"])
    p.add_argument("--from", dest="src")
    p.add_argument("--limit", type=int, default=0)
    p.set_defaults(func=cmd_import)

    p = subcmd("identity", help="staff 身份 ↔ teacher 绑定")
    p.add_argument("action", choices=["list", "bind", "unbind"])
    p.add_argument("--staff")
    p.add_argument("--teacher", type=int)
    p.add_argument("--note")
    p.set_defaults(func=cmd_identity)

    p = subcmd("export", help="导出全部数据为 JSONL")
    p.add_argument("--out", default="export")
    p.set_defaults(func=cmd_export)

    p = subcmd("doctor", help="上线前自检")
    p.set_defaults(func=cmd_doctor)

    p = subcmd("meta", help="服务自述与行数")
    p.set_defaults(func=cmd_meta)

    p = subcmd("topics", help="知识点")
    p.add_argument("action", choices=["list", "show", "prereqs"], nargs="?", default="list")
    p.add_argument("key", nargs="?")
    p.add_argument("--subject")
    p.add_argument("--stage")
    p.add_argument("--grade", type=int)
    p.add_argument("--q")
    p.add_argument("--depth", type=int, default=3)
    p.add_argument("--limit", type=int, default=20)
    p.set_defaults(func=cmd_topics)

    p = subcmd("questions", help="题库")
    p.add_argument("action", choices=["list", "show"], nargs="?", default="list")
    p.add_argument("key", nargs="?")
    p.add_argument("--topic")
    p.add_argument("--stage")
    p.add_argument("--difficulty")
    p.add_argument("--kind")
    p.add_argument("--q")
    p.add_argument("--limit", type=int, default=20)
    p.set_defaults(func=cmd_questions)

    p = subcmd("search", help="全文检索题目")
    p.add_argument("term", nargs="+")
    p.add_argument("--stage")
    p.add_argument("--topic")
    p.add_argument("--limit", type=int, default=20)
    p.set_defaults(func=cmd_search)

    p = subcmd("profiles", help="学生档案")
    p.add_argument("action", choices=["list", "show", "add", "archive"], nargs="?", default="list")
    p.add_argument("pid", nargs="?")
    p.add_argument("--name")
    p.add_argument("--grade")
    p.add_argument("--subject")
    p.add_argument("--note")
    p.add_argument("--q")
    p.add_argument("--limit", type=int, default=20)
    p.set_defaults(func=cmd_profiles)

    p = subcmd("papers", help="试卷诊断")
    p.add_argument("action", choices=["list", "show"], nargs="?", default="list")
    p.add_argument("pid", nargs="?")
    p.add_argument("--status")
    p.add_argument("--q")
    p.add_argument("--limit", type=int, default=20)
    p.set_defaults(func=cmd_papers)

    p = subcmd("wrongs", help="错题本")
    p.add_argument("action", choices=["list", "add"], nargs="?", default="list")
    p.add_argument("--state")
    p.add_argument("--topic")
    p.add_argument("--profile")
    p.add_argument("--stem")
    p.add_argument("--answer")
    p.add_argument("--given")
    p.add_argument("--limit", type=int, default=20)
    p.set_defaults(func=cmd_wrongs)

    p = subcmd("lectures", help="讲义")
    p.add_argument("action", choices=["list", "show"], nargs="?", default="list")
    p.add_argument("lid", nargs="?")
    p.add_argument("--course")
    p.add_argument("--limit", type=int, default=20)
    p.set_defaults(func=cmd_lectures)

    p = subcmd("jobs", help="后台任务")
    p.add_argument("action", choices=["list", "show", "cancel"], nargs="?", default="list")
    p.add_argument("jid", nargs="?")
    p.add_argument("--status")
    p.add_argument("--limit", type=int, default=20)
    p.set_defaults(func=cmd_jobs)

    p = subcmd("events", help="操作记录")
    p.add_argument("--system")
    p.add_argument("--action")
    p.add_argument("--limit", type=int, default=30)
    p.set_defaults(func=cmd_events)

    p = subcmd("keys", help="对外密钥")
    p.add_argument("action", choices=["list", "create", "revoke"], nargs="?", default="list")
    p.add_argument("kid", nargs="?")
    p.add_argument("--name", default="cli")
    p.add_argument("--scope", action="append")
    p.add_argument("--teacher", type=int)
    p.set_defaults(func=cmd_keys)

    p = subcmd("stats", help="概览")
    p.add_argument("--days", type=int, default=7)
    p.set_defaults(func=cmd_stats)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    for name, default in (("dsn", None), ("api", None), ("token", None),
                          ("json", False), ("csv", False)):
        if not hasattr(args, name):
            setattr(args, name, default)
    try:
        return args.func(args) or 0
    except CliError as exc:
        print(f"错误：{exc.message}", file=sys.stderr)
        if exc.details:
            print(f"  详情：{json.dumps(exc.details, ensure_ascii=False)}", file=sys.stderr)
        if exc.code == "auth":
            print("  提示：密钥无效或已撤销，用 `siyue keys create` 重新签发。", file=sys.stderr)
        return EXIT.get(exc.code, 1)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
