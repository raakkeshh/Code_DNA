"""MongoDB client lifecycle, collection handles, and index enforcement."""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException, status
from pymongo import ASCENDING, DESCENDING, MongoClient
from pymongo.collection import Collection
from pymongo.database import Database
from pymongo.errors import PyMongoError

from api.config import APIConfig


class MongoDatabaseManager:
    """Manages MongoDB collections (users, sessions, projects, preferences) safely."""

    def __init__(
        self,
        config: APIConfig,
        *,
        client: Any | None = None,
    ) -> None:
        self.config = config
        self._owns_client = client is None
        self._client: Any = client or MongoClient(
            config.mongodb_uri,
            serverSelectionTimeoutMS=3000,
            connectTimeoutMS=3000,
            socketTimeoutMS=5000,
            tz_aware=True,
        )
        self._db: Database = self._client[config.mongodb_database]
        self._indexes_ensured = False

    @property
    def users(self) -> Collection:
        return self._db["users"]

    @property
    def sessions(self) -> Collection:
        return self._db["sessions"]

    @property
    def projects(self) -> Collection:
        return self._db["projects"]

    @property
    def preferences(self) -> Collection:
        return self._db["preferences"]

    @property
    def jobs(self) -> Collection:
        return self._db["jobs"]

    def ensure_indexes(self) -> bool:
        """Create required unique and TTL indexes idempotently."""
        if self._indexes_ensured:
            return True
        try:
            self.users.create_index([("email", ASCENDING)], unique=True, name="uniq_user_email")

            self.sessions.create_index(
                [("token_hash", ASCENDING)], unique=True, name="uniq_session_token_hash"
            )
            self.sessions.create_index([("user_id", ASCENDING)], name="idx_session_user_id")
            self.sessions.create_index(
                [("expires_at", ASCENDING)], expireAfterSeconds=0, name="ttl_session_expiry"
            )

            self.projects.create_index(
                [("project_id", ASCENDING)], unique=True, name="uniq_project_id"
            )
            self.projects.create_index(
                [("owner_id", ASCENDING), ("updated_at", DESCENDING)],
                name="idx_project_owner_updated",
            )
            self.projects.create_index(
                [("owner_id", ASCENDING), ("normalized_url", ASCENDING)],
                name="idx_project_owner_url",
            )

            self.preferences.create_index(
                [("user_id", ASCENDING)], unique=True, name="uniq_pref_user_id"
            )

            self.jobs.create_index([("job_id", ASCENDING)], unique=True, name="uniq_job_id")
            self.jobs.create_index(
                [("owner_id", ASCENDING), ("repo_id", ASCENDING), ("created_at", DESCENDING)],
                name="idx_job_owner_repo_created",
            )
            self.jobs.create_index([("status", ASCENDING)], name="idx_job_status")
            self._indexes_ensured = True
            return True
        except PyMongoError:
            return False

    def ping(self) -> bool:
        """Return True if MongoDB responds cleanly to ping."""
        try:
            self._client.admin.command("ping")
            return True
        except PyMongoError:
            return False

    def require_ready(self) -> None:
        """Verify database reachability and ensure indexes, raising sanitized 503 on outage."""
        try:
            if not self._indexes_ensured:
                if not self.ensure_indexes():
                    raise HTTPException(
                        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                        detail="Authentication database is temporarily unavailable. Check MongoDB connectivity.",
                    )
        except PyMongoError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Database service is temporarily unavailable.",
            ) from exc

    def close(self) -> None:
        if self._owns_client:
            try:
                self._client.close()
            except Exception:
                pass
