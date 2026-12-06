from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.settings import settings

# Seconds libpq waits to establish a connection. Without it a server (or a
# network path) that accepts the TCP socket and never answers holds the
# caller in connect until the platform kills the process.
CONNECT_TIMEOUT_SECONDS = 10


def connect_args(url: str) -> dict:
    """connect_timeout for PostgreSQL URLs that do not already set one.

    A connect_timeout written in the URL wins; other backends get nothing.
    """
    parsed = make_url(url)
    if parsed.get_backend_name() != "postgresql" or "connect_timeout" in parsed.query:
        return {}
    return {"connect_timeout": CONNECT_TIMEOUT_SECONDS}


engine = create_engine(settings.DATABASE_URL, future=True, connect_args=connect_args(settings.DATABASE_URL))
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)


class Base(DeclarativeBase):
    pass


def get_db() -> Session:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
