import os

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, sessionmaker

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./demo.db")

engine = None
SessionLocal = None


class Base(DeclarativeBase):
    """Clase base de SQLAlchemy. De ella heredan todas las tablas de models.py."""
    pass


def _enable_sqlite_wal(dbapi_connection, _connection_record):
    # WAL ayuda a que lecturas y escrituras convivan mejor en SQLite.
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.close()


def init_db(url: str | None = None) -> None:
    """Crea el motor, las sesiones y las tablas."""
    global engine, SessionLocal, DATABASE_URL

    if url:
        DATABASE_URL = url

    engine = create_engine(
        DATABASE_URL,
        connect_args={"check_same_thread": False, "timeout": 30},
    )
    event.listen(engine, "connect", _enable_sqlite_wal)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    from app import models  # noqa: F401  # registra las tablas

    Base.metadata.create_all(bind=engine)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
