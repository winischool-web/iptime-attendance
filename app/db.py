from __future__ import annotations

from collections.abc import Iterator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import StaticPool

from . import config


class Base(DeclarativeBase):
    pass


if config.DATABASE_URL.startswith("sqlite"):  # 테스트용
    engine = create_engine(config.DATABASE_URL, poolclass=StaticPool,
                           connect_args={"check_same_thread": False})
else:
    engine = create_engine(config.DATABASE_URL, pool_pre_ping=True, pool_recycle=3600)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


def get_session() -> Iterator[Session]:
    with SessionLocal() as s:
        yield s


def init_db() -> None:
    from . import models  # noqa: F401  테이블 등록

    Base.metadata.create_all(engine)
