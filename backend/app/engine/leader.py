"""Single-writer guarantee: only the engine holding this Postgres advisory lock may act.

The lock is session-scoped and lives on one dedicated connection. If that connection dies,
Postgres releases the lock; `still_held()` then returns False and the engine must stop acting
(fail closed) until it re-acquires.
"""

from typing import Final

from sqlalchemy import Connection, Engine, text

# Arbitrary constant 64-bit key reserved for the AlphaScout trading engine.
ENGINE_LOCK_KEY: Final = 0x41_6C_70_68_61_53_63_74  # "AlphaSct"


class LeaderLease:
    def __init__(self, engine: Engine, key: int = ENGINE_LOCK_KEY) -> None:
        self._engine = engine
        self._key = key
        self._conn: Connection | None = None

    @property
    def held(self) -> bool:
        return self._conn is not None

    def try_acquire(self) -> bool:
        if self._conn is not None:
            return self.still_held()
        conn = self._engine.connect()
        try:
            ok = bool(
                conn.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": self._key}).scalar()
            )
            conn.commit()
        except Exception:
            conn.close()
            raise
        if ok:
            self._conn = conn
        else:
            conn.close()
        return ok

    def still_held(self) -> bool:
        """Verify on the lock's own connection that this session still owns the lock."""
        if self._conn is None:
            return False
        try:
            owned = self._conn.execute(
                text(
                    "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' "
                    "AND pid = pg_backend_pid() AND granted "
                    "AND ((classid::bigint << 32) | objid::bigint) = :k"
                ),
                {"k": self._key},
            ).scalar()
            self._conn.commit()
        except Exception:
            self._drop()
            return False
        if not owned:
            self._drop()
            return False
        return True

    def release(self) -> None:
        if self._conn is None:
            return
        try:
            self._conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": self._key})
            self._conn.commit()
        finally:
            self._drop()

    def _drop(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            finally:
                self._conn = None
