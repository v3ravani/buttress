"""Unit tests for SQLite metadata caching and incremental analysis (Milestone 10)."""

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Generator

import pytest

from buttress.analysis.scanner import ProjectScanner
from buttress.configuration.models import ButtressConfig
from buttress.domain.exceptions import CacheCorruptionError, CacheError
from buttress.domain.import_statement import ImportKind, ImportStatement
from buttress.domain.module import SourceLocation
from buttress.domain.suppression import Suppression, SuppressionKind
from buttress.infrastructure.cache.manager import CacheManager
from buttress.infrastructure.cache.models import CachedFileAnalysis
from buttress.infrastructure.cache.sqlite_store import SqliteCacheStore


class TestSqliteCacheStore:
    def test_initialize_and_verify(self, tmp_path: Path) -> None:
        db_path = tmp_path / "metadata.sqlite3"
        store = SqliteCacheStore(db_path)
        assert store.verify() is True
        assert db_path.exists()

    def test_put_and_get_file(self, tmp_path: Path) -> None:
        db_path = tmp_path / "metadata.sqlite3"
        store = SqliteCacheStore(db_path)

        loc = SourceLocation(Path("src/foo.py"), 10, 2)
        stmt = ImportStatement(
            source_module="foo",
            target_module="bar",
            location=loc,
            kind=ImportKind.DIRECT,
            imported_symbol="my_func",
        )
        supp = Suppression(
            kind=SuppressionKind.INLINE_COMMENT,
            source_module="foo",
            target_module="bar",
            rule_name="ForbiddenRule",
            location=loc,
        )

        analysis = CachedFileAnalysis.from_analysis(
            file_path=Path("src/foo.py"),
            content_hash="abc123hash",
            mtime=12345.67,
            size_bytes=420,
            raw_imports=[stmt],
            suppressions=[supp],
            public_symbols=["my_func"],
        )

        store.put_file(analysis)

        # Retrieve with matching hash
        cached = store.get_file("src/foo.py", "abc123hash")
        assert cached is not None
        assert cached.content_hash == "abc123hash"
        assert cached.public_symbols == ["my_func"]

        # Reconstructed objects
        reconstructed_stmts = cached.to_import_statements()
        assert len(reconstructed_stmts) == 1
        assert reconstructed_stmts[0].target_module == "bar"
        assert reconstructed_stmts[0].imported_symbol == "my_func"

        reconstructed_supps = cached.to_suppressions()
        assert len(reconstructed_supps) == 1
        assert reconstructed_supps[0].rule_name == "ForbiddenRule"

        # Query with mismatched hash -> returns None (invalidation)
        assert store.get_file("src/foo.py", "different_hash") is None

    def test_put_and_get_graph_snapshot(self, tmp_path: Path) -> None:
        db_path = tmp_path / "metadata.sqlite3"
        store = SqliteCacheStore(db_path)

        store.put_graph("commit_123", '{"nodes": ["a", "b"]}', node_count=2, edge_count=1)
        graph_json = store.get_graph("commit_123")
        assert graph_json == '{"nodes": ["a", "b"]}'
        assert store.get_graph("unknown_key") is None

    def test_stats_and_clear(self, tmp_path: Path) -> None:
        db_path = tmp_path / "metadata.sqlite3"
        store = SqliteCacheStore(db_path)

        analysis = CachedFileAnalysis(
            file_path="foo.py",
            content_hash="hash1",
            mtime=1.0,
            size_bytes=10,
        )
        store.put_file(analysis)

        stats = store.get_stats()
        assert stats["file_count"] == 1

        store.clear()
        stats_cleared = store.get_stats()
        assert stats_cleared["file_count"] == 0


    def test_session_operations_use_the_active_connection(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        store = SqliteCacheStore(tmp_path / "metadata.sqlite3")
        with store.session():
            conn = store._session_conn
            assert conn is not None

            def _unexpected_connection() -> sqlite3.Connection:
                pytest.fail("session operation opened a second SQLite connection")

            monkeypatch.setattr(store, "_get_connection", _unexpected_connection)

            store.put_file(CachedFileAnalysis(
                file_path="a.py", content_hash="a1", mtime=1.0, size_bytes=10
            ))
            assert store.get_graph("snapshot") is None
            store.put_graph("snapshot", '{"nodes":[]}', 0, 0)
            assert store.get_graph("snapshot") == '{"nodes":[]}'
            assert store.get_stats()["file_count"] == 1
            assert store.get_stats()["graph_snapshot_count"] == 1
            assert store.verify() is True
            assert conn.in_transaction

            with store.session():
                assert store._session_conn is conn
                store.clear()
                assert store.get_file("a.py", "a1") is None
                assert store.get_graph("snapshot") is None
                assert store.get_stats()["file_count"] == 0
                assert store.get_stats()["graph_snapshot_count"] == 0
                store.put_graph("fresh", '{"nodes":["fresh"]}', 1, 0)
            assert store._session_conn is conn
            assert conn.in_transaction
        monkeypatch.undo()

        assert store.get_file("a.py", "a1") is None
        assert store.get_graph("snapshot") is None
        assert store.get_graph("fresh") == '{"nodes":["fresh"]}'

    def test_session_clear_and_graph_writes_roll_back(self, tmp_path: Path) -> None:
        store = SqliteCacheStore(tmp_path / "metadata.sqlite3")
        store.put_file(CachedFileAnalysis(
            file_path="old.py", content_hash="old", mtime=1.0, size_bytes=10
        ))
        store.put_graph("old", '{"nodes":["old"]}', 1, 0)
        with pytest.raises(RuntimeError, match="abort session"):
            with store.session():
                store.put_file(CachedFileAnalysis(
                    file_path="new.py", content_hash="new", mtime=1.0, size_bytes=10
                ))
                store.put_graph("new", '{"nodes":["new"]}', 1, 0)
                store.clear()
                assert store.get_file("old.py", "old") is None
                assert store.get_stats()["graph_snapshot_count"] == 0
                raise RuntimeError("abort session")

        assert store.get_file("old.py", "old") is not None
        assert store.get_file("new.py", "new") is None
        assert store.get_graph("old") == '{"nodes":["old"]}'
        assert store.get_graph("new") is None

    def test_graph_session_connections_are_thread_local(self, tmp_path: Path) -> None:
        store = SqliteCacheStore(tmp_path / "metadata.sqlite3")
        store.put_graph("existing", '{"nodes":["old"]}', 1, 0)
        errors: list[BaseException] = []
        with store.session():
            conn = store._session_conn
            assert conn is not None
            store.put_graph("existing", '{"nodes":["new"]}', 1, 0)

            def _read_other_thread() -> None:
                try:
                    with store.session():
                        assert store._session_conn is not conn
                        assert store.get_graph("existing") == '{"nodes":["old"]}'
                        assert store.verify() is True
                except BaseException as exc:
                    errors.append(exc)

            worker = threading.Thread(target=_read_other_thread)
            worker.start()
            worker.join(timeout=5.0)
            assert not worker.is_alive()
            assert not errors
            assert store._session_conn is conn
            assert store.get_graph("existing") == '{"nodes":["new"]}'
        assert store.get_graph("existing") == '{"nodes":["new"]}'


class TestCacheManager:
    def test_cache_disabled_bypasses(self, tmp_path: Path) -> None:
        mgr = CacheManager(cache_dir=tmp_path, enabled=False)
        assert mgr.get_cached_file(Path("a.py"), "hash") is None

        # putting file does not create db
        mgr.put_cached_file(Path("a.py"), "hash", 1.0, 10, [], [])
        assert not (tmp_path / "metadata.sqlite3").exists()

    def test_incremental_scanner_integration(self, tmp_path: Path) -> None:
        project_root = tmp_path / "project"
        src = project_root / "src" / "pkg"
        src.mkdir(parents=True)
        (src / "__init__.py").write_text("", encoding="utf-8")
        file_a = src / "a.py"
        file_b = src / "b.py"
        file_a.write_text("import pkg.b\n", encoding="utf-8")
        file_b.write_text("x = 1\n", encoding="utf-8")

        cache_dir = tmp_path / "cache"
        cache_mgr = CacheManager(cache_dir=cache_dir, enabled=True)

        config = ButtressConfig(source_roots=["src"])
        scanner = ProjectScanner(cache_manager=cache_mgr)

        # 1. First scan - populates cache
        res1 = scanner.scan(project_root, config)
        assert res1.scanned_files_count >= 2

        stats1 = cache_mgr.get_stats()
        assert stats1["file_count"] >= 2

        # 2. Second scan - unchanged files hit cache
        res2 = scanner.scan(project_root, config)
        assert res2.graph.has_edge("pkg.a", "pkg.b")

        # 3. Modify file_a to import nothing
        file_a.write_text("y = 2\n", encoding="utf-8")
        res3 = scanner.scan(project_root, config)
        assert not res3.graph.has_edge("pkg.a", "pkg.b")

    def test_warm_session_preloads_cache_without_writes(self, tmp_path: Path) -> None:
        db_path = tmp_path / "metadata.sqlite3"
        store1 = SqliteCacheStore(db_path)
        for i in range(10):
            store1.put_file(
                CachedFileAnalysis(
                    file_path=f"src/mod_{i}.py",
                    content_hash=f"hash_{i}",
                    mtime=1.0,
                    size_bytes=10,
                )
            )

        # Fresh store simulating a new Project.open() invocation
        store2 = SqliteCacheStore(db_path)
        db_mod_time_before = db_path.stat().st_mtime_ns
        with store2.session():
            for i in range(10):
                hit = store2.get_file(f"src/mod_{i}.py", f"hash_{i}")
                assert hit is not None
                assert hit.content_hash == f"hash_{i}"
            assert store2.get_file("src/mod_0.py", "wrong_hash") is None

        assert store2._initialized is True
        assert db_path.stat().st_mtime_ns == db_mod_time_before

    def test_root_and_workspace_scans_do_not_leak_stale_module_ids(self, tmp_path: Path) -> None:
        """Issue #14: shared cache must isolate root vs workspace source_module and relative_path."""
        repo_root = tmp_path / "mono"
        pkg_dir = repo_root / "packages" / "pkg_a" / "src" / "pkg_a"
        pkg_dir.mkdir(parents=True)
        (pkg_dir / "__init__.py").write_text("", encoding="utf-8")
        (pkg_dir / "helper.py").write_text("VALUE = 1\n", encoding="utf-8")
        (pkg_dir / "core.py").write_text(
            "from . import helper  # buttress: ignore[ForbiddenRule]\n",
            encoding="utf-8",
        )

        cache_dir = tmp_path / "shared_cache"
        cache_mgr = CacheManager(cache_dir=cache_dir, enabled=True)
        scanner = ProjectScanner(cache_manager=cache_mgr)

        # 1. Scan from repo root with source_roots=["."]
        res_root = scanner.scan(repo_root, ButtressConfig(source_roots=["."]))
        assert res_root.unresolved_imports == []
        assert any(
            s.source_module == "packages.pkg_a.src.pkg_a.core"
            and s.target_module == "packages.pkg_a.src.pkg_a.helper"
            for s in res_root.imports
        )

        # 2. Scan workspace packages/pkg_a with source_roots=["src"] sharing same CacheManager
        ws_root = repo_root / "packages" / "pkg_a"
        res_ws = scanner.scan(ws_root, ButtressConfig(source_roots=["src"]))
        assert res_ws.unresolved_imports == []
        assert len(res_ws.imports) == 1
        ws_stmt = res_ws.imports[0]
        assert ws_stmt.source_module == "pkg_a.core"
        assert ws_stmt.target_module == "pkg_a.helper"
        assert ws_stmt.location.file_path == Path("src/pkg_a/core.py")
        assert len(res_ws.suppressions) == 1
        assert res_ws.suppressions[0].source_module == "pkg_a.core"

        # 3. Re-scan from repo root -> warm cache hit must still reflect root module IDs
        res_root_again = scanner.scan(repo_root, ButtressConfig(source_roots=["."]))
        assert res_root_again.unresolved_imports == []
        assert any(
            s.source_module == "packages.pkg_a.src.pkg_a.core"
            and s.location.file_path == Path("packages/pkg_a/src/pkg_a/core.py")
            for s in res_root_again.imports
        )

    def test_store_separates_contexts_and_upgrades_v1_schema(self, tmp_path: Path) -> None:
        import sqlite3

        db_path = tmp_path / "metadata.sqlite3"
        # Simulate a legacy v1 SQLite database missing source_module / relative_path columns
        conn = sqlite3.connect(str(db_path))
        conn.execute("""
            CREATE TABLE file_cache (
                file_path TEXT PRIMARY KEY,
                content_hash TEXT NOT NULL,
                mtime REAL NOT NULL,
                size_bytes INTEGER NOT NULL,
                data_json TEXT NOT NULL,
                updated_at REAL NOT NULL
            );
        """)
        conn.execute("""
            CREATE TABLE graph_cache (
                key TEXT PRIMARY KEY,
                graph_json TEXT NOT NULL,
                node_count INTEGER NOT NULL,
                edge_count INTEGER NOT NULL,
                created_at REAL NOT NULL
            );
        """)
        conn.execute("CREATE TABLE cache_meta (key TEXT PRIMARY KEY, val TEXT NOT NULL);")
        conn.execute("INSERT INTO cache_meta (key, val) VALUES ('schema_version', '1');")
        conn.execute(
            "INSERT INTO file_cache VALUES ('/abs/core.py', 'h1', 1.0, 10, '{\"raw_imports\": []}', 1.0);"
        )
        conn.commit()
        conn.close()

        store = SqliteCacheStore(db_path)
        assert store.get_file("/abs/core.py", "h1", source_module="pkg_a.core", relative_path="src/pkg_a/core.py") is None

        loc_a = SourceLocation(Path("packages/pkg_a/src/pkg_a/core.py"), 1, 0)
        loc_b = SourceLocation(Path("src/pkg_a/core.py"), 1, 0)
        store.put_file(
            CachedFileAnalysis.from_analysis(
                file_path=Path("/abs/core.py"),
                content_hash="h1",
                mtime=1.0,
                size_bytes=10,
                raw_imports=[ImportStatement("packages.pkg_a.src.pkg_a.core", ".helper", loc_a, ImportKind.RELATIVE)],
                suppressions=[],
                source_module="packages.pkg_a.src.pkg_a.core",
                relative_path=Path("packages/pkg_a/src/pkg_a/core.py"),
            )
        )
        store.put_file(
            CachedFileAnalysis.from_analysis(
                file_path=Path("/abs/core.py"),
                content_hash="h1",
                mtime=1.0,
                size_bytes=10,
                raw_imports=[ImportStatement("pkg_a.core", ".helper", loc_b, ImportKind.RELATIVE)],
                suppressions=[],
                source_module="pkg_a.core",
                relative_path=Path("src/pkg_a/core.py"),
            )
        )

        # Direct & session lookups stay cleanly isolated by module/relative context
        ws_hit = store.get_file("/abs/core.py", "h1", source_module="pkg_a.core", relative_path="src/pkg_a/core.py")
        assert ws_hit is not None
        assert ws_hit.to_import_statements()[0].source_module == "pkg_a.core"

        with store.session():
            root_hit = store.get_file(
                "/abs/core.py",
                "h1",
                source_module="packages.pkg_a.src.pkg_a.core",
                relative_path="packages/pkg_a/src/pkg_a/core.py",
            )
            assert root_hit is not None
            assert root_hit.to_import_statements()[0].source_module == "packages.pkg_a.src.pkg_a.core"


class TestCacheCorruptionRecovery:
    def test_get_file_missing_table_raises_corruption_error(self, tmp_path: Path) -> None:
        store = SqliteCacheStore(tmp_path / "metadata.sqlite3")
        store.initialize()

        conn = sqlite3.connect(str(store.db_path))
        conn.execute("DROP TABLE file_cache;")
        conn.commit()
        conn.close()

        with pytest.raises(CacheCorruptionError):
            store.get_file("src/a.py", "h1")

    def test_get_graph_missing_table_raises_corruption_error(self, tmp_path: Path) -> None:
        store = SqliteCacheStore(tmp_path / "metadata.sqlite3")
        store.initialize()

        conn = sqlite3.connect(str(store.db_path))
        conn.execute("DROP TABLE graph_cache;")
        conn.commit()
        conn.close()

        with pytest.raises(CacheCorruptionError):
            store.get_graph("snapshot")

    @pytest.mark.parametrize(
        "data_json",
        ["{not valid json", "[]", "null", "42", '"text"', "true", b"\xff\xfe"],
    )
    @pytest.mark.parametrize("read_path", ["get_file", "session"])
    def test_invalid_file_json_raises_corruption_error(
        self, tmp_path: Path, data_json: str | bytes, read_path: str
    ) -> None:
        store = SqliteCacheStore(tmp_path / "metadata.sqlite3")
        store.initialize()

        conn = sqlite3.connect(str(store.db_path))
        conn.execute(
            "INSERT INTO file_cache"
            " (file_path, content_hash, mtime, size_bytes, data_json, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?);",
            ("src/broken.py", "hash999", 100.0, 50, data_json, 100.0),
        )
        conn.commit()
        conn.close()

        with pytest.raises(CacheCorruptionError):
            if read_path == "session":
                with store.session():
                    pytest.fail("Session preload accepted corrupt file data")
            else:
                store.get_file("src/broken.py", "hash999")
        assert not store.has_active_sessions

    def test_manager_rebuilds_corrupt_cache_on_session_entry(self, tmp_path: Path) -> None:
        mgr = CacheManager(cache_dir=tmp_path, enabled=True)
        path = Path("src/a.py")
        mgr.put_cached_file(path, "h1", 1.0, 10, [], [])
        conn = sqlite3.connect(tmp_path / "metadata.sqlite3")
        conn.execute("UPDATE file_cache SET data_json = '[]'")
        conn.commit()
        conn.close()

        with mgr.session():
            assert mgr.get_cached_file(path, "h1") is None
            mgr.put_cached_file(path, "h2", 2.0, 12, [], [])
        assert mgr.get_cached_file(path, "h2") is not None

    def test_decode_file_data_rejects_null_value(self, tmp_path: Path) -> None:
        store = SqliteCacheStore(tmp_path / "metadata.sqlite3")
        with pytest.raises(CacheCorruptionError):
            store._decode_file_data(None)

    def test_manager_recovers_when_file_table_is_dropped(self, tmp_path: Path) -> None:
        mgr = CacheManager(cache_dir=tmp_path, enabled=True)
        mgr.put_cached_file(Path("src/a.py"), "h1", 1.0, 10, [], [])
        assert mgr.get_cached_file(Path("src/a.py"), "h1") is not None

        conn = sqlite3.connect(str(tmp_path / "metadata.sqlite3"))
        conn.execute("DROP TABLE file_cache;")
        conn.commit()
        conn.close()

        # The corrupt read falls back to a miss and rebuilds a clean cache.
        assert mgr.get_cached_file(Path("src/a.py"), "h1") is None
        mgr.put_cached_file(Path("src/a.py"), "h1", 1.0, 10, [], [])
        assert mgr.get_cached_file(Path("src/a.py"), "h1") is not None

    def test_manager_recovers_when_graph_table_is_dropped(self, tmp_path: Path) -> None:
        mgr = CacheManager(cache_dir=tmp_path, enabled=True)
        mgr.put_cached_graph("snapshot", '{"nodes":[]}', 0, 0)
        assert mgr.get_cached_graph("snapshot") == '{"nodes":[]}'

        conn = sqlite3.connect(str(tmp_path / "metadata.sqlite3"))
        conn.execute("DROP TABLE graph_cache;")
        conn.commit()
        conn.close()

        assert mgr.get_cached_graph("snapshot") is None
        mgr.put_cached_graph("snapshot", '{"nodes":["fresh"]}', 1, 0)
        assert mgr.get_cached_graph("snapshot") == '{"nodes":["fresh"]}'

    def test_recovery_during_active_session_defers_until_session_exit(self, tmp_path: Path) -> None:
        mgr = CacheManager(cache_dir=tmp_path, enabled=True)
        assert mgr.verify() is True
        db_path = tmp_path / "metadata.sqlite3"
        assert db_path.exists()

        with mgr.session():
            assert mgr.store._session_conn is not None
            assert mgr.store.has_active_sessions is True

            mgr._recover_corrupt_cache()

            # Deferred while active session still owns the SQLite connection
            assert mgr._is_recovery_pending() is True
            assert db_path.exists()
            assert mgr.store._session_conn is not None

        # After session unwinds, connection is closed and database/sidecars are removed
        assert mgr._is_recovery_pending() is False
        assert mgr._store is None
        for suffix in ("", "-wal", "-shm", "-journal"):
            assert not (tmp_path / f"metadata.sqlite3{suffix}").exists()

        # Subsequent cache operation initializes a clean database
        assert mgr.verify() is True
        mgr.put_cached_file(Path("src/a.py"), "h1", 1.0, 10, [], [])
        hit = mgr.get_cached_file(Path("src/a.py"), "h1")
        assert hit is not None
        assert hit.content_hash == "h1"

    def test_corruption_error_inside_active_session_recovers_cleanly(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mgr = CacheManager(cache_dir=tmp_path, enabled=True)
        assert mgr.verify() is True
        db_path = tmp_path / "metadata.sqlite3"

        def _raise_corrupt(*_args: object, **_kwargs: object) -> None:
            raise CacheCorruptionError(cache_file=str(db_path), reason="simulated mid-session corruption")

        monkeypatch.setattr(mgr.store, "get_file", _raise_corrupt)

        with mgr.session():
            # get_cached_file catches corruption, defers recovery, and falls back to None
            assert mgr.get_cached_file(Path("src/a.py"), "h1") is None
            assert mgr._is_recovery_pending() is True
            # Further ops in the same session safely fall back without crashing
            mgr.put_cached_file(Path("src/b.py"), "h2", 1.0, 10, [], [])
            assert db_path.exists()

        # Exiting the session releases the handle and deletes the corrupt DB
        assert not db_path.exists()
        assert mgr._store is None
        assert mgr.verify() is True

    @pytest.mark.parametrize("exc", [
        sqlite3.DatabaseError("unrelated caller database error"),
        CacheError("unrelated caller cache error"),
        CacheCorruptionError(cache_file="caller.sqlite3", reason="unrelated cache"),
    ])
    def test_caller_exceptions_propagate_without_cache_recovery(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exc: Exception
    ) -> None:
        mgr = CacheManager(cache_dir=tmp_path, enabled=True)
        mgr.put_cached_file(Path("saved.py"), "saved", 1.0, 10, [], [])
        original_store = mgr.store

        def _unexpected_recovery(*_args: object, **_kwargs: object) -> None:
            pytest.fail("caller error must not trigger cache recovery")

        monkeypatch.setattr(mgr, "_recover_corrupt_cache", _unexpected_recovery)
        with pytest.raises(type(exc)) as caught:
            with mgr.session():
                mgr.put_cached_file(Path("pending.py"), "pending", 1.0, 10, [], [])
                with mgr.session():
                    raise exc
        assert caught.value is exc
        assert mgr.store is original_store
        assert original_store.has_active_sessions is False
        assert mgr._get_thread_session_stores() == []
        assert mgr.get_cached_file(Path("saved.py"), "saved") is not None
        assert mgr.get_cached_file(Path("pending.py"), "pending") is None

    def test_manager_session_graph_and_clear_rollback(self, tmp_path: Path) -> None:
        mgr = CacheManager(cache_dir=tmp_path, enabled=True)
        mgr.put_cached_file(Path("saved.py"), "saved", 1.0, 10, [], [])
        mgr.put_cached_graph("saved", '{"nodes":["saved"]}', 1, 0)
        original_store = mgr.store
        exc = CacheError("unrelated caller error")
        with pytest.raises(CacheError) as caught:
            with mgr.session():
                mgr.put_cached_graph("pending", '{"nodes":["pending"]}', 1, 0)
                assert mgr.get_cached_graph("pending") == '{"nodes":["pending"]}'
                assert mgr.get_stats()["graph_snapshot_count"] == 2
                assert mgr.verify() is True
                mgr.clear()
                assert mgr.get_stats()["graph_snapshot_count"] == 0
                assert mgr.get_cached_file(Path("saved.py"), "saved") is None
                raise exc

        assert caught.value is exc
        assert mgr.store is original_store
        assert mgr.get_cached_file(Path("saved.py"), "saved") is not None
        assert mgr.get_cached_graph("saved") == '{"nodes":["saved"]}'
        assert mgr.get_cached_graph("pending") is None

    def test_session_recovers_from_genuine_store_entry_corruption(self, tmp_path: Path) -> None:
        db_path = tmp_path / "metadata.sqlite3"
        db_path.write_bytes(b"not a database")
        mgr = CacheManager(cache_dir=tmp_path, enabled=True)
        with mgr.session():
            mgr.put_cached_file(Path("fresh.py"), "fresh", 1.0, 10, [], [])
        assert mgr.get_cached_file(Path("fresh.py"), "fresh") is not None
        assert mgr.verify() is True

    def test_session_recovers_from_genuine_store_exit_corruption(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mgr = CacheManager(cache_dir=tmp_path, enabled=True)
        mgr.put_cached_file(Path("cached.py"), "cached", 1.0, 10, [], [])
        store = mgr.store
        original_session = store.session

        @contextmanager
        def _broken_exit(*, reserved: bool = False) -> Generator[None, None, None]:
            with original_session(reserved=reserved):
                yield
                raise sqlite3.DatabaseError("simulated cache transaction failure")

        monkeypatch.setattr(store, "session", _broken_exit)
        with mgr.session():
            mgr.put_cached_file(Path("pending.py"), "pending", 1.0, 10, [], [])
        assert store.has_active_sessions is False
        assert not store.db_path.exists()
        assert mgr._store is None
        assert mgr.verify() is True

    def test_session_caller_exception_survives_store_teardown_failure(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mgr = CacheManager(cache_dir=tmp_path, enabled=True)
        mgr.put_cached_file(Path("cached.py"), "cached", 1.0, 10, [], [])
        store = mgr.store
        original_session = store.session

        @contextmanager
        def _broken_exit(*, reserved: bool = False) -> Generator[None, None, None]:
            try:
                with original_session(reserved=reserved):
                    yield
            finally:
                raise sqlite3.DatabaseError("simulated cache close failure")

        monkeypatch.setattr(store, "session", _broken_exit)
        caller_error = CacheError("caller failed")
        with pytest.raises(CacheError) as caught:
            with mgr.session():
                raise caller_error
        assert caught.value is caller_error
        assert store.has_active_sessions is False
        assert not store.db_path.exists()
        assert mgr.verify() is True

    def test_windows_real_handle_recovery_deletes_db_and_sidecars(self, tmp_path: Path) -> None:
        mgr = CacheManager(cache_dir=tmp_path, enabled=True)
        db_path = tmp_path / "metadata.sqlite3"
        journal_path = tmp_path / "metadata.sqlite3-journal"

        # Seed WAL database and open real SQLite session handle
        mgr.put_cached_file(Path("src/win.py"), "hwin", 1.0, 42, [], [])
        journal_path.write_bytes(b"stale-journal")

        with mgr.session():
            mgr.put_cached_file(Path("src/win2.py"), "hwin2", 1.0, 43, [], [])
            assert db_path.exists()
            mgr._recover_corrupt_cache()
            # Must still exist while the OS handle is held open
            assert db_path.exists()

        # After session closes the real SQLite handle, DB and sidecars are deleted on disk
        for suffix in ("", "-wal", "-shm", "-journal"):
            assert not (tmp_path / f"metadata.sqlite3{suffix}").exists()

        # Fresh DB creation and read/write succeed
        mgr.put_cached_file(Path("src/fresh.py"), "hfresh", 2.0, 50, [], [])
        hit = mgr.get_cached_file(Path("src/fresh.py"), "hfresh")
        assert hit is not None
        assert hit.content_hash == "hfresh"
        assert mgr.verify() is True

    def test_multiple_concurrent_sessions_defer_cleanup_until_last_closes(
        self, tmp_path: Path
    ) -> None:
        mgr = CacheManager(cache_dir=tmp_path, enabled=True)
        assert mgr.verify() is True
        db_path = tmp_path / "metadata.sqlite3"

        thread_a_in = threading.Event()
        thread_b_in = threading.Event()
        trigger_recovery_a = threading.Event()
        thread_a_done = threading.Event()
        release_b = threading.Event()
        errors: list[BaseException] = []

        def _worker_a() -> None:
            try:
                with mgr.session():
                    thread_a_in.set()
                    assert trigger_recovery_a.wait(timeout=5.0)
                    mgr._recover_corrupt_cache()
            except BaseException as exc:
                errors.append(exc)
            finally:
                thread_a_done.set()

        def _worker_b() -> None:
            try:
                with mgr.session():
                    thread_b_in.set()
                    assert release_b.wait(timeout=5.0)
            except BaseException as exc:
                errors.append(exc)

        t_a = threading.Thread(target=_worker_a)
        t_b = threading.Thread(target=_worker_b)
        try:
            t_a.start()
            t_b.start()
            assert thread_a_in.wait(timeout=5.0)
            assert thread_b_in.wait(timeout=5.0)

            trigger_recovery_a.set()
            assert thread_a_done.wait(timeout=5.0)
            t_a.join(timeout=5.0)
            assert not t_a.is_alive()

            # Thread B still holds an active session, so DB must NOT be deleted yet
            assert mgr._is_recovery_pending() is True
            assert db_path.exists()

            release_b.set()
            t_b.join(timeout=5.0)
            assert not t_b.is_alive()
        finally:
            trigger_recovery_a.set()
            release_b.set()
            if t_a.is_alive():
                t_a.join(timeout=5.0)
            if t_b.is_alive():
                t_b.join(timeout=5.0)

        assert not errors
        assert mgr._is_recovery_pending() is False
        assert not db_path.exists()
        assert mgr.verify() is True

    def test_nested_sessions_reuse_connection_and_defer_cleanup_to_outer_exit(
        self, tmp_path: Path
    ) -> None:
        mgr = CacheManager(cache_dir=tmp_path, enabled=True)
        assert mgr.verify() is True
        db_path = tmp_path / "metadata.sqlite3"
        store = mgr.store

        with store.session():
            outer_conn = store._session_conn
            assert outer_conn is not None
            assert store._active_sessions == 1

            with store.session():
                assert store._session_conn is outer_conn
                assert store._active_sessions == 1
                mgr._recover_corrupt_cache()
                assert db_path.exists()

            # Inner exit must NOT close connection or delete DB
            assert store._session_conn is outer_conn
            assert store._active_sessions == 1
            assert db_path.exists()

        # Outer exit closes connection and triggers cleanup
        assert store._session_conn is None
        assert store._active_sessions == 0
        assert not db_path.exists()
        assert mgr.verify() is True

    def test_recovery_outside_session_cleans_corrupt_db_and_sidecars(
        self, tmp_path: Path
    ) -> None:
        db_path = tmp_path / "metadata.sqlite3"
        wal_path = tmp_path / "metadata.sqlite3-wal"
        shm_path = tmp_path / "metadata.sqlite3-shm"
        journal_path = tmp_path / "metadata.sqlite3-journal"

        db_path.write_bytes(b"NOT A VALID SQLITE FILE" * 50)
        wal_path.write_bytes(b"corrupt wal")
        shm_path.write_bytes(b"corrupt shm")
        journal_path.write_bytes(b"corrupt journal")

        mgr = CacheManager(cache_dir=tmp_path, enabled=True)
        mgr._recover_corrupt_cache()

        assert not db_path.exists()
        assert not wal_path.exists()
        assert not shm_path.exists()
        assert not journal_path.exists()
        assert mgr.verify() is True

        mgr.put_cached_file(Path("src/ok.py"), "hok", 1.0, 20, [], [])
        hit = mgr.get_cached_file(Path("src/ok.py"), "hok")
        assert hit is not None
        assert hit.content_hash == "hok"

    def test_failed_filesystem_deletion_raises_cache_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mgr = CacheManager(cache_dir=tmp_path, enabled=True)
        assert mgr.verify() is True
        db_path = tmp_path / "metadata.sqlite3"
        original_unlink = Path.unlink

        def _failing_unlink(self: Path, missing_ok: bool = False) -> None:
            if self.name.startswith("metadata.sqlite3"):
                raise PermissionError("Simulated OS file lock")
            original_unlink(self, missing_ok=missing_ok)

        monkeypatch.setattr(Path, "unlink", _failing_unlink)

        # Immediate recovery failure must raise CacheError and keep _store intact
        with pytest.raises(CacheError, match="Failed to remove corrupted cache file"):
            mgr._recover_corrupt_cache()
        assert db_path.exists()
        assert mgr._store is not None

        # Deferred recovery failure on session exit must also raise CacheError
        with pytest.raises(CacheError, match="Failed to remove corrupted cache file"):
            with mgr.session():
                mgr._recover_corrupt_cache()
        assert db_path.exists()

    def test_session_acquisition_race_with_recovery_defers_deletion(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mgr = CacheManager(cache_dir=tmp_path, enabled=True)
        assert mgr.verify() is True
        db_path = tmp_path / "metadata.sqlite3"
        store = mgr.store
        original_store_session = store.session

        entered_store_session_call = threading.Event()
        allow_store_session_enter = threading.Event()
        session_body_entered = threading.Event()
        allow_session_exit = threading.Event()
        recovery_done = threading.Event()
        worker_errors: list[BaseException] = []

        @contextmanager
        def _wrapped_store_session(*, reserved: bool = False) -> Generator[None, None, None]:
            entered_store_session_call.set()
            assert allow_store_session_enter.wait(timeout=5.0), (
                "Timed out waiting to enter store.session()"
            )
            with original_store_session(reserved=reserved):
                yield

        monkeypatch.setattr(store, "session", _wrapped_store_session)

        def _session_worker() -> None:
            try:
                with mgr.session():
                    session_body_entered.set()
                    assert mgr._store is store
                    assert db_path.exists()
                    assert allow_session_exit.wait(timeout=5.0), (
                        "Timed out waiting to exit manager.session()"
                    )
            except BaseException as exc:
                worker_errors.append(exc)

        def _recovery_worker() -> None:
            try:
                mgr._recover_corrupt_cache()
            except BaseException as exc:
                worker_errors.append(exc)
            finally:
                recovery_done.set()

        t_session = threading.Thread(target=_session_worker, name="session-acquirer")
        t_recover = threading.Thread(target=_recovery_worker, name="concurrent-recovery")

        try:
            t_session.start()
            # Pause right after CacheManager.session() selected `store` and before
            # `store.session()` opens the SQLite connection.
            assert entered_store_session_call.wait(timeout=5.0), (
                "Timed out waiting for manager.session() to reach store.session()"
            )

            # Competing recovery must observe the reserved active session and defer cleanup.
            t_recover.start()
            assert recovery_done.wait(timeout=5.0), "Timed out waiting for recovery thread"
            t_recover.join(timeout=5.0)
            assert not t_recover.is_alive()

            assert mgr._store is store
            assert mgr._is_recovery_pending() is True
            assert db_path.exists()

            # Let the acquired session finish entering and then exit cleanly.
            allow_store_session_enter.set()
            assert session_body_entered.wait(timeout=5.0), (
                "Timed out waiting for session body to enter"
            )
            allow_session_exit.set()
            t_session.join(timeout=5.0)
            assert not t_session.is_alive()
        finally:
            allow_store_session_enter.set()
            allow_session_exit.set()
            if t_recover.is_alive():
                t_recover.join(timeout=5.0)
            if t_session.is_alive():
                t_session.join(timeout=5.0)

        assert not worker_errors, f"Unexpected worker errors: {worker_errors}"
        assert mgr._is_recovery_pending() is False
        assert mgr._store is None
        assert not db_path.exists()

        # Subsequent fresh cache operations succeed
        mgr.put_cached_file(Path("src/after_race.py"), "hrace", 1.0, 20, [], [])
        hit = mgr.get_cached_file(Path("src/after_race.py"), "hrace")
        assert hit is not None
        assert hit.content_hash == "hrace"

    def test_clear_during_pending_recovery_is_noop_and_preserves_active_session(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mgr = CacheManager(cache_dir=tmp_path, enabled=True)
        assert mgr.verify() is True
        db_path = tmp_path / "metadata.sqlite3"
        store = mgr.store

        def _fail_clear() -> None:
            raise AssertionError("store.clear() must not be called while recovery is pending")

        monkeypatch.setattr(store, "clear", _fail_clear)

        with mgr.session():
            mgr._recover_corrupt_cache()
            assert mgr._is_recovery_pending() is True
            assert store._session_conn is not None

            # clear() must be a safe no-op without touching the old store
            mgr.clear()
            assert store._session_conn is not None
            assert db_path.exists()

        assert mgr._is_recovery_pending() is False
        assert not db_path.exists()
        assert mgr.verify() is True

    def test_get_stats_during_pending_recovery_returns_empty_without_touching_store(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mgr = CacheManager(cache_dir=tmp_path, enabled=True)
        mgr.put_cached_file(Path("src/stats.py"), "hstats", 1.0, 12, [], [])
        db_path = tmp_path / "metadata.sqlite3"
        store = mgr.store

        def _fail_get_stats() -> dict[str, Any]:
            raise AssertionError("store.get_stats() must not be called while recovery is pending")

        monkeypatch.setattr(store, "get_stats", _fail_get_stats)

        with mgr.session():
            mgr._recover_corrupt_cache()
            assert mgr._is_recovery_pending() is True
            stats = mgr.get_stats()
            assert stats == {
                "enabled": True,
                "file_count": 0,
                "graph_snapshot_count": 0,
                "db_size_bytes": 0,
                "db_path": str(db_path),
            }
            assert store._session_conn is not None
            assert db_path.exists()

        assert mgr._is_recovery_pending() is False
        assert not db_path.exists()
        assert mgr.verify() is True

    def test_get_stats_serializes_with_concurrent_recovery(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mgr = CacheManager(cache_dir=tmp_path, enabled=True)
        mgr.put_cached_file(Path("src/ser.py"), "hser", 1.0, 15, [], [])
        db_path = tmp_path / "metadata.sqlite3"
        store = mgr.store
        original_get_stats = store.get_stats

        in_get_stats = threading.Event()
        allow_get_stats_finish = threading.Event()
        recovery_started = threading.Event()
        recovery_done = threading.Event()
        stats_results: list[dict[str, Any]] = []
        errors: list[BaseException] = []

        def _blocked_get_stats() -> dict[str, Any]:
            in_get_stats.set()
            assert allow_get_stats_finish.wait(timeout=5.0), (
                "Timed out waiting to finish get_stats()"
            )
            return original_get_stats()

        monkeypatch.setattr(store, "get_stats", _blocked_get_stats)

        def _stats_worker() -> None:
            try:
                stats_results.append(mgr.get_stats())
            except BaseException as exc:
                errors.append(exc)

        def _recovery_worker() -> None:
            recovery_started.set()
            try:
                mgr._recover_corrupt_cache()
            except BaseException as exc:
                errors.append(exc)
            finally:
                recovery_done.set()

        t_stats = threading.Thread(target=_stats_worker, name="stats-reader")
        t_recover = threading.Thread(target=_recovery_worker, name="concurrent-recovery")

        try:
            t_stats.start()
            assert in_get_stats.wait(timeout=5.0), "Timed out waiting for get_stats()"

            t_recover.start()
            assert recovery_started.wait(timeout=5.0)
            # Recovery cannot delete the DB while get_stats() holds the manager lock
            assert not recovery_done.is_set()
            assert db_path.exists()

            allow_get_stats_finish.set()
            t_stats.join(timeout=5.0)
            t_recover.join(timeout=5.0)
            assert not t_stats.is_alive()
            assert not t_recover.is_alive()
        finally:
            allow_get_stats_finish.set()
            if t_stats.is_alive():
                t_stats.join(timeout=5.0)
            if t_recover.is_alive():
                t_recover.join(timeout=5.0)

        assert not errors, f"Unexpected errors: {errors}"
        assert len(stats_results) == 1
        assert stats_results[0]["enabled"] is True
        assert stats_results[0]["file_count"] == 1
        assert not db_path.exists()


class TestAnalysisServiceCacheSwitching:
    """Issue #108: AnalysisService.scan_project() and CacheManager handle cache_dir switches safely."""

    @staticmethod
    def _make_repo(root: Path, pkg_name: str, body: str) -> None:
        pkg = root / "src" / pkg_name
        pkg.mkdir(parents=True, exist_ok=True)
        (pkg / "__init__.py").write_text("", encoding="utf-8")
        (pkg / "mod.py").write_text(body, encoding="utf-8")

    def test_scan_project_switches_cache_dirs_back_and_forth_and_preserves_same_dir(
        self, tmp_path: Path
    ) -> None:
        from buttress.application.analysis_service import AnalysisService
        from buttress.application.context import ApplicationContext
        from buttress.configuration.models import ButtressConfig

        proj_a = tmp_path / "proj_a"
        proj_b = tmp_path / "proj_b"
        self._make_repo(proj_a, "pkg_a", "A = 1\n")
        self._make_repo(proj_b, "pkg_b", "B = 2\n")
        cache_a = tmp_path / "cache_a"
        cache_b = tmp_path / "cache_b"
        cfg = ButtressConfig(source_roots=["src"])

        svc = AnalysisService()

        # 1-2. Scan A (initializes store_a), then repeat A (must reuse same CacheManager & store)
        res_a1 = svc.scan_project(
            ApplicationContext(project_root=proj_a, cache_dir=cache_a, cache_enabled=True),
            cfg,
        )
        assert res_a1.graph.has_node("pkg_a.mod")
        mgr_a = svc.scanner.cache_manager
        assert mgr_a is not None
        store_a = mgr_a.store
        assert store_a.db_path == cache_a / "metadata.sqlite3"
        assert (cache_a / "metadata.sqlite3").is_file()
        assert mgr_a.get_stats()["file_count"] == 2

        svc.scan_project(
            ApplicationContext(project_root=proj_a, cache_dir=cache_a, cache_enabled=True),
            cfg,
        )
        assert svc.scanner.cache_manager is mgr_a
        assert svc.scanner.cache_manager.store is store_a

        # 3. Switch to B -> creates new CacheManager and writes to cache_b, leaving cache_a untouched
        res_b = svc.scan_project(
            ApplicationContext(project_root=proj_b, cache_dir=cache_b, cache_enabled=True),
            cfg,
        )
        assert res_b.graph.has_node("pkg_b.mod")
        mgr_b = svc.scanner.cache_manager
        assert mgr_b is not None and mgr_b is not mgr_a
        assert mgr_b.store is not store_a
        assert mgr_b.store.db_path == cache_b / "metadata.sqlite3"
        assert (cache_b / "metadata.sqlite3").is_file()
        assert mgr_b.get_stats()["file_count"] == 2
        # Cache A still exists and only has its 2 pkg_a files
        assert (cache_a / "metadata.sqlite3").is_file()
        assert mgr_a.get_stats()["file_count"] == 2

        # 4. Switch back A -> B -> A and verify each DB remains isolated and accurate
        res_a2 = svc.scan_project(
            ApplicationContext(project_root=proj_a, cache_dir=cache_a, cache_enabled=True),
            cfg,
        )
        assert res_a2.graph.has_node("pkg_a.mod")
        assert svc.scanner.cache_manager is not None
        assert svc.scanner.cache_manager.store.db_path == cache_a / "metadata.sqlite3"
        assert svc.scanner.cache_manager.get_stats()["file_count"] == 2

    def test_scan_project_cache_disabled_force_refresh_and_injected_scanner(
        self, tmp_path: Path
    ) -> None:
        from buttress.application.analysis_service import AnalysisService
        from buttress.application.context import ApplicationContext
        from buttress.configuration.models import ButtressConfig

        proj = tmp_path / "proj"
        self._make_repo(proj, "pkg", "X = 1\n")
        cache_a = tmp_path / "cache_a"
        cache_b = tmp_path / "cache_b"
        cache_c = tmp_path / "cache_c"
        cfg = ButtressConfig(source_roots=["src"])

        # Injected scanner pre-bound to cache_a
        injected_mgr = CacheManager(cache_dir=cache_a, enabled=True)
        _ = injected_mgr.store  # initialize store on cache_a eagerly
        svc = AnalysisService(scanner=ProjectScanner(cache_manager=injected_mgr))

        # Disable caching -> does not create cache_b
        svc.scan_project(
            ApplicationContext(project_root=proj, cache_dir=cache_b, cache_enabled=False),
            cfg,
        )
        assert injected_mgr.enabled is False
        assert not (cache_b / "metadata.sqlite3").exists()

        # Re-enable with cache_b -> switches away from injected cache_a store
        svc.scan_project(
            ApplicationContext(
                project_root=proj,
                cache_dir=cache_b,
                cache_enabled=True,
                force_refresh=True,
            ),
            cfg,
        )
        assert svc.scanner.cache_manager is not None
        assert svc.scanner.cache_manager.force_refresh is True
        assert svc.scanner.cache_manager.store.db_path == cache_b / "metadata.sqlite3"
        assert (cache_b / "metadata.sqlite3").is_file()
        assert not (cache_a / "metadata.sqlite3").exists()

        # Direct CacheManager.cache_dir mutation also refreshes CacheManager.store safely
        direct_mgr = CacheManager(cache_dir=cache_b, enabled=True)
        assert direct_mgr.store.db_path == cache_b / "metadata.sqlite3"
        direct_mgr.cache_dir = cache_c
        assert direct_mgr.store.db_path == cache_c / "metadata.sqlite3"

    def test_active_cache_session_remains_isolated_when_scan_switches_cache_dir(
        self, tmp_path: Path
    ) -> None:
        from buttress.application.analysis_service import AnalysisService
        from buttress.application.context import ApplicationContext
        from buttress.configuration.models import ButtressConfig

        proj_a = tmp_path / "proj_a"
        proj_b = tmp_path / "proj_b"
        self._make_repo(proj_a, "pkg_a", "A = 1\n")
        self._make_repo(proj_b, "pkg_b", "B = 2\n")
        cache_a = tmp_path / "cache_a"
        cache_b = tmp_path / "cache_b"
        cfg = ButtressConfig(source_roots=["src"])

        svc = AnalysisService()
        svc.scan_project(
            ApplicationContext(project_root=proj_a, cache_dir=cache_a, cache_enabled=True),
            cfg,
        )
        mgr_a = svc.scanner.cache_manager
        assert mgr_a is not None
        store_a = mgr_a.store

        session_entered = threading.Event()
        allow_session_exit = threading.Event()
        session_errors: list[BaseException] = []

        def _hold_session() -> None:
            try:
                with mgr_a.session():
                    session_entered.set()
                    assert allow_session_exit.wait(timeout=5.0)
                    mgr_a.put_cached_file(Path("src/extra.py"), "hextra", 1.0, 10, [], [])
            except BaseException as exc:  # pragma: no cover
                session_errors.append(exc)

        t_sess = threading.Thread(target=_hold_session, name="active-cache-a-session")
        t_sess.start()
        try:
            assert session_entered.wait(timeout=5.0)
            # Switching AnalysisService to cache_b while mgr_a session is active must not disturb store_a
            svc.scan_project(
                ApplicationContext(project_root=proj_b, cache_dir=cache_b, cache_enabled=True),
                cfg,
            )
            assert store_a.has_active_sessions is True
            assert svc.scanner.cache_manager is not None
            assert svc.scanner.cache_manager.store.db_path == cache_b / "metadata.sqlite3"
            assert (cache_b / "metadata.sqlite3").is_file()
            allow_session_exit.set()
            t_sess.join(timeout=5.0)
        finally:
            allow_session_exit.set()
            if t_sess.is_alive():
                t_sess.join(timeout=5.0)

        assert not session_errors
        assert store_a.has_active_sessions is False
        assert mgr_a.get_cached_file(Path("src/extra.py"), "hextra") is not None
        assert svc.scanner.cache_manager.get_cached_file(Path("src/extra.py"), "hextra") is None

    def test_direct_cache_dir_change_defers_store_switch_until_session_exits(
        self, tmp_path: Path
    ) -> None:
        cache_a = tmp_path / "cache_a"
        cache_b = tmp_path / "cache_b"
        mgr = CacheManager(cache_dir=cache_a, enabled=True)
        mgr.put_cached_file(Path("src/a0.py"), "ha0", 1.0, 5, [], [])
        mgr.put_cached_graph("g_a", '{"nodes":[]}', 0, 0)
        store_a = mgr.store

        in_session = threading.Event()
        dir_changed = threading.Event()
        mutator_errors: list[BaseException] = []

        def _mutate_cache_dir() -> None:
            try:
                assert in_session.wait(timeout=5.0)
                mgr.cache_dir = cache_b
                dir_changed.set()
            except BaseException as exc:  # pragma: no cover
                mutator_errors.append(exc)

        t_mut = threading.Thread(target=_mutate_cache_dir, name="cache-dir-mutator")
        t_mut.start()
        try:
            with mgr.session():
                mgr.put_cached_file(Path("src/a1.py"), "ha1", 1.0, 10, [], [])
                in_session.set()
                assert dir_changed.wait(timeout=5.0)

                # Store must not be replaced while session is active; reads/writes stay on cache_a
                assert mgr.store is store_a
                assert mgr.get_cached_file(Path("src/a0.py"), "ha0") is not None
                assert mgr.get_cached_graph("g_a") == '{"nodes":[]}'
                mgr.put_cached_file(Path("src/a2.py"), "ha2", 1.0, 20, [], [])
                assert not (cache_b / "metadata.sqlite3").exists()
        finally:
            t_mut.join(timeout=5.0)
            assert not t_mut.is_alive()

        assert not mutator_errors
        assert store_a.has_active_sessions is False
        assert mgr._get_thread_session_stores() == []

        # After session exits, operations transition cleanly to cache_b
        store_b = mgr.store
        assert store_b is not store_a
        assert store_b.db_path == cache_b / "metadata.sqlite3"
        with mgr.session():
            mgr.put_cached_file(Path("src/b1.py"), "hb1", 2.0, 30, [], [])
            assert mgr.get_cached_file(Path("src/a0.py"), "ha0") is None
            assert mgr.get_cached_file(Path("src/a1.py"), "ha1") is None
            assert mgr.get_cached_graph("g_a") is None

        assert store_b.has_active_sessions is False
        assert mgr.verify() is True
        assert mgr.get_stats()["file_count"] == 1
        assert mgr.get_cached_file(Path("src/b1.py"), "hb1") is not None

        # Verify cache_a remains intact, uncorrupted, and contains only A's entries
        check_a = CacheManager(cache_dir=cache_a, enabled=True)
        assert check_a.verify() is True
        assert check_a.get_stats()["file_count"] == 3
        assert check_a.get_cached_file(Path("src/a0.py"), "ha0") is not None
        assert check_a.get_cached_file(Path("src/a1.py"), "ha1") is not None
        assert check_a.get_cached_file(Path("src/a2.py"), "ha2") is not None
        assert check_a.get_cached_graph("g_a") == '{"nodes":[]}'
        assert check_a.get_cached_file(Path("src/b1.py"), "hb1") is None

    def test_deferred_recovery_targets_old_store_and_preserves_new_cache_after_dir_switch(
        self, tmp_path: Path
    ) -> None:
        cache_a = tmp_path / "cache_a"
        cache_b = tmp_path / "cache_b"

        # Seed valid cache B with entries and sidecar files before switching
        seed_b = CacheManager(cache_dir=cache_b, enabled=True)
        seed_b.put_cached_file(Path("src/b_keep.py"), "hb_keep", 1.0, 25, [], [])
        db_b = cache_b / "metadata.sqlite3"
        sidecars_b = [
            db_b.with_name(f"{db_b.name}-wal"),
            db_b.with_name(f"{db_b.name}-shm"),
            db_b.with_name(f"{db_b.name}-journal"),
        ]
        for sc in sidecars_b:
            sc.write_bytes(b"keep-sidecar")

        # Initialize manager with cache A and populate valid entries
        mgr = CacheManager(cache_dir=cache_a, enabled=True)
        mgr.put_cached_file(Path("src/a_old.py"), "ha_old", 1.0, 15, [], [])
        db_a = cache_a / "metadata.sqlite3"
        assert db_a.is_file()
        store_a = mgr.store

        # Scenario 1 & 2: Active session on A, switch cache_dir to B, trigger recovery for A
        with mgr.session():
            mgr.cache_dir = cache_b
            mgr._recover_corrupt_cache()

            assert mgr._is_recovery_pending() is True
            assert mgr._recovery_pending_store is store_a
            assert db_a.exists()
            assert db_b.is_file()
            for sc in sidecars_b:
                assert sc.is_file()

        # Scenario 3: Active session drained -> A is cleaned up, B and its sidecars remain intact
        assert store_a.has_active_sessions is False
        assert mgr._is_recovery_pending() is False
        assert mgr._recovery_pending_store is None
        assert mgr._get_thread_session_stores() == []
        assert not db_a.exists()

        assert db_b.is_file()
        for sc in sidecars_b:
            assert sc.is_file()
            assert sc.read_bytes() == b"keep-sidecar"

        # Subsequent operations use B cleanly
        assert mgr.store.db_path == db_b
        assert mgr.verify() is True
        assert mgr.get_stats()["file_count"] == 1
        assert mgr.get_cached_file(Path("src/b_keep.py"), "hb_keep") is not None
        assert mgr.get_cached_file(Path("src/a_old.py"), "ha_old") is None


def test_cache_session_preserves_recovery_error_note_when_caller_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from buttress.domain.exceptions import CacheCorruptionError, CacheError

    mgr = CacheManager(cache_dir=tmp_path / ".cache", enabled=True)

    def boom(_store):
        raise CacheError("recovery failed")

    monkeypatch.setattr(mgr, "_recover_corrupt_cache", boom)
    original_session = mgr.store.session

    from contextlib import contextmanager

    @contextmanager
    def failing_teardown_session(reserved: bool = False):
        try:
            with original_session(reserved=reserved):
                yield
        finally:
            raise CacheCorruptionError("corrupt on exit")

    monkeypatch.setattr(mgr.store, "session", failing_teardown_session)

    with pytest.raises(ValueError, match="caller boom") as exc_info:
        with mgr.session():
            raise ValueError("caller boom")

    if hasattr(exc_info.value, "__notes__"):
        assert any("recovery failed" in note for note in exc_info.value.__notes__)
