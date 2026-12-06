from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from snkrdunk_collector.config import settings

# Seconds libpq waits to establish a connection. Without it a server (or a
# network path) that accepts the TCP socket and never answers holds the
# collector in connect until an outer watchdog or the platform kills it.
CONNECT_TIMEOUT_SECONDS = 10


def connect_args(url: str) -> dict:
    """connect_timeout for PostgreSQL URLs that do not already set one.

    A connect_timeout written in the URL wins; other backends get nothing.
    """
    parsed = make_url(url)
    if parsed.get_backend_name() != "postgresql" or "connect_timeout" in parsed.query:
        return {}
    return {"connect_timeout": CONNECT_TIMEOUT_SECONDS}


class Base(DeclarativeBase):
    pass


engine = create_engine(
    settings.DATABASE_URL, future=True, connect_args=connect_args(settings.DATABASE_URL)
)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
