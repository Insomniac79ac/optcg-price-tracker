from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.settings import settings

engine = create_engine(settings.DATABASE_URL, future=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)

# Application log rows are written by one background thread
# (app.services.app_log_queue) on their own engine, so logging never takes a
# connection from the request pool. Same URL as the request engine; one
# connection, no overflow and a short wait.
LOG_POOL_SIZE = 1
LOG_MAX_OVERFLOW = 0
LOG_POOL_TIMEOUT_SECONDS = 1
LOG_CONNECT_TIMEOUT_SECONDS = 5


def _log_connect_args(url: str) -> dict:
    if url.startswith("postgresql"):
        return {"connect_timeout": LOG_CONNECT_TIMEOUT_SECONDS}
    return {}


log_engine = create_engine(
    settings.DATABASE_URL,
    future=True,
    pool_size=LOG_POOL_SIZE,
    max_overflow=LOG_MAX_OVERFLOW,
    pool_timeout=LOG_POOL_TIMEOUT_SECONDS,
    connect_args=_log_connect_args(settings.DATABASE_URL),
)
LogSessionLocal = sessionmaker(bind=log_engine, autoflush=False, autocommit=False, future=True)


class Base(DeclarativeBase):
    pass


def get_db() -> Session:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
