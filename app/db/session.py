from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.config import settings

_url = settings.sqlalchemy_url or "sqlite+pysqlite:///:memory:"
_pool_args = (
    {}
    if _url.startswith("sqlite")
    else {
        "pool_size": 5,
        "max_overflow": 5,
        # Supabase's pooler and home/NAT routers drop idle connections; recycle before that happens.
        "pool_recycle": 300,
        "connect_args": {
            # Keeps psycopg compatible with Supabase's transaction pooler.
            "prepare_threshold": None,
            "keepalives": 1,
            "keepalives_idle": 30,
            "keepalives_interval": 10,
            "keepalives_count": 3,
        },
    }
)

engine = create_engine(_url, pool_pre_ping=True, **_pool_args)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
