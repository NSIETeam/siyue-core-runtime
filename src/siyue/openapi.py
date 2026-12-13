"""OpenAPI 3.1 文档。

不手写整份 JSON：路径从路由表生成，元信息用下表补充。
手写的文档一定会和代码漂移，而漂移的文档比没有文档更坏——
调用方照着写，然后在线上发现字段不存在。
测试 test_openapi.py 断言：路由表里每个接口都出现在文档里，反之亦然。
"""
from __future__ import annotations

from typing import Any

VERSION = "1.0.0"
TITLE = "思跃统一数据接口"
DESCRIPTION = """诊断站、错题打印站、教研室共用一套库与一套接口。

- 身份：打印站会话（Bearer）或对外密钥（`sk_...`）
- 分页：`?limit=&cursor=`，游标不透明，只能原样回传
- 幂等：写请求带 `Idempotency-Key`，重复提交返回首次结果
- 错误：`{"error":{"code","message"},"request_id"}`，报障时带上 request_id
"""

TAGS = [
    {"name": "meta", "description": "服务自述与统计"},
    {"name": "bank", "description": "知识点与题库（三站共用）"},
    {"name": "diag", "description": "诊断站：学生档案、试卷、错题"},
    {"name": "edu", "description": "教研室：讲义、任务"},
    {"name": "core", "description": "事件、批注、密钥"},
]

