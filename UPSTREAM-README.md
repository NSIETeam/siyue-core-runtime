# siyue-core · 三系统统一后端

诊断站、错题打印站、教研室，共用**一个 PostgreSQL 库、一套 HTTP 接口、一个 CLI**。

```
                    ┌──────────────────────────────────────────┐
  诊断站（静态站） ──┤                                          │
  教研室（静态站） ──┤  siyue-core  :8310   /api/*           ├──► siyue_prod (PostgreSQL 16)
  外部集成 / CLI  ──┤  统一封套 · 游标分页 · 幂等 · 密钥        │      public  ← 打印站原有 29 表（不动）
                    └──────────────────────────────────────────┘      core    ← 共享：事件/批注/密钥/文档
                                  │                                   bank    ← 知识点 4068 · 先修 6429 · 题 25079
                                  │ 身份校验                          edu     ← 讲义/任务/模型用量
                    ┌─────────────▼────────────┐                     diag    ← 档案/试卷/逐题/错题
                    │ 打印站 :5082 /api/me     │
                    │ 打印站 :8300 FastAPI     │
                    └──────────────────────────┘
```

## 为什么是这样

三个系统原来的存储是三种情况，不能一把梭：

| 系统 | 原来 | 现在 |
|---|---|---|
| 错题打印站 | FastAPI + PostgreSQL，29 张表，有真实业务数据 | **原样保留**在 `public`，一行没改 |
| 诊断站 | WSGI + SQLite，只有 `paper` / `activity` 进库，学生档案与错题本在浏览器 localStorage | 业务表迁入 `diag`，事件并入 `core.event` |
| 教研室 | 纯前端，数据全在 localStorage | 首次拥有服务端库：`edu` |

关键决策与理由写在 [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)，包括
「为什么不用 MySQL」「为什么不合并 public.question 和题库」「身份 ID 为什么对不上」。

## 快速开始（本机）

```bash
# 1. 起一个本地 Postgres（本仓自带编译好的运行时）
./.runtime/pg/dist/bin/pg_ctl -D .runtime/pg/data \
  -o "-p 55432 -k $PWD/.runtime/pg/run -c listen_addresses=127.0.0.1" -l .runtime/pg/pg.log start

# 2. 建库 + 灌入打印站表结构（开发库，与生产隔离）
createdb -h 127.0.0.1 -p 55432 -U postgres siyue_unify_dev
psql -h 127.0.0.1 -p 55432 -U postgres -d siyue_unify_dev -f docs/ref/siyue_prod-schema.sql

# 3. 迁移 + 导入真实数据
export SIYUE_DSN=postgresql://postgres@127.0.0.1:55432/siyue_unify_dev
./.venv/bin/siyue db up
./.venv/bin/siyue import all

# 4. 起服务（开发模式放行固定老师，正式环境不要开）
SIYUE_DEV=1 SIYUE_DEV_TEACHER=1 ./.venv/bin/siyue serve

# 5. 看数据和自检
./.venv/bin/siyue doctor
```

## CLI

运维类直连数据库，数据类走 HTTP —— 边界是刻意的：迁移、批量导入、身份绑定不该开放成接口。

```bash
# 运维
siyue serve [--host --port]          # 起接口服务
siyue db status|up|check [--to]      # 迁移
siyue import all|topics|prereqs|questions|realbank|sqlite
siyue identity list|bind --staff <uuid> --teacher <id>
siyue export --out backup/           # 全量 JSONL
siyue doctor                         # 上线前自检

# 数据（需要 --token，或 export SIYUE_TOKEN=sk_...）
siyue meta
siyue topics list --subject math --grade 1
siyue topics show cnm_p010
siyue topics prereqs cnm_p010 --depth 3       # 先修回溯（诊断根因就用这个）
siyue questions list --topic cnm_p010 --kind knowledge
siyue search 三角形 --stage 高中
siyue profiles list|add|show|archive
siyue papers list|show
siyue wrongs list|add
siyue lectures list|show
siyue jobs list|show|cancel
siyue events --system diag            # 操作记录
siyue keys create --name ci --scope read --scope write
siyue stats --days 7

# 全局：--dsn / --api / --token / --json / --csv，写在命令前后都行
siyue topics list --subject chinese --json
```

退出码：`0` 成功 · `2` 用法错 · `3` 无权限 · `4` 对象不存在 · `5` 服务端错误 · `6` 连不上。

## 接口

- 人读：[`docs/API.md`](docs/API.md)
- 机读：`GET /openapi.json`（OpenAPI 3.1，27+ 接口）

约定：`{"data":…,"meta":…,"request_id":…}` / `{"error":{code,message},"request_id":…}`，
游标分页 `?limit=&cursor=`，写请求可带 `Idempotency-Key`。

## 前端接入

`web/siyue-client.js` 把 localStorage 换成服务端文档接口，**现有前端代码一行不用改**：

```html
<script>window.SIYUE_API = {base: '/api'};</script>
<script src="/assets/siyue-client.js"></script>
<script>
  const store = await SiyueApi.localStorage('diagnostics:students', {mirror: true});
  store.getItem('list');        // 同步读
  store.setItem('list', []);    // 同步写缓存，后台落库
</script>
```

诊断站已在 `assets/platform.js` 加好开关（默认关闭）：页面设置
`window.SiyueBackend = 'api'` 才启用，启用后 localStorage 仍然照写，
后端不可用时自动退回本地。详见 [`docs/FRONTEND.md`](docs/FRONTEND.md)。

## 目录

| 路径 | 内容 |
|---|---|
| `db/migrations/` | 6 个迁移：core / bank / edu / diag / identity / document |
| `src/siyue/` | `wsgi.py` 路由与封套 · `api.py` 全部接口 · `db.py` 连接池 · `auth.py` 三种身份 · `migrate.py` · `ingest.py` · `cli.py` |
| `web/siyue-client.js` | 前端适配层（零构建） |
| `tests/` | 27 个单测 + 浏览器端到端 |
| `docs/` | 架构、接口、部署、前端接入、生产库结构参考 |

## 测试

```bash
cd tests && ../.venv/bin/python -m unittest test_openapi test_api test_ingest
python3 tests/browser_adapter.py        # 需要 Playwright（用系统 python3）
```

测试连真库，不 mock。本仓最容易错的恰恰是 SQL 与约束，mock 掉数据库等于跳过最该测的部分。

## 许可

代码 MIT。题库与知识图谱数据的著作权归原始数据集作者，随数据的许可信息记录在
`bank.source` 表里，导出时一并带走。
