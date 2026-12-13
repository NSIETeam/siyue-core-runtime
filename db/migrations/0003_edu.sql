-- ============================================================
-- 0003_edu.sql｜教研室业务
--
-- 之前教研室是「纯前端 + localStorage」，服务端只有批注与 llm-jobs.json。
-- 这里给它第一次真正的库：讲义、挑题任务、模型用量、草稿。
--
-- 讲义挂到 public.course / public.lesson 上吗？不强绑。
-- 教研室的「讲次」是教研发的讲次，和打印站的 course/lesson 未必同一套编排，
-- 所以用可空的 course_id/lesson_id 做软关联，另存 course_code 文本。
-- ============================================================
BEGIN;

-- ------------------------------------------------------------
-- 讲义
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS edu.lecture (
    id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    teacher_id   BIGINT REFERENCES public.teacher(id) ON DELETE SET NULL,
    course_id    BIGINT REFERENCES public.course(id) ON DELETE SET NULL,
    lesson_id    BIGINT REFERENCES public.lesson(id) ON DELETE SET NULL,
    course_code  TEXT NOT NULL DEFAULT '',
    lesson_no    INTEGER,
    version      INTEGER NOT NULL DEFAULT 1,
    title        TEXT NOT NULL DEFAULT '',
    subject      TEXT NOT NULL DEFAULT 'math',
    stage        TEXT NOT NULL DEFAULT '',
    status       TEXT NOT NULL DEFAULT 'draft',
    payload      JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT lecture_status_check CHECK (status IN ('draft','generated','edited','archived')),
    CONSTRAINT lecture_version_check CHECK (version > 0)
);
CREATE INDEX IF NOT EXISTS idx_lecture_teacher ON edu.lecture(teacher_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_lecture_course ON edu.lecture(course_code, lesson_no);
CREATE UNIQUE INDEX IF NOT EXISTS uniq_lecture_slot
    ON edu.lecture(teacher_id, course_code, lesson_no, version) WHERE course_code <> '';

-- ------------------------------------------------------------
-- 讲义选入的题
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS edu.lecture_item (
    lecture_id   UUID NOT NULL REFERENCES edu.lecture(id) ON DELETE CASCADE,
    seq          INTEGER NOT NULL,
    question_key TEXT REFERENCES bank.question(key) ON DELETE SET NULL,
    role         TEXT NOT NULL DEFAULT 'example',
    note         TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (lecture_id, seq),
    CONSTRAINT lecture_item_role_check CHECK (role IN ('example','practice','homework','warmup'))
);

-- ------------------------------------------------------------
-- 挑题任务：从 llm-jobs.json 升级成表，可查、可统计、可续跑
-- id 沿用原来的字符串（uuid hex），便于旧前端 localStorage 里的 id 仍能查到
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS edu.job (
    id          TEXT PRIMARY KEY,
    teacher_id  BIGINT REFERENCES public.teacher(id) ON DELETE SET NULL,
    kind        TEXT NOT NULL DEFAULT 'lecture_book',
    status      TEXT NOT NULL DEFAULT 'queued',
    payload     JSONB NOT NULL DEFAULT '{}'::jsonb,
    note        TEXT NOT NULL DEFAULT '',
    cancel      BOOLEAN NOT NULL DEFAULT false,
    cost        NUMERIC(12,6) NOT NULL DEFAULT 0,
    calls       INTEGER NOT NULL DEFAULT 0,
    total       INTEGER NOT NULL DEFAULT 0,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    started_at  TIMESTAMPTZ,
    finished_at TIMESTAMPTZ,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT job_status_check CHECK (status IN ('queued','running','done','stopped','cancelled','failed'))
);
CREATE INDEX IF NOT EXISTS idx_job_teacher ON edu.job(teacher_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_job_status ON edu.job(status, created_at);

CREATE TABLE IF NOT EXISTS edu.job_item (
    job_id     TEXT NOT NULL REFERENCES edu.job(id) ON DELETE CASCADE,
    seq        INTEGER NOT NULL,
    key        TEXT NOT NULL,               -- 讲次标识，如 L03
    title      TEXT NOT NULL DEFAULT '',
    status     TEXT NOT NULL DEFAULT 'pending',
    result     JSONB,
    cost       NUMERIC(12,6) NOT NULL DEFAULT 0,
    calls      INTEGER NOT NULL DEFAULT 0,
    note       TEXT NOT NULL DEFAULT '',
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (job_id, seq),
    CONSTRAINT job_item_status_check CHECK (status IN ('pending','running','ok','skip','failed'))
);

-- ------------------------------------------------------------
-- 模型用量：按「天 × 老师」聚合，取代每台机器各自的 sqlite 计数
-- 多机部署时这就是唯一的账本
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS edu.llm_usage (
    day        DATE NOT NULL,
    teacher_id BIGINT NOT NULL,
    calls      INTEGER NOT NULL DEFAULT 0,
    cost       NUMERIC(12,6) NOT NULL DEFAULT 0,
    denied     INTEGER NOT NULL DEFAULT 0,
    failed     INTEGER NOT NULL DEFAULT 0,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (day, teacher_id)
);

-- 明细流水，出问题时能回溯到具体哪一次调用
CREATE TABLE IF NOT EXISTS edu.llm_call (
    id         BIGSERIAL PRIMARY KEY,
    teacher_id BIGINT,
    task       TEXT NOT NULL DEFAULT '',
    model      TEXT NOT NULL DEFAULT '',
    ok         BOOLEAN NOT NULL DEFAULT true,
    cost       NUMERIC(12,6) NOT NULL DEFAULT 0,
    latency_ms INTEGER NOT NULL DEFAULT 0,
    note       TEXT NOT NULL DEFAULT '',
    at         TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_llm_call_at ON edu.llm_call(at DESC);

-- ------------------------------------------------------------
-- 草稿：原来落在 .annotations/drafts，改成按老师隔离的表
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS edu.draft (
    id         TEXT NOT NULL,
    teacher_id BIGINT REFERENCES public.teacher(id) ON DELETE CASCADE,
    rev        INTEGER NOT NULL DEFAULT 1,
    payload    JSONB NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (id, teacher_id)
);

COMMIT;
