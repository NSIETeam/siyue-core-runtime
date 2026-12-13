"""身份：三种来源，一个 Principal。

1. 打印站会话（浏览器）：Authorization: Bearer <session>，转给 /api/me 验，结果缓存 60 秒。
   诊断站与教研室本来就是同源，浏览器里已经有这个 cookie/token，不需要再造一套登录。
2. 对外密钥（CLI、外部集成）：Authorization: Bearer sk_... 或 X-API-Key。
   只存 sha256，库里看不到明文。
3. 开发身份：SIYUE_DEV=1 时放行 X-Dev-Teacher，仅用于本地调试，正式环境永远关掉。

为什么不自己发 JWT：打印站已经是权威身份源（teacher 表 + auth_version + 强制改密），
再造一套只会出现两份互不同步的账号。
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field

from .errors import Forbidden, Unauthorized

SCOPE_ORDER = {"read": 1, "write": 2, "admin": 3}


@dataclass
class Principal:
    kind: str                       # staff | key | dev
    teacher_id: int | None = None
    name: str = ""
    scopes: tuple[str, ...] = ("read",)
    key_id: int | None = None
    meta: dict = field(default_factory=dict)

    @property
    def writable(self) -> bool:
        return any(SCOPE_ORDER.get(s, 0) >= SCOPE_ORDER["write"] for s in self.scopes)

    def label(self) -> str:
        return f"teacher:{self.teacher_id}" if self.teacher_id else f"{self.kind}:{self.name}"

    @property
    def owner(self) -> str | None:
        """数据归属键。绑了老师按老师，没绑按 staff 自己。

        为什么不一律用 teacher_id：小程序 389 个可登录老师里只有 16 个在
        public.teacher 有行，一律要 teacher_id 等于让 369 人「能读不能存」。
        为存一块 JSON 去打印站造 369 个账号是更坏的选择（污染花名册、随机密码没人能登）。
        """
        if self.teacher_id:
            return f"t:{self.teacher_id}"
        staff_id = self.meta.get("staff_id")
        if staff_id:
            return f"s:{staff_id}"
        return None


class _Cache:
    """上游身份缓存：按 token 的 sha256 存，避免把明文 token 放进内存字典的键里。"""

    def __init__(self, ttl: float = 60.0, max_items: int = 512):
        self.ttl = ttl
        self.max = max_items
        self._d: dict[str, tuple[float, dict | None]] = {}
        self._lock = threading.Lock()

    def get(self, key: str):
        with self._lock:
            hit = self._d.get(key)
            if not hit:
                return None
            at, value = hit
            if time.time() - at > self.ttl:
                self._d.pop(key, None)
                return None
            return value

    def put(self, key: str, value) -> None:
        with self._lock:
            if len(self._d) >= self.max:
                # 简单粗暴地清掉最早的一半，够用且不会让字典无限长
                for k in list(self._d)[: self.max // 2]:
                    self._d.pop(k, None)
            self._d[key] = (time.time(), value)


_cache = _Cache()


def hash_key(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _upstream(url: str, token: str, timeout: float) -> dict | None:
    """向打印站确认身份。401/403 视为无效，其它异常视为「身份服务不可用」。"""
    req = urllib.request.Request(url, headers={
        "Authorization": "Bearer " + token, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:
            if res.status != 200:
                return None
            return json.loads(res.read(16384) or b"{}")
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            return None
        raise Unauthorized("身份服务暂时不可用，请稍后再试", code="auth_unavailable")
    except Exception:
        raise Unauthorized("身份服务暂时不可用，请稍后再试", code="auth_unavailable")


def _lookup_key(conn, raw: str) -> Principal:
    digest = hash_key(raw)
    with conn.cursor() as cur:
        cur.execute(
            """SELECT id, name, scopes, teacher_id FROM core.api_key
               WHERE key_hash = %s AND revoked_at IS NULL""", (digest,))
        row = cur.fetchone()
        if not row:
            raise Unauthorized("密钥无效或已撤销")
        cur.execute("UPDATE core.api_key SET last_used_at = now() WHERE id = %s", (row["id"],))
    conn.commit()
    return Principal(kind="key", teacher_id=row["teacher_id"], name=row["name"],
                     scopes=tuple(row["scopes"] or ("read",)), key_id=row["id"])


def resolve(conn, headers: dict[str, str], settings) -> Principal:
    """从请求头解析身份。没有身份就直接 401，不做匿名放行（除了 /health）。"""
    raw = headers.get("x-api-key") or ""
    auth = headers.get("authorization") or ""
    token = raw.strip() or (auth[7:].strip() if auth[:7].lower() == "bearer " else "")
    if not token:
        if settings.dev and settings.dev_teacher:
            return Principal(kind="dev", teacher_id=settings.dev_teacher, name="local-dev",
                             scopes=("read", "write", "admin"))
        raise Unauthorized("缺少身份凭证")

    if token.startswith("sk_"):
        return _lookup_key(conn, token)

    digest = hashlib.sha256(token.encode()).hexdigest()
    cached = _cache.get(digest)
    if cached is None:
        cached = _upstream(settings.auth_upstream, token, settings.auth_timeout)
        if cached is None:
            raise Unauthorized("登录状态已失效，请重新登录")
        _cache.put(digest, cached)

    staff_id = str(cached.get("id") or "") or None
    teacher_id = None
    if staff_id:
        # /api/me 的 id 是 UUID，public.teacher.id 是 bigint，不能直接比
        # （比了 psycopg 会抛 invalid input syntax for type bigint，整站 500）
        with conn.cursor() as cur:
            if staff_id.isdigit():
                cur.execute("SELECT id FROM public.teacher WHERE id = %s AND active", (int(staff_id),))
                row = cur.fetchone()
                teacher_id = row["id"] if row else None
            cur.execute("""INSERT INTO core.identity(staff_id, name, teacher_id)
                           VALUES (%s,%s,%s)
                           ON CONFLICT (staff_id) DO UPDATE
                              SET last_seen = now(),
                                  name = CASE WHEN EXCLUDED.name <> '' THEN EXCLUDED.name
                                              ELSE core.identity.name END,
                                  teacher_id = coalesce(core.identity.teacher_id, EXCLUDED.teacher_id)
                           RETURNING teacher_id""",
                        (staff_id, str(cached.get("name") or "")[:160], teacher_id))
            mapped = cur.fetchone()
            teacher_id = mapped["teacher_id"] if mapped else teacher_id
        conn.commit()
    return Principal(kind="staff", teacher_id=teacher_id,
                     name=str(cached.get("name") or "")[:160],
                     scopes=("read", "write") + (("admin",) if cached.get("role") == "admin" else ()),
                     meta={"staff_id": staff_id})


def require_write(principal: Principal) -> None:
    if not principal.writable:
        raise Forbidden("这个密钥只有读权限")


def require_teacher(principal: Principal) -> int:
    """需要「这是哪个老师」的操作。系统密钥（未绑老师）不能建业务数据。"""
    if not principal.teacher_id:
        raise Forbidden("当前身份还没有绑定老师账号，不能建业务数据。"
                        "管理员执行 siyue identity bind 绑定后即可。",
                        details={"staff_id": principal.meta.get("staff_id")})
    return principal.teacher_id


def require_owner(principal: Principal) -> str:
    """「自己的数据」类操作（文档、个人设置）：认身份，不认老师。

    与 require_teacher 的区别：后者用于必须有老师归属的业务表（学生、试卷、讲义），
    这里只要求「你是某个可识别的身份」，未绑定的 staff 也能存自己的东西。
    """
    owner = principal.owner
    if not owner:
        raise Forbidden("当前身份无法确定归属（既没绑定老师，也不是可识别的 staff），"
                        "不能存数据。管理员执行 siyue identity bind 绑定后即可。",
                        details={"staff_id": principal.meta.get("staff_id")})
    return owner
