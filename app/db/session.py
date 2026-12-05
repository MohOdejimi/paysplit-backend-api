from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.config import settings

_url = settings.sqlalchemy_url or "sqlite+pysqlite:///:memory:"
_pool_args = (
    {}
    if _url.startswith("sqlite")
    # prepare_threshold=None keeps psycopg compatible with Supabase's transaction pooler.
    else {"pool_size": 5, "max_overflow": 5, "connect_args": {"prepare_threshold": None}}
)

engine = create_engine(_url, pool_pre_ping=True, **_pool_args)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
