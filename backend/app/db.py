from sqlalchemy import create_engine, text
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from .config import DATABASE_URL

engine = create_engine(DATABASE_URL, pool_pre_ping=True)
SessionLocal = sessionmaker(engine, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def get_session():
    with SessionLocal() as s:
        yield s


def init_db():
    from . import models  # noqa: F401  (registers tables)

    with engine.begin() as conn:
        if conn.dialect.name == "postgresql":
            # api and worker start together; only one of them should run CREATE TABLE
            conn.execute(text("SELECT pg_advisory_xact_lock(724011)"))
        Base.metadata.create_all(conn)
