-- ============================================================
-- 0004_diag.sql｜诊断站业务
--
-- 原来只有 paper 与 activity 两张表进库，学生档案 / 错题本 / 诊断历史
-- 全在浏览器 localStorage。这里把它们抬到服务端，并做两处结构化：
--   1. paper.pages（一个 jsonb）拆成 diag.paper_page（逐页一行）
--   2. paper.verdicts（一个 jsonb 数组）拆成 diag.paper_item（逐题一行）
-- 拆的理由：按知识点统计、错题回捞、%得分率 都要 SQL 能算，塞在 jsonb 里只能全表拉出来算。
-- ============================================================
BEGIN;

-- ------------------------------------------------------------
-- 学生档案：诊断站按老师建档案，不要求分班
-- 打印站的 public.student 必须挂在 klass 上，语义不同，所以另建表并用可空 FK 软关联
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS diag.profile (
    id         UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    teacher_id BIGINT NOT NULL REFERENCES public.teacher(id) ON DELETE CASCADE,
    student_id BIGINT REFERENCES public.student(id) ON DELETE SET NULL,
    name       TEXT NOT NULL,
    grade      TEXT NOT NULL DEFAULT '',
    subject    TEXT NOT NULL DEFAULT 'math',
    note       TEXT NOT NULL DEFAULT '',
    archived   BOOLEAN NOT NULL DEFAULT false,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT profile_name_check CHECK (length(btrim(name)) > 0)
);
CREATE INDEX IF NOT EXISTS idx_profile_teacher ON diag.profile(teacher_id, created_at DESC);
-- 同一老师下不重名（原前端的去重逻辑就是这个语义）
CREATE UNIQUE INDEX IF NOT EXISTS uniq_profile_name ON diag.profile(teacher_id, name) WHERE NOT archived;

-- ------------------------------------------------------------
-- 试卷诊断
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS diag.paper (
    id           TEXT PRIMARY KEY,
    teacher_id   BIGINT NOT NULL REFERENCES public.teacher(id) ON DELETE CASCADE,
    profile_id   UUID REFERENCES diag.profile(id) ON DELETE SET NULL,
    student_name TEXT NOT NULL DEFAULT '',
    title        TEXT NOT NULL DEFAULT '',
    subject      TEXT NOT NULL DEFAULT 'math',
    grade        TEXT NOT NULL DEFAULT '',
    status       TEXT NOT NULL DEFAULT 'draft',
    source       TEXT NOT NULL DEFAULT 'upload',
    score        NUMERIC(8,2),
    total        NUMERIC(8,2),
    note         TEXT NOT NULL DEFAULT '',
    report       JSONB,
    share_token  TEXT,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT paper_status_check CHECK (status IN ('draft','done','archived')),
    CONSTRAINT paper_score_check CHECK (total IS NULL OR total > 0)
);
CREATE INDEX IF NOT EXISTS idx_paper_teacher ON diag.paper(teacher_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_paper_profile ON diag.paper(profile_id, created_at DESC);
CREATE UNIQUE INDEX IF NOT EXISTS uniq_paper_share ON diag.paper(share_token) WHERE share_token IS NOT NULL;

-- ------------------------------------------------------------
-- 逐页：original 原卷 / student 学生作答 / answer 标准答案
-- 文件本身仍落磁盘（7MB 上限的图片不适合进库），这里只存路径与元信息
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS diag.paper_page (
    paper_id   TEXT NOT NULL REFERENCES diag.paper(id) ON DELETE CASCADE,
    role       TEXT NOT NULL,
    seq        INTEGER NOT NULL,
    file       TEXT NOT NULL,
    mime       TEXT NOT NULL DEFAULT '',
    bytes      BIGINT NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (paper_id, role, seq),
    CONSTRAINT paper_page_role_check CHECK (role IN ('original','student','answer'))
);

-- ------------------------------------------------------------
-- 逐题：verdict 决定得分率与薄弱点，必须能聚合
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS diag.paper_item (
    id         BIGSERIAL PRIMARY KEY,
    paper_id   TEXT NOT NULL REFERENCES diag.paper(id) ON DELETE CASCADE,
    seq        INTEGER NOT NULL,
    item_no    TEXT NOT NULL DEFAULT '',
    verdict    TEXT NOT NULL DEFAULT 'wrong',
    qtype      TEXT NOT NULL DEFAULT '',
    full_score NUMERIC(8,2) NOT NULL DEFAULT 0,   -- 不能叫 full：FULL 是 SQL 保留字
    score      NUMERIC(8,2) NOT NULL DEFAULT 0,
    topic_key  TEXT REFERENCES bank.topic(key) ON DELETE SET NULL,
    cause      TEXT NOT NULL DEFAULT '',
    note       TEXT NOT NULL DEFAULT '',
    ai_assisted BOOLEAN NOT NULL DEFAULT false,
    CONSTRAINT paper_item_verdict_check CHECK (verdict IN ('correct','half','wrong','blank')),
    CONSTRAINT paper_item_seq_unique UNIQUE (paper_id, seq)
);
CREATE INDEX IF NOT EXISTS idx_paper_item_topic ON diag.paper_item(topic_key);

-- ------------------------------------------------------------
-- 错题本：原来在 localStorage，现在服务端可跨设备
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS diag.wrong_item (
    id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    teacher_id   BIGINT NOT NULL REFERENCES public.teacher(id) ON DELETE CASCADE,
    profile_id   UUID REFERENCES diag.profile(id) ON DELETE SET NULL,
    paper_id     TEXT REFERENCES diag.paper(id) ON DELETE SET NULL,
    question_key TEXT REFERENCES bank.question(key) ON DELETE SET NULL,
    topic_key    TEXT REFERENCES bank.topic(key) ON DELETE SET NULL,
    stem         TEXT NOT NULL DEFAULT '',
    answer       TEXT NOT NULL DEFAULT '',
    given        TEXT NOT NULL DEFAULT '',
    source       TEXT NOT NULL DEFAULT '',
    state        TEXT NOT NULL DEFAULT 'new',
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    reviewed_at  TIMESTAMPTZ,
    CONSTRAINT wrong_state_check CHECK (state IN ('new','reviewing','mastered'))
);
CREATE INDEX IF NOT EXISTS idx_wrong_teacher ON diag.wrong_item(teacher_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_wrong_profile ON diag.wrong_item(profile_id, state);

-- ------------------------------------------------------------
-- 打印题 ↔ 题库题：打印站的 question 是试卷裁切记录，不是题库题
-- 需要「这道打印题对应哪道题库题」时走这张关联表，不改 public
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS diag.print_link (
    print_question_id BIGINT NOT NULL REFERENCES public.question(id) ON DELETE CASCADE,
    bank_question_key TEXT NOT NULL REFERENCES bank.question(key) ON DELETE CASCADE,
    confidence        NUMERIC(4,3),
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (print_question_id, bank_question_key)
);

COMMIT;
