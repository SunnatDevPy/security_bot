from contextlib import asynccontextmanager
from datetime import datetime
from typing import AsyncIterator

from sqlalchemy import DateTime, func, text
from sqlalchemy.ext.asyncio import (
    AsyncAttrs,
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, declared_attr, mapped_column

from config import conf


class Base(AsyncAttrs, DeclarativeBase):
    @declared_attr.directive
    def __tablename__(cls) -> str:
        return cls.__name__.lower() + "s"


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )


POSTGRES_ALTER_STATEMENTS: tuple[str, ...] = (
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS is_superadmin BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS admin_perms TEXT",
    "ALTER TABLE groups ADD COLUMN IF NOT EXISTS chat_type VARCHAR(32) NOT NULL DEFAULT 'supergroup'",
    "ALTER TABLE groups ADD COLUMN IF NOT EXISTS anti_bad_words BOOLEAN NOT NULL DEFAULT TRUE",
    "ALTER TABLE groups ADD COLUMN IF NOT EXISTS anti_obfuscated BOOLEAN NOT NULL DEFAULT TRUE",
    "ALTER TABLE groups ADD COLUMN IF NOT EXISTS anti_mild_words BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE groups ADD COLUMN IF NOT EXISTS anti_custom_words BOOLEAN NOT NULL DEFAULT TRUE",
    "ALTER TABLE groups ADD COLUMN IF NOT EXISTS anti_flood BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE groups ADD COLUMN IF NOT EXISTS flood_limit INTEGER NOT NULL DEFAULT 5",
    "ALTER TABLE groups ADD COLUMN IF NOT EXISTS anti_vacancy BOOLEAN NOT NULL DEFAULT TRUE",
    "ALTER TABLE groups ADD COLUMN IF NOT EXISTS anti_sales BOOLEAN NOT NULL DEFAULT TRUE",
    "ALTER TABLE groups ADD COLUMN IF NOT EXISTS anti_video_ad BOOLEAN NOT NULL DEFAULT TRUE",
    "ALTER TABLE groups ADD COLUMN IF NOT EXISTS ai_enabled BOOLEAN NOT NULL DEFAULT TRUE",
    "ALTER TABLE groups ADD COLUMN IF NOT EXISTS ai_allowed BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE groups ADD COLUMN IF NOT EXISTS ai_quota_limit INTEGER",
    "ALTER TABLE groups ADD COLUMN IF NOT EXISTS ai_quota_used INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE groups ADD COLUMN IF NOT EXISTS ban_after_mutes BOOLEAN NOT NULL DEFAULT TRUE",
    "ALTER TABLE groups ADD COLUMN IF NOT EXISTS punish_mode VARCHAR(24) NOT NULL DEFAULT 'mute_ban'",
    "ALTER TABLE groups ADD COLUMN IF NOT EXISTS dm_warnings BOOLEAN NOT NULL DEFAULT TRUE",
    "ALTER TABLE groups ADD COLUMN IF NOT EXISTS ad_contact VARCHAR(128)",
    "ALTER TABLE groups ADD COLUMN IF NOT EXISTS check_admins BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE groups ADD COLUMN IF NOT EXISTS log_deletions BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE groups ADD COLUMN IF NOT EXISTS is_ignored BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE groups ADD COLUMN IF NOT EXISTS total_banned INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE groups ADD COLUMN IF NOT EXISTS del_links INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE groups ADD COLUMN IF NOT EXISTS del_bad_words INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE groups ADD COLUMN IF NOT EXISTS del_vacancy INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE groups ADD COLUMN IF NOT EXISTS del_sales INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE groups ADD COLUMN IF NOT EXISTS del_18plus INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE groups ADD COLUMN IF NOT EXISTS del_stickers INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE groups ADD COLUMN IF NOT EXISTS del_flood INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE group_warnings ADD COLUMN IF NOT EXISTS mute_count INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE group_warnings ADD COLUMN IF NOT EXISTS full_name VARCHAR(255)",
    "ALTER TABLE group_warnings ADD COLUMN IF NOT EXISTS username VARCHAR(128)",
    "ALTER TABLE group_warnings ADD COLUMN IF NOT EXISTS is_banned BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE group_warnings ADD COLUMN IF NOT EXISTS muted_until TIMESTAMP",
    "ALTER TABLE group_warnings ADD COLUMN IF NOT EXISTS last_reason VARCHAR(128)",
    "ALTER TABLE group_daily_stats ADD COLUMN IF NOT EXISTS deleted_total INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE group_daily_stats ADD COLUMN IF NOT EXISTS muted_total INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE group_daily_stats ADD COLUMN IF NOT EXISTS banned_total INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE group_daily_stats ADD COLUMN IF NOT EXISTS del_links INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE group_daily_stats ADD COLUMN IF NOT EXISTS del_bad_words INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE group_daily_stats ADD COLUMN IF NOT EXISTS del_vacancy INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE group_daily_stats ADD COLUMN IF NOT EXISTS del_sales INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE group_daily_stats ADD COLUMN IF NOT EXISTS del_18plus INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE group_daily_stats ADD COLUMN IF NOT EXISTS del_stickers INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE group_daily_stats ADD COLUMN IF NOT EXISTS del_flood INTEGER NOT NULL DEFAULT 0",
    "UPDATE group_daily_stats SET deleted_total = regex_caught + ai_caught WHERE deleted_total = 0 AND (regex_caught + ai_caught) > 0",
)


