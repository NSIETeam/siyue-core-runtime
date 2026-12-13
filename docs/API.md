# 标准数据接口

机器可读版本：`GET /openapi.json`（OpenAPI 3.1）。
本文与它由同一份路由表生成，测试 `test_openapi.test_every_operation_documented`
保证两者不漂移。

## 1. 身份

三种来源，任选其一：

| 方式 | 请求头 | 用途 |
|---|---|---|
| 打印站会话 | `Authorization: Bearer <session>` | 浏览器（诊断站/教研室同源，已有 cookie/token） |
| 对外密钥 | `Authorization: Bearer sk_...` 或 `X-API-Key: sk_...` | CLI、外部集成 |
| 开发身份 | 无（`SIYUE_DEV=1` 时放行） | 仅本机调试，正式环境必须关闭 |

权限三档：`read` < `write` < `admin`。密钥默认只有 `read`，签发时显式给。

```bash
siyue keys create --name ci --scope read --scope write
# 输出里的 sk_... 只显示这一次，库里只有 sha256
export SIYUE_TOKEN='sk_...'
```

**写操作还要求密钥/会话绑定到具体老师**。系统级密钥（没有 `teacher_id`）只能读——
业务数据必须能追溯到人。

## 2. 封套

成功：

```json
{"data": {...}, "meta": {"limit": 20, "has_more": true, "next_cursor": "…"}, "request_id": "a1b2c3"}
```

失败：

```json
{"error": {"code": "unprocessable", "message": "缺少字段 name", "details": {"field": "name"}},
 "request_id": "a1b2c3"}
```

错误码固定枚举，**按 `code` 判类型，不要按文案**：

| HTTP | code | 含义 |
|---|---|---|
| 400 | `bad_request` | JSON 不合法、参数类型错 |
| 401 | `unauthorized` / `auth_unavailable` | 未登录 / 身份服务不可达 |
| 403 | `forbidden` | 权限不足、或密钥未绑定老师、或访问他人数据 |
| 404 | `not_found` | 对象或接口不存在 |
| 405 | `method_not_allowed` | 方法不对（响应头带 `Allow`） |
| 409 | `conflict` | 重名、版本冲突、幂等键复用 |
| 413 | `too_large` | 请求体超过 256KB |
| 422 | `unprocessable` | 字段缺失或取值非法，`details.field` 指出哪个 |
| 500 | `internal` | 服务内部错误，把 `request_id` 报给维护者 |
| 503 | `unavailable` | 数据库连接池满 / 上游不可用 |

`request_id` 每个响应都有，也会回显请求头里的 `X-Request-Id`。

## 3. 分页

```
GET /questions?limit=50&cursor=<上一页的 next_cursor>
```

- 游标不透明，只能原样回传
- 响应 `meta.has_more` 为真时才会有 `next_cursor`
- 用 keyset 而不是 OFFSET：数据变动时 OFFSET 会漏行和重行

## 4. 幂等

写请求带 `Idempotency-Key: <任意唯一串>`，重放返回**首次的结果**（含状态码）。
同一把钥匙用在不同的 `方法+路径` 上会返回 409。

```bash
curl -X POST https://host/api/profiles \
  -H "Authorization: Bearer $SIYUE_TOKEN" \
  -H "Idempotency-Key: 3f2a-1c" \
  -d '{"name":"王小明","grade":"七年级"}'
```

`POST /events` 另有一层：`(system, event_key)` 唯一，重复提交返回
`{"duplicate": true}` 与 200，不会多记一条。

## 5. 接口清单

