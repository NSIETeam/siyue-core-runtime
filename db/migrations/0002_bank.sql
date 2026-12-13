-- ============================================================
-- 0002_bank.sql｜内容资产：知识点图谱 + 题库
--
-- 三站共用，但**概念要分清**：public.question 是打印站的「试卷切题」
-- （PDF 页码、裁切区域、打印模板），不是题目本身。两者靠 diag.print_link 关联，
-- 不做合并——合并了既丢打印语义，也污染题库。
-- ============================================================
BEGIN;

-- ------------------------------------------------------------
-- 数据来源：许可与署名必须跟着数据走（诊断题库 CC BY-NC 4.0 的要求）
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS bank.source (
    key         TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    kind        TEXT NOT NULL DEFAULT 'bank',
    license     TEXT NOT NULL DEFAULT '',
    url         TEXT NOT NULL DEFAULT '',
    note        TEXT NOT NULL DEFAULT '',
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT source_kind_check CHECK (kind IN ('bank','graph','manual'))
);

-- ------------------------------------------------------------
-- 知识点：主键沿用原系统的 id（cnm_p001），不要另造 BIGSERIAL——
-- 题库、先修、前端链接全都按这个字符串引用，换 ID 等于全链路重写
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS bank.topic (
    key               TEXT PRIMARY KEY,
    name              TEXT NOT NULL,
    subject           TEXT NOT NULL DEFAULT 'math',
    stage             TEXT NOT NULL DEFAULT '',
    grade             SMALLINT,
    semester          TEXT NOT NULL DEFAULT '',
    chapter           TEXT NOT NULL DEFAULT '',
    domain            TEXT NOT NULL DEFAULT '',
    kind              TEXT NOT NULL DEFAULT '',
    description       TEXT NOT NULL DEFAULT '',
    root_reason       TEXT NOT NULL DEFAULT '',
    mastery_criteria  JSONB NOT NULL DEFAULT '[]'::jsonb,
    diagnostic        JSONB,
    standards         JSONB NOT NULL DEFAULT '[]'::jsonb,
    external          BOOLEAN NOT NULL DEFAULT false,
    source_key        TEXT REFERENCES bank.source(key) ON DELETE SET NULL,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_topic_stage ON bank.topic(subject, stage, grade);
CREATE INDEX IF NOT EXISTS idx_topic_domain ON bank.topic(subject, domain);
CREATE INDEX IF NOT EXISTS idx_topic_name ON bank.topic(name);

-- ------------------------------------------------------------
-- 先修关系：hard = 必须掌握，soft = 有帮助。诊断回溯只跟 hard 才不会被稀释
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS bank.topic_prereq (
    topic_key  TEXT NOT NULL REFERENCES bank.topic(key) ON DELETE CASCADE,
    prereq_key TEXT NOT NULL REFERENCES bank.topic(key) ON DELETE CASCADE,
    strength   TEXT NOT NULL DEFAULT 'hard',
    reason     TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (topic_key, prereq_key),
    CONSTRAINT prereq_strength_check CHECK (strength IN ('hard','soft')),
    CONSTRAINT prereq_no_self CHECK (topic_key <> prereq_key)
);
CREATE INDEX IF NOT EXISTS idx_prereq_reverse ON bank.topic_prereq(prereq_key);

-- ------------------------------------------------------------
-- 题目：一张表装三种来源
--   kind=knowledge   诊断题库（结构化答案，可自动判分）
--   kind=competition 竞赛题（TAL-SCQ5K，选项 + 解析 + 答案）
--   kind=workbook    公开习题（CMATH 应用题）
-- 差异全进 meta，公共字段保持可比
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS bank.question (
    key         TEXT PRIMARY KEY,
    source_key  TEXT REFERENCES bank.source(key) ON DELETE SET NULL,
    kind        TEXT NOT NULL DEFAULT 'knowledge',
    subject     TEXT NOT NULL DEFAULT 'math',
    stage       TEXT NOT NULL DEFAULT '',
    grade       TEXT NOT NULL DEFAULT '',
    year        SMALLINT,
    contest     TEXT NOT NULL DEFAULT '',
    domain      TEXT NOT NULL DEFAULT '',
    lang        TEXT NOT NULL DEFAULT 'zh',
    difficulty  TEXT NOT NULL DEFAULT '',
    qtype       TEXT NOT NULL DEFAULT '',
    stem        TEXT NOT NULL,
    options     JSONB NOT NULL DEFAULT '[]'::jsonb,
    answer      TEXT NOT NULL DEFAULT '',
    solution    TEXT NOT NULL DEFAULT '',
    verify      TEXT NOT NULL DEFAULT '',
    topic_key   TEXT REFERENCES bank.topic(key) ON DELETE SET NULL,
    meta        JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT question_kind_check CHECK (kind IN ('knowledge','competition','workbook')),
    CONSTRAINT question_stem_check CHECK (length(btrim(stem)) > 0)
);
CREATE INDEX IF NOT EXISTS idx_question_topic ON bank.question(topic_key);
CREATE INDEX IF NOT EXISTS idx_question_filter ON bank.question(subject, stage, difficulty);
CREATE INDEX IF NOT EXISTS idx_question_source ON bank.question(source_key);

-- ------------------------------------------------------------
-- 一题多点：竞赛题的「知识点链末级」只是链尾，整条链要留下来
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS bank.question_topic (
    question_key TEXT NOT NULL REFERENCES bank.question(key) ON DELETE CASCADE,
    topic_key    TEXT NOT NULL REFERENCES bank.topic(key) ON DELETE CASCADE,
    role         TEXT NOT NULL DEFAULT 'primary',
    position     INTEGER,
    PRIMARY KEY (question_key, topic_key),
    CONSTRAINT question_topic_role_check CHECK (role IN ('primary','chain'))
);
CREATE INDEX IF NOT EXISTS idx_question_topic_topic ON bank.question_topic(topic_key);

COMMIT;
