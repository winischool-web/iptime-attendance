"""설정. 서버의 .env 파일 또는 환경변수에서 읽는다."""
from __future__ import annotations

import os
from datetime import time, timedelta
from pathlib import Path

from .engine import Rules
from .iptime import RouterConfig


def _load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_dotenv(Path(os.environ.get("ATT_ENV_FILE", Path(__file__).resolve().parent.parent / ".env")))


def env(key: str, default: str = "") -> str:
    return os.environ.get(key, default)


def _t(s: str) -> time:
    h, m = s.split(":")
    return time(int(h), int(m))


DATABASE_URL = env("DATABASE_URL", "mysql+pymysql://attendance:change-me@localhost/attendance?charset=utf8mb4")
SECRET_KEY = env("SECRET_KEY", "change-me")
POLL_SECONDS = int(env("POLL_SECONDS", "60"))
UNREGISTERED_RETENTION_DAYS = int(env("UNREGISTERED_RETENTION_DAYS", "7"))
RAW_LOG_RETENTION_DAYS = int(env("RAW_LOG_RETENTION_DAYS", "90"))
CONSENT_VERSION = env("CONSENT_VERSION", "2026-12-v1")
COMPANY_NAME = env("COMPANY_NAME", "회사")

ROUTER = RouterConfig(
    base_url=env("ROUTER_URL", "http://192.168.0.1"),
    username=env("ROUTER_USER", "admin"),
    password=env("ROUTER_PASSWORD", ""),
    login_mode=env("ROUTER_LOGIN_MODE", "json"),
    syslog_path=env("ROUTER_SYSLOG_PATH", RouterConfig.syslog_path),
    stations_path=env("ROUTER_STATIONS_PATH", RouterConfig.stations_path),
    exclude_macs=tuple(m for m in env("ROUTER_EXCLUDE_MACS").split(",") if m),
)

RULES = Rules(
    grace=timedelta(minutes=int(env("RULE_GRACE_MIN", "15"))),
    day_boundary=_t(env("RULE_DAY_BOUNDARY", "05:00")),
    work_start=_t(env("RULE_WORK_START", "09:00")),
    work_end=_t(env("RULE_WORK_END", "18:00")),
    outing_min=timedelta(minutes=int(env("RULE_OUTING_MIN", "30"))),
    lunch_start=_t(env("RULE_LUNCH_START", "12:00")),
    lunch_end=_t(env("RULE_LUNCH_END", "13:00")),
    unconfirmed_min=timedelta(minutes=int(env("RULE_UNCONFIRMED_MIN", "120"))),
    checkout_confirm_after=timedelta(minutes=int(env("RULE_CHECKOUT_CONFIRM_MIN", "120"))),
    mismatch_alert=timedelta(minutes=int(env("RULE_MISMATCH_MIN", "30"))),
)