| 方法 | 路径 | 说明 | 分组 | 权限 |
|---|---|---|---|---|
| `GET` | `/meta` | 服务自述与各表行数 | meta | read |
| `GET` | `/openapi.json` | 本文件 | meta | read |
| `GET` | `/stats/overview` | 近期概览 | meta | read |
| `GET` | `/topics` | 列出知识点 | bank | read |
| `GET` | `/topics/{key}` | 知识点详情（含先修与样题） | bank | read |
| `GET` | `/topics/{key}/prereqs` | 沿先修链回溯 | bank | read |
| `GET` | `/questions` | 列出题目 | bank | read |
| `POST` | `/questions/search` | 结构化检索（条件放 body） | bank | read |
| `GET` | `/questions/{key}` | 题目详情（含所属知识点链） | bank | read |
| `GET` | `/profiles` | 学生档案列表 | diag | read |
| `POST` | `/profiles` | 新建学生档案 | diag | write |
| `GET` | `/profiles/{pid}` | 档案详情（含近期试卷与错题数） | diag | read |
| `PATCH` | `/profiles/{pid}` | 改档案 | diag | write |
| `DELETE` | `/profiles/{pid}` | 归档档案（不物理删除） | diag | write |
| `GET` | `/papers` | 试卷诊断列表 | diag | read |
| `POST` | `/papers` | 新建试卷诊断 | diag | write |
| `GET` | `/papers/{pid}` | 试卷详情（逐页 + 逐题） | diag | read |
| `PATCH` | `/papers/{pid}` | 改试卷（含 report 与 share_token） | diag | write |
| `PUT` | `/papers/{pid}/items` | 整份覆盖逐题结果并重算总分 | diag | write |
| `GET` | `/wrongs` | 错题本 | diag | read |
| `POST` | `/wrongs` | 记一道错题 | diag | write |
| `PATCH` | `/wrongs/{wid}` | 改错题状态 | diag | write |
| `DELETE` | `/wrongs/{wid}` | 删除错题 | diag | write |
| `GET` | `/lectures` | 讲义列表 | edu | read |
| `POST` | `/lectures` | 新建讲义 | edu | write |
| `GET` | `/lectures/{lid}` | 讲义详情（含选入的题） | edu | read |
| `PUT` | `/lectures/{lid}/items` | 整份覆盖讲义选入的题 | edu | write |
| `GET` | `/jobs` | 后台任务列表 | edu | read |
| `GET` | `/jobs/{jid}` | 任务详情（逐讲状态） | edu | read |
| `POST` | `/jobs/{jid}/cancel` | 取消任务 | edu | write |
| `GET` | `/events` | 操作记录 | core | read |
| `POST` | `/events` | 记一条操作（按 event_key 幂等） | core | write |
| `GET` | `/annotations` | 批注列表 | core | read |
| `POST` | `/annotations` | 新增批注 | core | write |
| `PATCH` | `/annotations/{aid}` | 改批注 | core | write |
| `DELETE` | `/annotations/{aid}` | 删批注 | core | write |
| `GET` | `/documents` | 前端文档列表（过渡层） | core | read |
| `GET` | `/documents/{namespace}/{key}` | 读一个文档 | core | read |
| `PUT` | `/documents/{namespace}/{key}` | 写一个文档（带 rev 乐观并发） | core | write |
| `DELETE` | `/documents/{namespace}/{key}` | 删一个文档 | core | write |
| `GET` | `/keys` | 列出密钥 | core | admin |
| `POST` | `/keys` | 签发密钥（明文只返回一次） | core | admin |
| `DELETE` | `/keys/{kid}` | 撤销密钥 | core | admin |

## 6. 典型调用

### 诊断答错后回溯根因

```bash
curl "$BASE/topics/cnm_p010/prereqs?depth=3" -H "Authorization: Bearer $T"
```

```json
{"data": {"root": "cnm_p010", "depth": 3, "hard_only": true, "items": [
  {"key": "cnm_p006", "depth": 1, "name": "5以内的加法", "grade": 1, "stage": "小学", "strength": "hard"},
  {"key": "cnm_p001", "depth": 2, "name": "1到5各数的认识", "grade": 1, "stage": "小学", "strength": "hard"}]}}
```

只走 `hard` 边（默认）。`hard_only=false` 会把 `soft`（有帮助但非必需）也算进来，
路径会明显变长，诊断结论会被稀释——确认需要时再开。

### 交一份逐题结果

```bash
curl -X PUT "$BASE/papers/<id>/items" -H "Authorization: Bearer $T" \
  -H 'Content-Type: application/json' -d '{
    "items": [
      {"no":"1","verdict":"correct","full":5,"score":5,"type":"numeric"},
      {"no":"2","verdict":"wrong","full":5,"score":0,"topic":"cnm_p010","cause":"进位错"}
    ]}'
```

响应返回重算后的 `score` / `total`（本接口不接受手填总分，避免总分和明细打架）。
`verdict` 只能是 `correct` / `half` / `wrong` / `blank`。

### 按知识点找题

```bash
curl -X POST "$BASE/questions/search?limit=10" -H "Authorization: Bearer $T" \
  -d '{"topic":"cnm_p010","stage":"小学","q":"进位"}'
```

`%` 和 `_` 会被转义，不会被当成通配符。

### 前端文档同步

```bash
curl -X PUT "$BASE/documents/diagnostics:students/list" -H "Authorization: Bearer $T" \
  -d '{"payload":[{"id":"s1","name":"王小明"}],"rev":3}'
```

`rev` 与线上不一致返回 409，并在 `details.rev` 带回线上版本号。
不带 `rev` 视为「新增」；对已存在的键不带 `rev` 会直接覆盖——**并发写一定要带**。

归属按身份算，不要求先在打印站开账号：

| 身份 | `core.document.owner` | 说明 |
|---|---|---|
| 已绑定老师（`core.identity.teacher_id` 有值） | `t:<teacher_id>` | 与早期行为一致 |
| 未绑定 staff（小程序老师） | `s:<staff_id>` | 能存自己的数据，看不到别人的 |
| 未绑老师的系统密钥（`sk_`） | 无 | 403：密钥不该代表某个人存数据 |

`public.teacher` 只有 16 行（`siyue_admin` + `teacher01..15`），而真实可登录老师有 389 人，
所以「一律要求 teacher_id」等于让 369 人只能用不能存。需要让他们进入打印站花名册时，
再单独跑 `siyue identity bind`，不要为了存 JSON 批量造账号。

## 7. 速率与容量

- 请求体上限 256KB（`SIYUE_BODY_MAX`）；试卷图片不走本接口（走 `diag.paper_page.file` 指向磁盘）
- 单文档上限 200KB，超过请拆 key
- 单份试卷逐题上限 300 条
- 连接池默认 8（`SIYUE_CORE_POOL`），满了返回 503 而不是无限排队
