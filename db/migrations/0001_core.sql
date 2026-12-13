-- ============================================================
-- 0001_core.sql｜统一库的共享基座
--
-- 背景：错题打印站已经在 siyue_prod 的 public 里落了 29 张表
-- （teacher/student/klass/course/lesson/question/print_* …）。
-- 诊断站与教研室此前没有服务端库，业务数据全在浏览器 localStorage。
--
-- 这一层不搬任何一个既有表，而是新增四个 schema：core / bank / edu / diag。
-- public 属于打印站，本仓只读、只做外键引用，绝不 ALTER。
-- ============================================================
BEGIN;

CREATE SCHEMA IF NOT EXISTS core;
CREATE SCHEMA IF NOT EXISTS bank;
CREATE SCHEMA IF NOT EXISTS edu;
CREATE SCHEMA IF NOT EXISTS diag;

COMMENT ON SCHEMA core IS '跨系统共享：密钥、幂等、事件、批注';
COMMENT ON SCHEMA bank IS '内容资产：知识点图谱与题库（三站共用）';
COMMENT ON SCHEMA edu  IS '教研室业务：讲义、挑题任务、模型用量';
COMMENT ON SCHEMA diag IS '诊断站业务：学生档案、试卷诊断、错题本';

-- ------------------------------------------------------------
-- 迁移记录
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS core.schema_migration (
    version    TEXT PRIMARY KEY,
    checksum   TEXT NOT NULL,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ------------------------------------------------------------
-- 对外密钥：CLI 与外部集成都走这里，不共用打印站的教师密码
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS core.api_key (
    id           BIGSERIAL PRIMARY KEY,
    name         TEXT NOT NULL,
    prefix       TEXT NOT NULL,                  -- 明文前 8 位，便于人在日志里认
    key_hash     TEXT NOT NULL UNIQUE,           -- sha256(完整密钥)
    scopes       TEXT[] NOT NULL DEFAULT '{read}',
    teacher_id   BIGINT REFERENCES public.teacher(id) ON DELETE SET NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_used_at TIMESTAMPTZ,
    revoked_at   TIMESTAMPTZ,
    CONSTRAINT api_key_scopes_check CHECK (scopes <@ ARRAY['read','write','admin']::text[])
);
CREATE INDEX IF NOT EXISTS idx_api_key_teacher ON core.api_key(teacher_id) WHERE revoked_at IS NULL;

-- ------------------------------------------------------------
-- 幂等：外部调用带 Idempotency-Key 时，重放返回首次结果
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS core.idempotency (
    key         TEXT PRIMARY KEY,
    method      TEXT NOT NULL,
    path        TEXT NOT NULL,
    status      INT NOT NULL,
    body        JSONB,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_idempotency_created ON core.idempotency(created_at DESC);

-- ------------------------------------------------------------
-- 统一操作记录：吸收诊断站的 activity 表与教研室的 exports 记录
-- system + event_key 唯一，保证客户端重试不重复计数
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS core.event (
    id         BIGSERIAL PRIMARY KEY,
    system     TEXT NOT NULL,
    teacher_id BIGINT REFERENCES public.teacher(id) ON DELETE SET NULL,
    actor_name TEXT NOT NULL DEFAULT '',
    event_key  TEXT NOT NULL,
    action     TEXT NOT NULL,
    subject    TEXT NOT NULL DEFAULT '',
    quantity   INT,
    at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    meta       JSONB NOT NULL DEFAULT '{}'::jsonb,
    CONSTRAINT event_system_check CHECK (system IN ('diag','edu','print')),
    CONSTRAINT event_key_unique UNIQUE (system, event_key)
);
CREATE INDEX IF NOT EXISTS idx_event_teacher_at ON core.event(teacher_id, at DESC);
CREATE INDEX IF NOT EXISTS idx_event_at ON core.event(at DESC);
CREATE INDEX IF NOT EXISTS idx_event_action ON core.event(action, at DESC);

-- ------------------------------------------------------------
-- 统一批注：诊断站与教研室的评审意见本来就是同一件事
-- ext_id 是原系统里的 id，回灌时用来对齐
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS core.annotation (
    id         BIGSERIAL PRIMARY KEY,
    system     TEXT NOT NULL,
    ext_id     TEXT,
    teacher_id BIGINT REFERENCES public.teacher(id) ON DELETE SET NULL,
    page       TEXT NOT NULL,
    tag        TEXT NOT NULL DEFAULT '',
    body       TEXT NOT NULL DEFAULT '',
    status     TEXT NOT NULL DEFAULT 'open',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT annotation_system_check CHECK (system IN ('diag','edu')),
    CONSTRAINT annotation_status_check CHECK (status IN ('open','done','wontfix'))
);
CREATE UNIQUE INDEX IF NOT EXISTS uniq_annotation_ext ON core.annotation(system, ext_id) WHERE ext_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_annotation_page ON core.annotation(system, page, created_at DESC);

-- ------------------------------------------------------------
-- 统一改字：页面上直接改文案，按 (system,page,selector) 唯一
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS core.override (
    id         BIGSERIAL PRIMARY KEY,
    system     TEXT NOT NULL,
    page       TEXT NOT NULL,
    selector   TEXT NOT NULL,
    text       TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT override_system_check CHECK (system IN ('diag','edu')),
    CONSTRAINT override_unique UNIQUE (system, page, selector)
);

COMMIT;
