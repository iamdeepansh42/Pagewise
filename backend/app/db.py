from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker
from pgvector.psycopg import register_vector
from .config import settings


class Base(DeclarativeBase):
    pass


engine = create_engine(settings.database_url, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def initialize_database():
    from . import models  # noqa: F401
    with engine.begin() as connection:
        connection.exec_driver_sql("CREATE EXTENSION IF NOT EXISTS vector")
    with engine.connect() as connection:
        raw = connection.connection
        if hasattr(raw, "driver_connection"):
            register_vector(raw.driver_connection)
    Base.metadata.create_all(bind=engine)
    # Existing installations predate provider-tagged vectors. Marking them
    # unknown lets RAG exclude legacy vectors until the Gemini reindex runs.
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "ALTER TABLE note_chunks ADD COLUMN IF NOT EXISTS embedding_model VARCHAR(100)"
        )
