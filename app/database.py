import os

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

DEFAULT_URL = "postgresql+psycopg://bank:bank@127.0.0.1:55432/bank"


def make_database(url=None):
    url = url or os.getenv("BANK_DATABASE_URL", DEFAULT_URL)
    if not url.startswith("postgresql"):
        raise RuntimeError("Bank requires PostgreSQL")
    engine = create_engine(url, pool_pre_ping=True, pool_size=10, max_overflow=20, connect_args={"connect_timeout": 5})
    return engine, sessionmaker(engine, expire_on_commit=False)
