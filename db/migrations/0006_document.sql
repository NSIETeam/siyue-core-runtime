-- ============================================================
-- 0006_document.sql｜前端非结构化数据的过渡层
--
-- 现实：诊断站与教研室的业务数据是按 key 存的 JSON 块（localStorage 命名空间），
-- 一次性全部拆成类型化表要改十几个前端模块，风险高、周期长。
--
-- 所以分两步走：
--   1. 先让这些 JSON 块搬到服务端（core.document），前端只换存储实现，逻辑不动；
--   2. 其中真正需要 SQL 统计的部分（学生、试卷、错题、讲义、事件）已经有类型化表，
--      前端逐步改调 /v1/profiles 等接口。
--
-- core.document 不是垃圾桶：它按 (老师, 命名空间, key) 隔离，带 rev 做乐观并发，
-- 并且要求每个 namespace 在 docs 里登记用途，避免变成第二个无人敢动的 localStorage。
-- ============================================================
BEGIN;

CREATE TABLE IF NOT EXISTS core.document (
    teacher_id BIGINT NOT NULL REFERENCES public.teacher(id) ON DELETE CASCADE,
    namespace  TEXT NOT NULL,
    key        TEXT NOT NULL,
    rev        INTEGER NOT NULL DEFAULT 1,
    payload    JSONB NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (teacher_id, namespace, key),
    CONSTRAINT document_rev_check CHECK (rev > 0)
);
CREATE INDEX IF NOT EXISTS idx_document_updated ON core.document(teacher_id, updated_at DESC);

COMMENT ON TABLE core.document IS
    '过渡层：承接前端尚未类型化的 JSON 块。需要按字段统计的数据请用 diag/edu 下的表。';

COMMIT;