# 逐接口的说明。key = (方法, 路由模板)
OPS: dict[tuple[str, str], dict[str, Any]] = {
    ("GET", "/meta"): {
        "tag": "meta", "summary": "服务自述与各表行数",
        "desc": "用来确认「连的是哪个库、迁移到第几版、当前身份是谁」。"},
    ("GET", "/openapi.json"): {
        "tag": "meta", "summary": "本文件", "public": True},
    ("GET", "/stats/overview"): {
        "tag": "meta", "summary": "近期概览",
        "params": [("days", "integer", "统计天数，1–90，默认 7")]},

    ("GET", "/topics"): {
        "tag": "bank", "summary": "列出知识点",
        "params": [("subject", "string", "学科，默认 math"), ("stage", "string", "小学/初中/高中"),
                   ("grade", "integer", "年级 1–12"), ("domain", "string", "领域"),
                   ("q", "string", "按名称/描述/ID 模糊搜"), ("limit", "integer", "每页条数"),
                   ("cursor", "string", "上一页返回的 next_cursor")]},
    ("GET", "/topics/{key}"): {
        "tag": "bank", "summary": "知识点详情（含先修与样题）",
        "params": [("key", "path", "知识点 ID，如 cnm_p001")]},
    ("GET", "/topics/{key}/prereqs"): {
        "tag": "bank", "summary": "沿先修链回溯",
        "desc": "诊断答错后回溯根因就是调这个。默认只跟 hard 边。",
        "params": [("key", "path", "知识点 ID"), ("depth", "integer", "回溯层数，1–6，默认 3"),
                   ("hard_only", "boolean", "是否只走 hard 边，默认 true")]},

    ("GET", "/questions"): {
        "tag": "bank", "summary": "列出题目",
        "params": [("topic", "string", "知识点 ID"), ("stage", "string", "学段"),
                   ("difficulty", "string", "难度"), ("kind", "string", "knowledge/competition/workbook"),
                   ("type", "string", "题型"), ("source", "string", "来源 key"),
                   ("q", "string", "题干/答案模糊搜"), ("limit", "integer", "每页条数"),
                   ("cursor", "string", "游标")]},
    ("POST", "/questions/search"): {
        "tag": "bank", "summary": "结构化检索（条件放 body）",
        "desc": "条件多了 URL 会被截断，所以检索走 POST。可传关键词、学段、难度、年级数组。"},
    ("GET", "/questions/{key}"): {
        "tag": "bank", "summary": "题目详情（含所属知识点链）",
        "params": [("key", "path", "题目 ID")]},

    ("GET", "/profiles"): {
        "tag": "diag", "summary": "学生档案列表",
        "params": [("q", "string", "按姓名搜"), ("archived", "boolean", "是否含已归档"),
                   ("limit", "integer", "每页条数"), ("cursor", "string", "游标")]},
    ("POST", "/profiles"): {
        "tag": "diag", "summary": "新建学生档案", "auth": "write",
        "body": {"name": "string", "grade": "string", "subject": "string", "note": "string"}},
    ("GET", "/profiles/{pid}"): {
        "tag": "diag", "summary": "档案详情（含近期试卷与错题数）",
        "params": [("pid", "path", "档案 UUID")]},
    ("PATCH", "/profiles/{pid}"): {
        "tag": "diag", "summary": "改档案", "auth": "write",
        "params": [("pid", "path", "档案 UUID")]},
    ("DELETE", "/profiles/{pid}"): {
        "tag": "diag", "summary": "归档档案（不物理删除）", "auth": "write",
        "params": [("pid", "path", "档案 UUID")]},

    ("GET", "/papers"): {
        "tag": "diag", "summary": "试卷诊断列表",
        "params": [("profile", "string", "档案 UUID"), ("status", "string", "draft/done/archived"),
                   ("q", "string", "标题或学生名"), ("limit", "integer", ""), ("cursor", "string", "")]},
    ("POST", "/papers"): {
        "tag": "diag", "summary": "新建试卷诊断", "auth": "write",
        "body": {"id": "string", "title": "string", "profile_id": "string", "subject": "string"}},
    ("GET", "/papers/{pid}"): {
        "tag": "diag", "summary": "试卷详情（逐页 + 逐题）",
        "params": [("pid", "path", "试卷 ID")]},
    ("PATCH", "/papers/{pid}"): {
        "tag": "diag", "summary": "改试卷（含 report 与 share_token）", "auth": "write",
        "params": [("pid", "path", "试卷 ID")]},
    ("PUT", "/papers/{pid}/items"): {
        "tag": "diag", "summary": "整份覆盖逐题结果并重算总分", "auth": "write",
        "desc": "诊断报告每次重算都全量回写，按批替换比逐题 diff 简单可靠。",
        "params": [("pid", "path", "试卷 ID")],
        "body": {"items": "array<{no,verdict,type,full,score,topic,cause,note,ai}>"}},

    ("GET", "/wrongs"): {
        "tag": "diag", "summary": "错题本",
        "params": [("state", "string", "new/reviewing/mastered"), ("topic", "string", "知识点"),
                   ("profile", "string", "档案 UUID"), ("q", "string", "题干/答案"),
                   ("limit", "integer", ""), ("cursor", "string", "")]},
    ("POST", "/wrongs"): {
        "tag": "diag", "summary": "记一道错题", "auth": "write"},
    ("PATCH", "/wrongs/{wid}"): {
        "tag": "diag", "summary": "改错题状态", "auth": "write",
        "params": [("wid", "path", "错题 UUID")]},
    ("DELETE", "/wrongs/{wid}"): {
        "tag": "diag", "summary": "删除错题", "auth": "write",
        "params": [("wid", "path", "错题 UUID")]},

    ("GET", "/lectures"): {
        "tag": "edu", "summary": "讲义列表",
        "params": [("course", "string", "课程编码"), ("status", "string", "状态"),
                   ("limit", "integer", ""), ("cursor", "string", "")]},
    ("POST", "/lectures"): {
        "tag": "edu", "summary": "新建讲义", "auth": "write",
        "body": {"course_code": "string", "lesson_no": "integer", "title": "string",
                 "payload": "object"}},
    ("GET", "/lectures/{lid}"): {
        "tag": "edu", "summary": "讲义详情（含选入的题）",
        "params": [("lid", "path", "讲义 UUID")]},
    ("PUT", "/lectures/{lid}/items"): {
        "tag": "edu", "summary": "整份覆盖讲义选入的题", "auth": "write",
        "params": [("lid", "path", "讲义 UUID")],
        "body": {"items": "array<{key,role,note}>"}},

    ("GET", "/jobs"): {
        "tag": "edu", "summary": "后台任务列表",
        "params": [("status", "string", "queued/running/done/stopped/cancelled/failed"),
                   ("limit", "integer", ""), ("cursor", "string", "")]},
    ("GET", "/jobs/{jid}"): {
        "tag": "edu", "summary": "任务详情（逐讲状态）",
        "params": [("jid", "path", "任务 ID")]},
    ("POST", "/jobs/{jid}/cancel"): {
        "tag": "edu", "summary": "取消任务", "auth": "write",
        "params": [("jid", "path", "任务 ID")]},

    ("GET", "/events"): {
        "tag": "core", "summary": "操作记录",
        "params": [("system", "string", "diag/edu/print"), ("action", "string", "动作名"),
                   ("teacher", "integer", "老师 ID（密钥身份可查他人）"),
                   ("limit", "integer", ""), ("cursor", "string", "")]},
    ("POST", "/events"): {
        "tag": "core", "summary": "记一条操作（按 event_key 幂等）", "auth": "write",
        "body": {"system": "string", "event_key": "string", "action": "string"}},

    ("GET", "/annotations"): {
        "tag": "core", "summary": "批注列表",
        "params": [("system", "string", "diag/edu"), ("page", "string", "页面"),
                   ("status", "string", "open/done/wontfix"), ("limit", "integer", ""),
                   ("cursor", "string", "")]},
    ("POST", "/annotations"): {
        "tag": "core", "summary": "新增批注", "auth": "write"},
    ("PATCH", "/annotations/{aid}"): {
        "tag": "core", "summary": "改批注", "auth": "write",
        "params": [("aid", "path", "批注 ID")]},
    ("DELETE", "/annotations/{aid}"): {
        "tag": "core", "summary": "删批注", "auth": "write",
        "params": [("aid", "path", "批注 ID")]},

    ("GET", "/documents"): {
        "tag": "core", "summary": "前端文档列表（过渡层）",
        "params": [("namespace", "string", "命名空间"), ("limit", "integer", ""),
                   ("cursor", "string", "")]},
    ("GET", "/documents/{namespace}/{key}"): {
        "tag": "core", "summary": "读一个文档",
        "params": [("namespace", "path", "命名空间"), ("key", "path", "键")]},
    ("PUT", "/documents/{namespace}/{key}"): {
        "tag": "core", "summary": "写一个文档（带 rev 乐观并发）", "auth": "write",
        "desc": "rev 对不上返回 409 并带回线上版本。未类型化的前端 JSON 块走这里；"
                "需要统计的数据请用 profiles/papers/wrongs/lectures。",
        "params": [("namespace", "path", "命名空间"), ("key", "path", "键")],
        "body": {"payload": "object", "rev": "integer"}},
    ("DELETE", "/documents/{namespace}/{key}"): {
        "tag": "core", "summary": "删一个文档", "auth": "write",
        "params": [("namespace", "path", "命名空间"), ("key", "path", "键")]},

    ("GET", "/keys"): {
        "tag": "core", "summary": "列出密钥（仅 admin）", "auth": "admin"},
    ("POST", "/keys"): {
        "tag": "core", "summary": "签发密钥（仅 admin），明文只返回一次", "auth": "admin",
        "body": {"name": "string", "scopes": "array<read|write|admin>",
                 "teacher_id": "integer"}},
    ("DELETE", "/keys/{kid}"): {
        "tag": "core", "summary": "撤销密钥（仅 admin）", "auth": "admin",
        "params": [("kid", "path", "密钥 ID")]},
}


