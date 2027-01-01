"""High-level cache orchestration manager.

Coordinates cache retrieval and storage during static analysis workflows.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import Any, Generator, Optional

from buttress.domain.exceptions import CacheCorruptionError, CacheError
from buttress.domain.import_statement import ImportStatement
from buttress.domain.suppression import Suppression
from buttress.infrastructure.cache.models import CachedFileAnalysis
from buttress.infrastructure.cache.sqlite_store import SqliteCacheStore

logger = logging.getLogger(__name__)


class CacheManager:
    """Manages metadata cache querying, storage, and invalidation."""

    def __init__(self, cache_dir: Path, enabled: bool = True, force_refresh: bool = False) -> None:
        self.cache_dir = cache_dir
        self.enabled = enabled
        self.force_refresh = force_refresh
        self._lock = threading.RLock()
        self._store: Optional[SqliteCacheStore] = None
        self._recovery_pending_store: Optional[SqliteCacheStore] = None
        self._local = threading.local()

    def _get_thread_session_stores(self) -> list[SqliteCacheStore]:
        """Return the active CacheManager.session() store stack for the current thread."""
        stores: Optional[list[SqliteCacheStore]] = getattr(self._local, "session_stores", None)
        if stores is None:
            stores = []
            self._local.session_stores = stores
        return stores

    def _active_store(self) -> SqliteCacheStore:
        """Return the current thread's active session store, or self.store outside a session."""
        with self._lock:
            stores = self._get_thread_session_stores()
            if stores:
                return stores[-1]
            return self.store

    @property
    def store(self) -> SqliteCacheStore:
        with self._lock:
            db_path = self.cache_dir / "metadata.sqlite3"
            if self._store is None:
                self._store = SqliteCacheStore(db_path)
            elif self._store.db_path != db_path and not self._store.has_active_sessions:
                self._store = SqliteCacheStore(db_path)
            return self._store

    def _is_recovery_pending(self) -> bool:
        with self._lock:
            return self._recovery_pending_store is not None

    def _delete_cache_files(self, db_path: Optional[Path] = None) -> None:
        """Delete the SQLite cache database and its WAL/SHM/journal sidecar files."""
        target_db = db_path if db_path is not None else (self.cache_dir / "metadata.sqlite3")
        targets = (
            target_db,
            target_db.with_name(f"{target_db.name}-wal"),
            target_db.with_name(f"{target_db.name}-shm"),
            target_db.with_name(f"{target_db.name}-journal"),
        )
        for target in targets:
            try:
                target.unlink(missing_ok=True)
            except OSError as exc:
                raise CacheError(
                    f"Failed to remove corrupted cache file '{target}': {exc}",
                    resource=str(target),
                    remediation="Close any processes locking the cache database and run 'buttress cache clear'.",
                ) from exc

    def _finalize_pending_recovery(self, store: SqliteCacheStore) -> None:
        """Clean up corrupted cache files once all active sessions on store have closed."""
        with self._lock:
            if self._recovery_pending_store is not store:
                return
            if store.has_active_sessions:
                store.set_on_drained(self._finalize_pending_recovery)
                return
            self._delete_cache_files(store.db_path)
            self._recovery_pending_store = None
            if self._store is store:
                self._store = None

    def _recover_corrupt_cache(self, target_store: Optional[SqliteCacheStore] = None) -> None:
        """Self-healing: defer or execute SQLite database cleanup after active sessions close."""
        with self._lock:
            store = target_store if target_store is not None else self._store
            if store is not None and store.has_active_sessions:
                self._recovery_pending_store = store
                store.mark_corrupted()
                store.set_on_drained(self._finalize_pending_recovery)
                return
            db_path = store.db_path if store is not None else (self.cache_dir / "metadata.sqlite3")
            self._delete_cache_files(db_path)
            self._recovery_pending_store = None
            if self._store is store:
                self._store = None

    def _acquire_session_store(self) -> Optional[tuple[SqliteCacheStore, bool]]:
        """Atomically check pending recovery, select store, and reserve an active session."""
        with self._lock:
            if not self.enabled or self._recovery_pending_store is not None:
                return None
            store = self.store
            reserved = store.reserve_session()
            return store, reserved

    def get_cached_file(
        self,
        file_path: Path,
        content_hash: str,
        *,
        source_module: Optional[str] = None,
        relative_path: Optional[Path] = None,
    ) -> Optional[CachedFileAnalysis]:
        """Query cache for previously extracted file AST metadata."""
        with self._lock:
            if not self.enabled or self.force_refresh or self._recovery_pending_store is not None:
                return None
            store = self._active_store()
            try:
                return store.get_file(
                    file_path.as_posix(),
                    content_hash,
                    source_module=source_module,
                    relative_path=relative_path.as_posix() if relative_path is not None else None,
                )
            except (CacheCorruptionError, CacheError, sqlite3.DatabaseError):
                self._recover_corrupt_cache(store)
                return None

    def put_cached_file(
        self,
        file_path: Path,
        content_hash: str,
        mtime: float,
        size_bytes: int,
        raw_imports: list[ImportStatement],
        suppressions: list[Suppression],
        public_symbols: Optional[list[str]] = None,
        *,
        source_module: str = "",
        relative_path: Optional[Path] = None,
    ) -> None:
        """Store extracted file metadata in SQLite cache."""
        with self._lock:
            if not self.enabled or self._recovery_pending_store is not None:
                return
            store = self._active_store()
            try:
                analysis = CachedFileAnalysis.from_analysis(
                    file_path=file_path,
                    content_hash=content_hash,
                    mtime=mtime,
                    size_bytes=size_bytes,
                    raw_imports=raw_imports,
                    suppressions=suppressions,
                    public_symbols=public_symbols,
                    source_module=source_module,
                    relative_path=relative_path,
                )
                store.put_file(analysis)
            except (CacheCorruptionError, CacheError, sqlite3.DatabaseError):
                self._recover_corrupt_cache(store)

    def get_cached_graph(self, key: str) -> Optional[str]:
        """Retrieve serialized dependency graph JSON if valid."""
        with self._lock:
            if not self.enabled or self.force_refresh or self._recovery_pending_store is not None:
                return None
            store = self._active_store()
            try:
                return store.get_graph(key)
            except (CacheCorruptionError, CacheError, sqlite3.DatabaseError):
                self._recover_corrupt_cache(store)
                return None

    def put_cached_graph(self, key: str, graph_json: str, node_count: int, edge_count: int) -> None:
        """Cache serialized dependency graph JSON."""
        with self._lock:
            if not self.enabled or self._recovery_pending_store is not None:
                return
            store = self._active_store()
            try:
                store.put_graph(key, graph_json, node_count, edge_count)
            except (CacheCorruptionError, CacheError, sqlite3.DatabaseError):
                self._recover_corrupt_cache(store)

    @contextmanager
    def session(self) -> Generator[None, None, None]:
        """Batch cache lookups and writes into a single SQLite session when enabled."""
        acquired = self._acquire_session_store()
        if acquired is None:
            yield
            return

        store, reserved = acquired
        active_store: Optional[SqliteCacheStore] = None
        stack = ExitStack()
        try:
            stack.enter_context(store.session(reserved=reserved))
            active_store = store
        except (CacheCorruptionError, CacheError, sqlite3.DatabaseError):
            self._recover_corrupt_cache(store)
            retry_acquired = self._acquire_session_store()
            if retry_acquired is None:
                stack = ExitStack()
            else:
                retry_store, retry_reserved = retry_acquired
                try:
                    stack.enter_context(retry_store.session(reserved=retry_reserved))
                    active_store = retry_store
                except (CacheCorruptionError, CacheError, sqlite3.DatabaseError):
                    # Allow scan to proceed uncached if SQLite session cannot initialize
                    stack = ExitStack()

        session_stack: Optional[list[SqliteCacheStore]] = None
        if active_store is not None:
            session_stack = self._get_thread_session_stores()
            session_stack.append(active_store)

        caller_error: Optional[BaseException] = None
        try:
            with stack:
                try:
                    yield
                except BaseException as exc:
                    # Pass the caller's exception to the store, so it rolls back.
                    # Its type alone cannot establish that our cache is corrupt.
                    caller_error = exc
                    raise
                finally:
                    if session_stack is not None:
                        session_stack.pop()
        except BaseException as exc:
            if exc is caller_error:
                raise
            recovery_error: Optional[BaseException] = None
            try:
                # Only errors originating in store teardown establish a recovery
                # boundary here. Generic CacheError (e.g. failed recovery cleanup)
                # must still propagate rather than be retried or swallowed.
                if not isinstance(exc, (CacheCorruptionError, sqlite3.DatabaseError)):
                    raise
                self._recover_corrupt_cache(active_store)
            except BaseException as rec_exc:
                recovery_error = rec_exc
                if caller_error is None:
                    raise
            finally:
                if caller_error is not None:
                    if recovery_error is not None and recovery_error is not exc:
                        note = f"Cache recovery also failed during teardown: {recovery_error!r}"
                        if hasattr(caller_error, "add_note"):
                            caller_error.add_note(note)
                        logger.warning(note)
                    raise caller_error from exc

    def clear(self) -> None:
        """Purge all stored cache entries."""
        with self._lock:
            if not self.enabled or self._recovery_pending_store is not None:
                return
            self._active_store().clear()

    def get_stats(self) -> dict[str, Any]:
        """Return cache volume metrics."""
        with self._lock:
            if not self.enabled:
                return {"enabled": False, "file_count": 0, "graph_snapshot_count": 0, "db_size_bytes": 0}
            if self._recovery_pending_store is not None:
                return {
                    "enabled": True,
                    "file_count": 0,
                    "graph_snapshot_count": 0,
                    "db_size_bytes": 0,
                    "db_path": str(self._recovery_pending_store.db_path),
                }
            stats = self._active_store().get_stats()
            stats["enabled"] = True
            return stats

    def verify(self) -> bool:
        """Verify cache integrity."""
        with self._lock:
            if not self.enabled:
                return True
            if self._recovery_pending_store is not None:
                return False
            return self._active_store().verify()

