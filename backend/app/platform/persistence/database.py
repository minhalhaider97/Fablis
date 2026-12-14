from collections.abc import AsyncIterator
from functools import lru_cache
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.settings import get_settings


@lru_cache
def factory():
    url = get_settings().database_url.replace("+psycopg", "+asyncpg")
    engine = create_async_engine(
        url,
        poolclass=NullPool,
        connect_args={
            "server_settings": {"search_path": "datalift,public"},
        },
    )
    return async_sessionmaker(engine, expire_on_commit=False)


async def get_db() -> AsyncIterator[AsyncSession]:
    async with factory()() as db, db.begin():
        yield db


async def query(db, statement: str, **params):
    return await db.execute(text(statement), params)


async def one(db, statement: str, **params):
    return (await query(db, statement, **params)).mappings().first()


async def all_rows(db, statement: str, **params):
    return (await query(db, statement, **params)).mappings().all()


async def partitions(db, statement: str, size=256, **params):
    result = await db.stream(text(statement), params)
    try:
        async for batch in result.mappings().partitions(size):
            yield batch
    finally:
        await result.close()


async def set_tenant(db, workspace_id):
    await query(
        db, "SELECT set_config('app.workspace_id',:id,true)", id=str(UUID(str(workspace_id)))
    )
