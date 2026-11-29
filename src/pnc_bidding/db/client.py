"""PyMongo native AsyncMongoClient lifecycle manager."""

from __future__ import annotations

import logging
from typing import Any

from pymongo import AsyncMongoClient
from pymongo.asynchronous.database import AsyncDatabase

from pnc_bidding.core.config import Settings

logger = logging.getLogger(__name__)


class DatabaseManager:
    """Owns a single AsyncMongoClient pool across the application lifespan."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._client: AsyncMongoClient[dict[str, Any]] | None = None
        self._db: AsyncDatabase[dict[str, Any]] | None = None

    @property
    def client(self) -> AsyncMongoClient[dict[str, Any]]:
        if self._client is None:
            raise RuntimeError("DatabaseManager is not connected; call connect() first.")
        return self._client

    @property
    def db(self) -> AsyncDatabase[dict[str, Any]]:
        if self._db is None:
            raise RuntimeError("DatabaseManager is not connected; call connect() first.")
        return self._db

    async def connect(self) -> AsyncDatabase[dict[str, Any]]:
        if self._client is None:
            self._client = AsyncMongoClient(
                self._settings.mongodb_uri.get_secret_value(),
                serverSelectionTimeoutMS=self._settings.mongodb_server_selection_timeout_ms,
                tz_aware=True,
            )
            self._db = self._client[self._settings.mongodb_db]
            logger.info("Initialized MongoDB async client for db=%s", self._settings.mongodb_db)
        return self._db

    async def ping(self) -> bool:
        try:
            result = await self.client.admin.command("ping")
            return bool(result.get("ok") == 1)
        except Exception as exc:
            logger.warning("MongoDB ping failed: %s", type(exc).__name__)
            return False

    async def close(self) -> None:
        if self._client is not None:
            await self._client.close()
            self._client = None
            self._db = None
            logger.info("Closed MongoDB async client")