class AsyncDatabase:
    def __init__(self) -> None:
        self._engine: AsyncEngine | None = None
        self._session_factory: async_sessionmaker[AsyncSession] | None = None

    def init(self, db_url: str | None = None) -> None:
        url = db_url or conf.db.db_url
        engine_kwargs: dict = {"pool_pre_ping": True}
        if url.startswith("sqlite"):
            engine_kwargs.pop("pool_pre_ping", None)
        self._engine = create_async_engine(url, **engine_kwargs)
        self._session_factory = async_sessionmaker(
            self._engine, expire_on_commit=False, class_=AsyncSession
        )

    @property
    def engine(self) -> AsyncEngine:
        if self._engine is None:
            self.init()
        assert self._engine is not None
        return self._engine

    @asynccontextmanager
    async def session(self) -> AsyncIterator[AsyncSession]:
        if self._session_factory is None:
            self.init()
        assert self._session_factory is not None
        async with self._session_factory() as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise

    async def create_all(self) -> None:
        import db.models.model  # noqa: F401

        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            if conn.dialect.name == "postgresql":
                for stmt in POSTGRES_ALTER_STATEMENTS:
                    await conn.execute(text(stmt))

                for legacy_col in ("flud", "ban", "is_admin", "count"):
                    await conn.execute(
                        text(
                            f"DO $$ BEGIN "
                            f"IF EXISTS (SELECT 1 FROM information_schema.columns "
                            f"WHERE table_name='users' AND column_name='{legacy_col}') THEN "
                            f"EXECUTE 'ALTER TABLE users ALTER COLUMN {legacy_col} DROP NOT NULL'; "
                            f"END IF; END $$;"
                        )
                    )
                await conn.execute(
                    text(
                        "DO $$ BEGIN "
                        "IF EXISTS (SELECT 1 FROM information_schema.tables WHERE table_name='wordss') "
                        "AND NOT EXISTS (SELECT 1 FROM bad_words LIMIT 1) THEN "
                        "INSERT INTO bad_words (chat_id, word) "
                        "SELECT DISTINCT NULL::bigint, LOWER(TRIM(text)) FROM wordss "
                        "WHERE text IS NOT NULL AND TRIM(text) <> ''; "
                        "END IF; END $$;"
                    )
                )

    async def close(self) -> None:
        if self._engine is not None:
            await self._engine.dispose()
            self._engine = None
            self._session_factory = None


db = AsyncDatabase()