def _op(method: str, pattern: str) -> dict[str, Any]:
    info = OPS.get((method, pattern), {})
    params = []
    for name, kind, desc in info.get("params", []):
        if kind == "path":
            params.append({"name": name, "in": "path", "required": True,
                           "schema": {"type": "string"}, "description": desc})
        else:
            schema = {"type": kind} if kind in ("integer", "boolean", "string") else {"type": "string"}
            params.append({"name": name, "in": "query", "required": False,
                           "schema": schema, "description": desc})
    op: dict[str, Any] = {
        "tags": [info.get("tag", "core")],
        "summary": info.get("summary", pattern),
        "operationId": (method.lower() + pattern.replace("/", "/").replace("/", "_")
                        .replace("{", "").replace("}", "").replace("_", ".")).replace("..", "."),
        "parameters": params,
        "responses": {
            "200": {"description": "成功",
                    "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Envelope"}}}},
            "400": {"$ref": "#/components/responses/Error"},
            "401": {"$ref": "#/components/responses/Error"},
            "404": {"$ref": "#/components/responses/Error"},
            "422": {"$ref": "#/components/responses/Error"},
        },
    }
    if info.get("desc"):
        op["description"] = info["desc"]
    if info.get("auth"):
        op["x-required-scope"] = info["auth"]
    if info.get("body"):
        op["requestBody"] = {
            "required": True,
            "content": {"application/json": {
                "schema": {"type": "object", "properties": {
                    k: ({"type": v} if v in ("string", "integer", "boolean", "object")
                        else {"type": "array" if v.startswith("array") else "string"})
                    for k, v in info["body"].items()}}}},
        }
    if method in ("POST", "PUT", "PATCH"):
        op["parameters"].append({
            "name": "Idempotency-Key", "in": "header", "required": False,
            "schema": {"type": "string"},
            "description": "同一把钥匙重复提交返回首次结果，用于安全重试"})
    return op


