"""Create engines for the service-owned database and migrations."""

from sqlalchemy import Engine, Pool, create_engine


def create_profile_engine(database_url: str, *, poolclass: type[Pool] | None = None) -> Engine:
    """Create the engine for this adapter's configured database implementation."""
    return create_engine(
        database_url, poolclass=poolclass, pool_pre_ping=True, hide_parameters=True
    )
