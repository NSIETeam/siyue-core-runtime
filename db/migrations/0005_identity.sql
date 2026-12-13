-- ============================================================
-- 0005_identity.sql｜身份映射
--
-- 打印站的会话由 5082 端口的目录服务签发，/api/me 返回的 id 是 UUID；
-- 而 public.teacher.id 是 bigint（siyue_admin / teacher01…）。两套 ID 不是一回事，
-- 直接拿 UUID 去比 bigint 会让 psycopg 抛 invalid input syntax for type bigint，
-- 每个请求 500。
--
-- 所以中间加一张映射表：
--   · 认不出的 staff 先落一行（teacher_id 为空），行为退化成「只读」而不是炸掉
--   · 管理员用 `siyue identity bind` 绑定到真实 teacher
--
-- 不做自动按名字匹配：目录里的名字（商洪亮）和 teacher.username（teacher01）
-- 对不上，猜错的代价是数据记到别人头上。
-- ============================================================
BEGIN;

CREATE TABLE IF NOT EXISTS core.identity (
    staff_id   TEXT PRIMARY KEY,                       -- /api/me 的 id（UUID）
    name       TEXT NOT NULL DEFAULT '',
    teacher_id BIGINT REFERENCES public.teacher(id) ON DELETE SET NULL,
    first_seen TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen  TIMESTAMPTZ NOT NULL DEFAULT now(),
    notes      TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_identity_teacher ON core.identity(teacher_id);
CREATE UNIQUE INDEX IF NOT EXISTS uniq_identity_teacher ON core.identity(teacher_id)
    WHERE teacher_id IS NOT NULL;   -- 一个 teacher 只绑一个 staff，避免一师两号记两笔账

COMMIT;