def build(router) -> dict[str, Any]:
    paths: dict[str, Any] = {}
    seen = set()
    for method, tmpl, pattern, _handler in router.routes():
        seen.add((method, pattern))
        entry = paths.setdefault(pattern, {})
        entry[method.lower()] = _op(method, pattern)
    # 文档里写了但代码没有的，宁可报出来也不默默吞掉
    missing = [f"{m} {p}" for (m, p) in OPS if (m, p) not in seen]
    if missing:
        raise RuntimeError("OpenAPI 声明了不存在的接口：" + ", ".join(missing))
    return {
        "openapi": "3.1.0",
        "info": {"title": TITLE, "version": VERSION, "description": DESCRIPTION},
        "servers": [{"url": "/"}],
        "tags": TAGS,
        "paths": dict(sorted(paths.items())),
        "components": {
            "securitySchemes": {
                "staffSession": {"type": "http", "scheme": "bearer",
                                 "description": "打印站会话串"},
                "apiKey": {"type": "apiKey", "in": "header", "name": "X-API-Key",
                           "description": "对外的 sk_ 密钥"},
            },
            "schemas": {
                "Envelope": {
                    "type": "object",
                    "required": ["data"],
                    "properties": {
                        "data": {"description": "资源或资源数组"},
                        "meta": {"type": "object", "properties": {
                            "limit": {"type": "integer"},
                            "has_more": {"type": "boolean"},
                            "next_cursor": {"type": ["string", "null", "integer"]}}},
                        "request_id": {"type": "string"},
                    },
                },
                "Error": {
                    "type": "object",
                    "required": ["error", "request_id"],
                    "properties": {
                        "error": {"type": "object", "required": ["code", "message"],
                                  "properties": {"code": {"type": "string"},
                                                 "message": {"type": "string"},
                                                 "details": {"type": "object"}}},
                        "request_id": {"type": "string"},
                    },
                },
            },
            "responses": {
                "Error": {"description": "失败",
                          "content": {"application/json": {
                              "schema": {"$ref": "#/components/schemas/Error"}}}},
            },
        },
        "security": [{"staffSession": []}, {"apiKey": []}],
    }
