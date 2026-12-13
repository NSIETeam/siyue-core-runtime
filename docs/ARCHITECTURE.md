# 架构与决策记录

## 1. 起点：三个系统三种存储

摸下来的实际情况和「三套数据库」这个说法对不上：

| 系统 | 服务 | 存储 | 真实数据量 |
|---|---|---|---|
| 错题打印站 | `/opt/siyue` FastAPI :8300（uvicorn），会话由 :5082 的目录服务签发 | PostgreSQL `siyue_prod`，29 张表 | teacher 16 · student 48 · question 139 · print_job 14 · answer_record 184 |
| 诊断站 | `/opt/siyue-diagnostics` WSGI :5097 | SQLite `activity.sqlite3`（paper + activity） | paper 0 · activity 115 |
| 教研室 | `/opt/siyue-annotate` :8799 | 无库。批注 JSON + `llm-jobs.json` + `llm-usage.db` | 业务数据全在浏览器 localStorage |

所以真正要做的是：**把两套 localStorage 升级成服务端库，并把打印站作为身份与题库的上游接进来**。
不存在「把三个库合并」这件事——另两个根本没有库。

## 2. 为什么是 PostgreSQL 同库新 schema，不是 MySQL

- 打印站已经是 PG，29 张表里有真实业务数据。换 MySQL 等于把 29 张表 + 数据搬一遍、
  重写 `src/db/service.py`（399 行）和 4 个迁移，然后长期维护两套引擎。
- 服务器上的 MySQL 8 确实在跑，但业务数据是**零**：`siyue_keycloak_prod`、
  `siyue_migration_candidate_*` 这些全是身份服务与迁移测试库。
- 同库不同 schema 可以**外键直连** `public.teacher(id)` / `public.student(id)`，
  跨库就只能靠应用层维护一致性，那正是数据变脏的开始。

代价：`public` 是别人的表，本仓一行都不能改。所以所有新增关联都用
**可空外键 + 关联表**，不往 `public` 加列。

## 3. 四个 schema 的边界

```
public   打印站：teacher / student / klass / course / lesson / question / print_*   ← 只读引用
core     共享：api_key / idempotency / event / annotation / override / identity / document
bank     内容：topic / topic_prereq / question / question_topic / source
edu      教研室：lecture / lecture_item / job / job_item / llm_usage / llm_call / draft
diag     诊断站：profile / paper / paper_page / paper_item / wrong_item / print_link
```

### 为什么不合并 `public.question` 和题库

两者根本不是一回事：

- `public.question` 是**试卷切题记录**：`source_document_id` / `page_idx` / `occurrence` /
  `content_height_pt` / `override_template`。它回答「这道题在 PDF 第几页、裁多高、用单栏还是双栏打印」。
- 题库的题是**内容本身**：题干、选项、答案、解析、所属知识点。

合并的结果是：要么题库被塞进一堆打印字段，要么打印被逼着维护一套无关的题目正文。
折中做法是 `diag.print_link(print_question_id, bank_question_key, confidence)`——
需要「这道打印题对应哪道题库题」时走它，两边各自干净。

### 题目分三类，一张表装下

| kind | 来源 | 特征 |
|---|---|---|
| `knowledge` | 诊断题库 16419 道 | 结构化答案，可自动判分 |
| `competition` | TAL-SCQ5K / CMATH 8660 道 | 选项 + 解析，答案多为选项字母 |
| `workbook` | 预留 | 公开习题 |

公共字段（学段、年级、难度、题干、答案、解析）保持可比，来源特有的东西进 `meta`。

## 4. 身份：两套 ID 对不上，这是最隐蔽的坑

- `/api/me`（:5082）返回的 `id` 是 **UUID**（目录服务的 staff id）
- `public.teacher.id` 是 **bigint**，`username` 是 `siyue_admin` / `teacher01`
- 两边没有任何字段能对上，目录里的名字是「商洪亮」，teacher 表里是 `teacher01`

直接拿 UUID 去比 bigint，psycopg 会抛 `invalid input syntax for type bigint`，
**每个请求 500**。这不是理论风险，是本仓第一版真实踩到的。

解法：`core.identity(staff_id, name, teacher_id)`。
- 认不出的 staff 先落一行，`teacher_id` 为空 → 该账号**只读**
- 管理员 `siyue identity bind --staff <uuid> --teacher <id>` 绑定
- 不做按名字自动匹配：猜错就是把 A 老师的数据记到 B 头上

一个 teacher 只能绑一个 staff（唯一索引），否则一师两号会记两笔账。

## 5. 事件与批注：本来就是一回事

诊断站的 `activity` 表和教研室的 `exports` 记录结构几乎一样，
诊断站的批注和教研室的批注更是同一种东西。所以合成两张表，用 `system` 区分：

- `core.event(system, teacher_id, event_key, action, subject, quantity, at, meta)`，
  `(system, event_key)` 唯一 —— 客户端重试不会重复计数
- `core.annotation(system, page, tag, body, status)`，`(system, ext_id)` 部分唯一 —— 回灌时能对齐

## 6. 文档层：承认现实，但不让它变成第二个 localStorage

前端的数据是「按 key 存的 JSON 块」。一次性全部拆成类型化表要改十几个前端模块，
风险高、周期长，而且会挡住上线。

所以分两步：

1. `core.document(teacher_id, namespace, key, rev, payload)` 先让这些块搬到服务端，
   前端只换存储实现，逻辑不动。带 `rev` 做乐观并发，两个标签页同时改会 409 而不是静默覆盖。
2. 真正需要 SQL 统计的部分（学生、试卷、逐题、错题、讲义、事件）已经有类型化表，
   前端逐步改调 `/profiles`、`/papers/{id}/items` 等接口。

**这是过渡层，不是终点。** 判断标准很简单：如果某个字段需要 `WHERE` 或 `GROUP BY`，
它就不该留在 `core.document` 里。

## 7. 接口设计

- 统一封套：成功 `{data, meta, request_id}`，失败 `{error:{code,message,details}, request_id}`
- 错误码固定枚举，CLI 与外部集成靠 `code` 判类型，不靠文案
- 游标分页（keyset），不用 OFFSET：数据变动时 OFFSET 会漏行和重行
- `Idempotency-Key`：写请求重放返回首次结果，存在 `core.idempotency`
- OpenAPI 3.1 由路由表生成 + 元信息表补充，**测试保证文档与代码不漂移**：
  `openapi.build()` 发现「文档有、代码无」直接抛异常

## 8. 刻意不做的事

| 没做 | 为什么 |
|---|---|
| 合并 `public` 的表 | 打印站有真实数据且在跑，改别人的表是找死 |
| 自动按名字绑身份 | 名字对不上，猜错就记错账 |
| 把试卷图片存进库 | 单页 6MB、单卷 18 页，塞进 jsonb 会让备份和查询一起变慢 |
| 多租户 / 机构隔离 | 现在是一个校区，过早抽象只会加复杂度。真要加，`teacher_id` 换成 `org_id` 即可 |
| 物化视图 / 缓存层 | 25k 题全表扫 < 10ms，加缓存只会多一个不一致的来源 |

## 9. 已知边界

- **单机**。多机部署时 `core.idempotency`、限流计数需要换 Redis，作业队列同理。
- **磁盘**：生产机 `/` 已用 98%（剩 3.7G）。迁移前请确认备份空间，
  本仓导出的 JSONL 约 60MB（题库 + 事件）。
- 搜索引擎是 `ILIKE`。中文没有分词，匹配的是子串而非词。
  题量上到百万级再考虑 `pg_trgm` 或外部索引。
