"""统一库迁移器。

用法：
    python3 db/migrate.py status                 # 看已应用/待应用
    python3 db/migrate.py up                     # 应用全部待跑迁移
    python3 db/migrate.py up --to 0003_edu.sql   # 只跑到某一版
    python3 db/migrate.py check                  # 校验校验和，发现被手改过的迁移

设计取舍：
- 每个文件自带 BEGIN/COMMIT，迁移器不再套事务——DDL 要能中途失败后重跑，
  而且 psycopg 的隐式事务和文件里的显式事务嵌套会报「already in transaction」。
- 校验和被记录：迁移文件事后被改（相当于悄悄改历史）会在这里被拦下。
- 不做 down。回滚靠备份 + 重建，写一半的 down 脚本比没有更危险。
"""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
# 迁移脚本放在仓库的 db/migrations，包内只放执行逻辑
MIGRATIONS = Path(os.environ.get("SIYUE_MIGRATIONS") or (HERE.parents[1] / "db" / "migrations"))

# 只认「四位数字_名字.sql」。不加这层过滤会踩一个很隐蔽的坑：
# macOS 的 tar(bsdtar) 打包时会把带 xattr 的文件额外写成 ._0001_core.sql
# 这样的 AppleDouble 元数据条目，解包后就躺在同目录里。pathlib 的 glob("*.sql")
# 会匹配以点开头的文件（shell 的 *.sql 不会，所以 ls/file/md5sum 全都看不出来），
# 于是迁移器把二进制元数据当 SQL 读，在 UTF-8 解码处炸掉。
MIGRATION_NAME = re.compile(r"^\d{4}_[A-Za-z0-9_]+\.sql$")

# public 是打印站的表，本仓只引用不创建；缺了说明连错库或还没初始化打印站
REQUIRED_PUBLIC = ("teacher", "student", "question", "course", "lesson")


def connect(dsn: str):
    import psycopg
    from psycopg.rows import dict_row

    return psycopg.connect(dsn, row_factory=dict_row, autocommit=True, connect_timeout=10)


def checksum(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def files() -> list[Path]:
    # 名字不合规的一律忽略（见 MIGRATION_NAME 的注释：要挡住 ._xxx.sql 这类元数据）
    return sorted(p for p in MIGRATIONS.glob("*.sql") if MIGRATION_NAME.match(p.name))


def ensure_ledger(conn) -> None:
    conn.execute("CREATE SCHEMA IF NOT EXISTS core")
    conn.execute(
        """CREATE TABLE IF NOT EXISTS core.schema_migration (
               version TEXT PRIMARY KEY, checksum TEXT NOT NULL,
               applied_at TIMESTAMPTZ NOT NULL DEFAULT now())"""
    )


def applied(conn) -> dict[str, str]:
    ensure_ledger(conn)
    return {r["version"]: r["checksum"] for r in conn.execute(
        "SELECT version, checksum FROM core.schema_migration")}


def check_public(conn) -> list[str]:
    have = {r["tablename"] for r in conn.execute(
        "SELECT tablename FROM pg_tables WHERE schemaname = 'public'")}
    return [t for t in REQUIRED_PUBLIC if t not in have]


def cmd_status(conn) -> int:
    done = applied(conn)
    missing = check_public(conn)
    if missing:
        print(f"⚠ public 缺少 {', '.join(missing)}：这个库看起来不是打印站的主库。")
    for path in files():
        text = path.read_text(encoding="utf-8")
        mark = "✔ 已应用" if done.get(path.name) == checksum(text) else (
            "✗ 被改过" if path.name in done else "· 待应用")
        print(f"  {mark:<8} {path.name}")
    print(f"\n共 {len(files())} 个迁移，已应用 {len(done)} 个。")
    return 0 if not missing else 2


def cmd_check(conn) -> int:
    done = applied(conn)
    bad = []
    for path in files():
        text = path.read_text(encoding="utf-8")
        if path.name in done and done[path.name] != checksum(text):
            bad.append(path.name)
    if bad:
        print("这些迁移被改过，和库里记录不一致：")
        for name in bad:
            print("  -", name)
        print("改了已应用的迁移等于改历史。新增一个迁移文件，不要改旧的。")
        return 1
    print("校验和一致。")
    return 0


def cmd_up(conn, to: str | None = None) -> int:
    missing = check_public(conn)
    if missing:
        print(f"拒绝执行：public 缺少 {', '.join(missing)}。先确认 DSN 指向打印站主库。")
        return 2
    done = applied(conn)
    ran = 0
    for path in files():
        if to and path.name > to:
            break
        text = path.read_text(encoding="utf-8")
        if done.get(path.name) == checksum(text):
            continue
        print(f"→ {path.name}")
        try:
            conn.execute(text)
        except Exception as exc:  # 迁移失败要能看清是哪一条
            print(f"\n迁移 {path.name} 失败：{exc}")
            print("文件自带事务，已回滚；修好后可直接重跑。")
            return 1
        conn.execute(
            "INSERT INTO core.schema_migration(version, checksum) VALUES (%s, %s) "
            "ON CONFLICT (version) DO UPDATE SET checksum = EXCLUDED.checksum",
            (path.name, checksum(text)))
        ran += 1
    print(f"完成，执行了 {ran} 个迁移。" if ran else "没有待应用的迁移。")
    return 0


def run(command: str, dsn: str, to: str | None = None) -> int:
    """供 CLI 调用的入口，返回退出码。"""
    if not dsn:
        print("缺少 DSN。用 --dsn 或设置 SIYUE_DSN。")
        return 2
    try:
        conn = connect(dsn)
    except Exception as exc:
        print(f"连不上数据库：{exc}")
        return 2
    try:
        if command == "status":
            return cmd_status(conn)
        if command == "check":
            return cmd_check(conn)
        return cmd_up(conn, to)
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="统一库迁移器")
    ap.add_argument("command", choices=["status", "up", "check"])
    ap.add_argument("--dsn", default=os.environ.get("SIYUE_DSN", ""),
                    help="Postgres DSN，默认读环境变量 SIYUE_DSN")
    ap.add_argument("--to", default=None, help="up 时只跑到指定文件（含）")
    args = ap.parse_args(argv)
    return run(args.command, args.dsn, args.to)


if __name__ == "__main__":
    sys.exit(main())
