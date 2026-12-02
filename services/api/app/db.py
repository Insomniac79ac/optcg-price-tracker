from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.settings import settings

engine = create_engine(settings.DATABASE_URL, future=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)


# Application log rows have their own engine (app.services.app_log_queue): one
# connection, no overflow, a 1 s pool wait and a short connect timeout, so log
# writes never take a request connection and never wait long. Same URL as the
# request engine. Built on first use by the writer thread.
LOG_POOL_SIZE = 1
LOG_MAX_OVERFLOW = 0
LOG_POOL_TIMEOUT_SECONDS = 1
LOG_CONNECT_TIMEOUT_SECONDS = 5


def log_engine_options(url: str) -> dict:
    if make_url(url).get_backend_name() != "postgresql":
        return {"future": True}
    return {
        "future": True,
        "pool_size": LOG_POOL_SIZE,
        "max_overflow": LOG_MAX_OVERFLOW,
        "pool_timeout": LOG_POOL_TIMEOUT_SECONDS,
        "connect_args": {"connect_timeout": LOG_CONNECT_TIMEOUT_SECONDS},
    }


def create_log_engine(url: str | None = None):
    url = url or settings.DATABASE_URL
    return create_engine(url, **log_engine_options(url))


class Base(DeclarativeBase):
    pass


def get_db() -> Session:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
