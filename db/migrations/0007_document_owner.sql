-- ============================================================
-- 0007_document_owner.sql｜文档归属从「老师」放宽到「身份」
--
-- 为什么要改：core.document 原先强制 teacher_id 非空，等于要求每个使用者都在
-- public.teacher 里有一行。而真实人口在 siyue_miniapp：389 个可登录老师里，
-- 打印站只建了 16 个账号，剩下 369 人登录统一后端只能拿到 teacher_id=NULL，
-- 被 require_teacher 拦住——「能读不能存」。
--
-- 做法：不要为了存一块 JSON 就给打印站造 369 个账号（那会污染打印站的花名册，
-- 而且随机密码谁也登不上）。改成按「身份」归属：
--   · 绑定了老师 → owner = 't:<teacher_id>'（与旧行为完全一致）
--   · 未绑定 staff → owner = 's:<staff_id>'
-- teacher_id 保留为可空列，只用于统计与追溯；权限一律看 owner。
-- ============================================================
BEGIN;

ALTER TABLE core.document ADD COLUMN IF NOT EXISTS owner TEXT;

-- 存量回填：原来每条都属于某个老师
UPDATE core.document SET owner = 't:' || teacher_id WHERE owner IS NULL;

ALTER TABLE core.document ALTER COLUMN owner SET NOT NULL;

-- 主键从 (teacher_id, namespace, key) 换成 (owner, namespace, key)
DO $$
DECLARE pk_name TEXT;
BEGIN
    SELECT conname INTO pk_name
    FROM pg_constraint
    WHERE conrelid = 'core.document'::regclass AND contype = 'p';
    IF pk_name IS NOT NULL THEN
        EXECUTE format('ALTER TABLE core.document DROP CONSTRAINT %I', pk_name);
    END IF;
END $$;

ALTER TABLE core.document ALTER COLUMN teacher_id DROP NOT NULL;
ALTER TABLE core.document ADD PRIMARY KEY (owner, namespace, key);

-- 旧索引按 teacher_id 建的，换成 owner
DROP INDEX IF EXISTS core.idx_document_updated;
CREATE INDEX IF NOT EXISTS idx_document_owner_updated ON core.document(owner, updated_at DESC);

COMMENT ON COLUMN core.document.owner IS
    '数据归属：t:<teacher_id> 已绑定老师；s:<staff_id> 未绑定的 staff。权限只看这一列。';
COMMENT ON COLUMN core.document.teacher_id IS
    '可空，仅用于统计与追溯；不参与权限判断。';

COMMIT;
