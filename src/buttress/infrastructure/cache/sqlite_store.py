"""SQLite metadata cache backend for incremental analysis."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager, nullcontext
from pathlib import Path
from typing import Any, Callable, Generator, Optional

from buttress.domain.exceptions import CacheCorruptionError
from buttress.infrastructure.cache.models import CachedFileAnalysis


class SqliteCacheStore:
    """Robust SQLite persistent store for file AST metadata and graph snapshots."""

    SCHEMA_VERSION = "3"  # Relative dynamic imports now preserve their explicit package.

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self._initialized = False
        self._init_lock = threading.Lock()
        self._session_lock = threading.RLock()
        self._active_sessions = 0
        self._corrupted = False
        self._on_drained: Optional[Callable[[SqliteCacheStore], None]] = None
        self._local = threading.local()

    @property
    def has_active_sessions(self) -> bool:
        """Return whether any thread currently holds an active outer session."""
        with self._session_lock:
            return self._active_sessions > 0

    def mark_corrupted(self) -> None:
        """Mark this store as corrupted so unwinding sessions roll back instead of committing."""
        with self._session_lock:
            self._corrupted = True

    def set_on_drained(self, callback: Callable[[SqliteCacheStore], None]) -> None:
        """Register a callback to run once all active sessions close, or run immediately if drained."""
        run_now = False
        with self._session_lock:
            if self._active_sessions == 0:
                run_now = True
            else:
                self._on_drained = callback
        if run_now:
            callback(self)

    @property
    def _session_conn(self) -> Optional[sqlite3.Connection]:
        return getattr(self._local, "session_conn", None)

    @_session_conn.setter
    def _session_conn(self, conn: Optional[sqlite3.Connection]) -> None:
        self._local.session_conn = conn

    @property
    def _session_cache(self) -> Optional[dict[tuple[str, str, str], CachedFileAnalysis]]:
        return getattr(self._local, "session_cache", None)

    @_session_cache.setter
    def _session_cache(self, cache: Optional[dict[tuple[str, str, str], CachedFileAnalysis]]) -> None:
        self._local.session_cache = cache

    def reserve_session(self) -> bool:
        """Reserve an outer session slot before entering session(); returns True if newly reserved."""
        if self._session_conn is not None:
            return False
        with self._session_lock:
            self._active_sessions += 1
        return True

    def _release_active_session(self) -> None:
        """Decrement outer session count and invoke drain callback if zero remain."""
        drain_callback: Optional[Callable[[SqliteCacheStore], None]] = None
        with self._session_lock:
            self._active_sessions = max(0, self._active_sessions - 1)
            if self._active_sessions == 0 and self._on_drained is not None:
                drain_callback = self._on_drained
                self._on_drained = None
        if drain_callback is not None:
            drain_callback(self)

    def _decode_file_data(self, data_json: Any) -> dict[str, Any]:
        try:
            data = json.loads(data_json)
        except (TypeError, ValueError) as exc:
            raise CacheCorruptionError(
                cache_file=str(self.db_path),
                reason=f"Failed to read cached file analysis: {exc}",
            ) from exc
        if not isinstance(data, dict):
            raise CacheCorruptionError(
                cache_file=str(self.db_path),
                reason="Expected a JSON object for cached file analysis",
            )
        return data

    @contextmanager
    def session(self, *, reserved: bool = False) -> Generator[None, None, None]:
        """Hold a per-thread SQLite connection, batch cache, and transaction across scan ops."""
        if self._session_conn is not None:
            if reserved:
                self._release_active_session()
            yield
            return
        if not reserved:
            with self._session_lock:
                self._active_sessions += 1
        conn: Optional[sqlite3.Connection] = None
        try:
            self.initialize()
            conn = self._get_connection()
            self._session_conn = conn
            # Batch-load cached file entries once per scan session to avoid N+1 SQLite round-trips
            preloaded: dict[tuple[str, str, str], CachedFileAnalysis] = {}
            cur = conn.execute(
                "SELECT file_path, source_module, relative_path, content_hash, mtime, size_bytes, data_json FROM file_cache;"
            )
            for row in cur:
                data = self._decode_file_data(row["data_json"])
                key = (row["file_path"], row["source_module"], row["relative_path"])
                preloaded[key] = CachedFileAnalysis(
                    file_path=row["file_path"],
                    source_module=row["source_module"],
                    relative_path=row["relative_path"],
                    content_hash=row["content_hash"],
                    mtime=row["mtime"],
                    size_bytes=row["size_bytes"],
                    raw_imports=data.get("raw_imports", []),
                    suppressions=data.get("suppressions", []),
                    public_symbols=data.get("public_symbols", []),
                )
            self._session_cache = preloaded

            yield
            if conn.in_transaction:
                if self._corrupted:
                    conn.rollback()
                else:
                    conn.commit()
        except Exception:
            if conn is not None and conn.in_transaction:
                conn.rollback()
            raise
        finally:
            self._session_cache = None
            self._session_conn = None
            if conn is not None:
                conn.close()
            self._release_active_session()

    def _get_connection(self) -> sqlite3.Connection:
        """Create a connection with WAL mode and robust timeout settings."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = None
        try:
            conn = sqlite3.connect(
                str(self.db_path),
                timeout=5.0,
                check_same_thread=False,
            )
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("PRAGMA busy_timeout=5000;")
            conn.row_factory = sqlite3.Row
            return conn
        except sqlite3.DatabaseError as exc:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
            raise CacheCorruptionError(
                cache_file=str(self.db_path),
                reason=f"Failed to open cache database: {exc}",
            ) from exc

    def initialize(self) -> None:
        """Ensure schema tables and indices exist without forcing writes on warm reads."""
        with self._init_lock:
            if self._initialized and self.db_path.is_file() and self.db_path.stat().st_size > 0:
                return
            self._initialized = False
            try:
                conn = self._get_connection()
                try:
                    # Skip DDL and write transaction when schema already matches
                    try:
                        ver_row = conn.execute(
                            "SELECT val FROM cache_meta WHERE key = 'schema_version';"
                        ).fetchone()
                        if ver_row is not None and ver_row["val"] == self.SCHEMA_VERSION:
                            conn.execute("SELECT file_path, source_module, relative_path FROM file_cache LIMIT 1;").fetchone()
                            conn.execute("SELECT 1 FROM graph_cache LIMIT 1;").fetchone()
                            self._initialized = True
                            return
                    except sqlite3.DatabaseError:
                        pass

                    with conn:
                        conn.execute("DROP TABLE IF EXISTS file_cache;")
                        conn.execute("""
                            CREATE TABLE IF NOT EXISTS file_cache (
                                file_path TEXT NOT NULL,
                                source_module TEXT NOT NULL DEFAULT '',
                                relative_path TEXT NOT NULL DEFAULT '',
                                content_hash TEXT NOT NULL,
                                mtime REAL NOT NULL,
                                size_bytes INTEGER NOT NULL,
                                data_json TEXT NOT NULL,
                                updated_at REAL NOT NULL,
                                PRIMARY KEY (file_path, source_module, relative_path)
                            );
                        """)
                        conn.execute("CREATE INDEX IF NOT EXISTS idx_file_hash ON file_cache(content_hash);")

                        conn.execute("""
                            CREATE TABLE IF NOT EXISTS graph_cache (
                                key TEXT PRIMARY KEY,
                                graph_json TEXT NOT NULL,
                                node_count INTEGER NOT NULL,
                                edge_count INTEGER NOT NULL,
                                created_at REAL NOT NULL
                            );
                        """)

                        conn.execute("""
                            CREATE TABLE IF NOT EXISTS cache_meta (
                                key TEXT PRIMARY KEY,
                                val TEXT NOT NULL
                            );
                        """)
                        conn.execute(
                            "INSERT OR REPLACE INTO cache_meta(key, val) VALUES ('schema_version', ?);",
                            (self.SCHEMA_VERSION,),
                        )
                    self._initialized = True
                finally:
                    conn.close()
            except sqlite3.DatabaseError as exc:
                raise CacheCorruptionError(
                    cache_file=str(self.db_path),
                    reason=f"Failed to initialize cache database: {exc}",
                ) from exc

    def get_file(
        self,
        file_path: str,
        content_hash: str,
        source_module: Optional[str] = None,
        relative_path: Optional[str] = None,
    ) -> Optional[CachedFileAnalysis]:
        """Retrieve cached analysis if file path, content hash, and module/relative context match."""
        has_context = source_module is not None or relative_path is not None
        session_cache = self._session_cache
        if session_cache is not None:
            if has_context:
                cached = session_cache.get((file_path, source_module or "", relative_path or ""))
                if cached is not None and cached.content_hash == content_hash:
                    return cached
                return None
            cached = session_cache.get((file_path, "", ""))
            if cached is not None and cached.content_hash == content_hash:
                return cached
            for (fp, _sm, _rp), entry in sorted(session_cache.items()):
                if fp == file_path and entry.content_hash == content_hash:
                    return entry
            return None

        self.initialize()
        conn = self._session_conn or self._get_connection()
        owns_conn = self._session_conn is None
        try:
            if has_context:
                cur = conn.execute(
                    """
                    SELECT source_module, relative_path, content_hash, mtime, size_bytes, data_json
                    FROM file_cache
                    WHERE file_path = ? AND source_module = ? AND relative_path = ? AND content_hash = ?;
                    """,
                    (file_path, source_module or "", relative_path or "", content_hash),
                )
            else:
                cur = conn.execute(
                    """
                    SELECT source_module, relative_path, content_hash, mtime, size_bytes, data_json
                    FROM file_cache
                    WHERE file_path = ? AND content_hash = ?
                    ORDER BY source_module, relative_path
                    LIMIT 1;
                    """,
                    (file_path, content_hash),
                )
            row = cur.fetchone()
            if not row:
                return None

            data = self._decode_file_data(row["data_json"])
            return CachedFileAnalysis(
                file_path=file_path,
                source_module=row["source_module"],
                relative_path=row["relative_path"],
                content_hash=row["content_hash"],
                mtime=row["mtime"],
                size_bytes=row["size_bytes"],
                raw_imports=data.get("raw_imports", []),
                suppressions=data.get("suppressions", []),
                public_symbols=data.get("public_symbols", []),
            )
        except sqlite3.DatabaseError as exc:
            # A damaged cache must surface as corruption so CacheManager can
            # rebuild it, instead of looking like an ordinary cache miss.
            raise CacheCorruptionError(
                cache_file=str(self.db_path),
                reason=f"Failed to read cached file analysis: {exc}",
            ) from exc
        finally:
            if owns_conn:
                conn.close()

    def put_file(self, analysis: CachedFileAnalysis) -> None:
        """Store or update file analysis metadata."""
        self.initialize()
        conn = self._session_conn or self._get_connection()
        owns_conn = self._session_conn is None
        try:
            payload = {
                "raw_imports": analysis.raw_imports,
                "suppressions": analysis.suppressions,
                "public_symbols": analysis.public_symbols,
            }
            params = (
                analysis.file_path,
                analysis.source_module,
                analysis.relative_path,
                analysis.content_hash,
                analysis.mtime,
                analysis.size_bytes,
                json.dumps(payload),
                time.time(),
            )
            sql = """
                INSERT OR REPLACE INTO file_cache
                    (file_path, source_module, relative_path, content_hash, mtime, size_bytes, data_json, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?);
            """
            if owns_conn:
                with conn:
                    conn.execute(sql, params)
            else:
                conn.execute(sql, params)
            if self._session_cache is not None:
                self._session_cache[(analysis.file_path, analysis.source_module, analysis.relative_path)] = analysis
        finally:
            if owns_conn:
                conn.close()

    @contextmanager
    def _operation_connection(self) -> Generator[tuple[sqlite3.Connection, bool], None, None]:
        """Borrow the current thread's session connection, or own a standalone one."""
        conn = self._session_conn
        if conn is not None:
            yield conn, False
            return

        self.initialize()
        conn = self._get_connection()
        try:
            yield conn, True
        finally:
            conn.close()

    def get_graph(self, key: str) -> Optional[str]:
        """Retrieve cached dependency graph JSON snapshot."""
        with self._operation_connection() as (conn, _):
            try:
                cur = conn.execute("SELECT graph_json FROM graph_cache WHERE key = ?;", (key,))
                row = cur.fetchone()
                return row["graph_json"] if row else None
            except sqlite3.DatabaseError as exc:
                # Same contract as get_file(): corruption must trigger
                # CacheManager recovery, not a silent cache miss.
                raise CacheCorruptionError(
                    cache_file=str(self.db_path),
                    reason=f"Failed to read cached graph snapshot: {exc}",
                ) from exc

    def put_graph(self, key: str, graph_json: str, node_count: int, edge_count: int) -> None:
        """Store dependency graph JSON snapshot."""
        with self._operation_connection() as (conn, owns_conn):
            with conn if owns_conn else nullcontext():
                conn.execute(
                    """
                    INSERT OR REPLACE INTO graph_cache (key, graph_json, node_count, edge_count, created_at)
                    VALUES (?, ?, ?, ?, ?);
                    """,
                    (key, graph_json, node_count, edge_count, time.time()),
                )

    def clear(self) -> None:
        """Purge all entries from the cache database."""
        with self._operation_connection() as (conn, owns_conn):
            with conn if owns_conn else nullcontext():
                conn.execute("DELETE FROM file_cache;")
                conn.execute("DELETE FROM graph_cache;")
            if self._session_cache is not None:
                self._session_cache.clear()
            # VACUUM cannot execute inside an active transaction. Leave commit,
            # rollback, and connection lifetime to the enclosing session.
            if owns_conn:
                conn.execute("VACUUM;")

    def get_stats(self) -> dict[str, Any]:
        """Retrieve cache volume metrics."""
        with self._operation_connection() as (conn, _):
            cur_files = conn.execute("SELECT COUNT(*) as count FROM file_cache;").fetchone()
            cur_graphs = conn.execute("SELECT COUNT(*) as count FROM graph_cache;").fetchone()
            file_count = cur_files["count"] if cur_files else 0
            graph_count = cur_graphs["count"] if cur_graphs else 0

            db_size = self.db_path.stat().st_size if self.db_path.exists() else 0

            return {
                "file_count": file_count,
                "graph_snapshot_count": graph_count,
                "db_size_bytes": db_size,
                "db_path": str(self.db_path),
            }

    def verify(self) -> bool:
        """Run SQLite integrity check."""
        try:
            with self._operation_connection() as (conn, _):
                cur = conn.execute("PRAGMA quick_check;")
                row = cur.fetchone()
                return row is not None and row[0].lower() == "ok"
        except (CacheCorruptionError, sqlite3.DatabaseError):
            return False
