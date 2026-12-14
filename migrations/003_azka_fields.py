import logging
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

logger = logging.getLogger("azka.migrations")

MIGRATION_ID = "003_azka_fields"


async def _add_columns_if_missing(conn, dialect: str, table_name: str, columns: list[tuple[str, str]]) -> None:
    if dialect == "postgresql":
        for col_name, col_type in columns:
            await conn.execute(
                text(f"ALTER TABLE {table_name} ADD COLUMN IF NOT EXISTS {col_name} {col_type}")
            )
    else:
        res = await conn.execute(text(f"PRAGMA table_info({table_name})"))
        existing_cols = {row[1] for row in res.fetchall()}
        for col_name, col_type in columns:
            if col_name not in existing_cols:
                await conn.execute(
                    text(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_type}")
                )
                logger.info(f"Migrated column {table_name}.{col_name}")


async def run_migration(engine: AsyncEngine) -> None:
    """Add azka.video specific columns cleanly and idempotently."""
    async with engine.begin() as conn:
        dialect = conn.dialect.name
        await _add_columns_if_missing(
            conn,
            dialect,
            "tasks",
            [
                ("references_json", "TEXT"),
                ("azka_mode", "VARCHAR(16)"),
            ],
        )
        await _add_columns_if_missing(
            conn,
            dialect,
            "batches",
            [
                ("references_json", "TEXT"),
                ("mode", "VARCHAR(16)"),
            ],
        )
        await _add_columns_if_missing(
            conn,
            dialect,
            "provider_accounts",
            [
                ("package_active", "BOOLEAN NOT NULL DEFAULT TRUE"),
                ("is_busy", "BOOLEAN NOT NULL DEFAULT FALSE"),
                ("success_today", "INTEGER NOT NULL DEFAULT 0"),
                ("failed_today", "INTEGER NOT NULL DEFAULT 0"),
            ],
        )
