"""统一库与服务端配置。所有可变项都从环境变量读，不留硬编码。

命名统一用 SIYUE_ 前缀，和线上打印站（/opt/siyue/.env）保持同一套习惯，
部署时一份 env 文件能同时读懂两个服务。
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def _bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class Settings:
    dsn: str
    host: str = "127.0.0.1"
    port: int = 8310
    pool_size: int = 8

    # 身份：正式环境把请求转给打印站的 /api/me；开发环境可放行固定老师
    auth_upstream: str = "http://127.0.0.1:5082/api/me"
    auth_timeout: float = 5.0
    dev_teacher: int = 0                     # >0 时开启「开发身份」，仅 DEV=1 生效
    dev: bool = False

    # 分页与体量
    page_default: int = 50
    page_max: int = 500
    body_max: int = 262144                   # 256KB，和教研侧的口令限制对齐

    # 诊断站的试卷图片目录：对外只暴露相对名，不吐绝对路径
    papers_dir: str = ""

    allowed_origin: str = field(default="")

    @property
    def public_base(self) -> str:
        return f"http://{self.host}:{self.port}"


def load() -> Settings:
    return Settings(
        dsn=os.environ.get("SIYUE_DSN", ""),
        host=os.environ.get("SIYUE_CORE_HOST", "127.0.0.1"),
        port=_int("SIYUE_CORE_PORT", 8310),
        pool_size=_int("SIYUE_CORE_POOL", 8),
        auth_upstream=os.environ.get("SIYUE_AUTH_URL", "http://127.0.0.1:5082/api/me"),
        auth_timeout=float(_int("SIYUE_AUTH_TIMEOUT_MS", 5000)) / 1000,
        dev_teacher=_int("SIYUE_DEV_TEACHER", 0),
        dev=_bool("SIYUE_DEV"),
        page_default=_int("SIYUE_PAGE", 50),
        page_max=_int("SIYUE_PAGE_MAX", 500),
        body_max=_int("SIYUE_BODY_MAX", 262144),
        papers_dir=os.environ.get("SIYUE_PAPERS", ""),
        allowed_origin=os.environ.get("SIYUE_CORS_ORIGIN", ""),
    )
