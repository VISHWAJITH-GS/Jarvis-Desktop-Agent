"""
services/file_index/store.py — SQLite WAL + FTS5 trigram persistent file index.

Schema:
  files(id, path UNIQUE, name, ext, parent, size, mtime, is_dir, kind, root, last_opened, open_count)
  files_fts USING fts5(name, parent, content='files', content_rowid='id', tokenize='trigram')
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Iterable, Optional

from services.file_index.provider import FileRecord, SearchQuery
from services.file_index.rules import is_secret_path

_BASE_DIR = Path(__file__).resolve().parent.parent.parent
DEFAULT_DB_PATH = _BASE_DIR / "memory" / "file_index.db"


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _fts_quote(token: str) -> str:
    return '"' + token.replace('"', '""') + '"'


class FileIndexStore:
    """Thread-safe SQLite WAL + FTS5 trigram store for local file metadata."""

    def __init__(self, db_path: Optional[Path] = None):
        self.db_path = Path(db_path) if db_path else DEFAULT_DB_PATH
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._write_lock = threading.Lock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000;")
        return conn

    def _init_db(self) -> None:
        with self._write_lock, self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS files (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    path TEXT NOT NULL UNIQUE,
                    name TEXT NOT NULL,
                    ext TEXT NOT NULL DEFAULT '',
                    parent TEXT NOT NULL DEFAULT '',
                    size INTEGER NOT NULL DEFAULT 0,
                    mtime REAL NOT NULL DEFAULT 0,
                    is_dir INTEGER NOT NULL DEFAULT 0,
                    kind TEXT NOT NULL DEFAULT 'other',
                    root TEXT NOT NULL DEFAULT '',
                    last_opened REAL NOT NULL DEFAULT 0,
                    open_count INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            conn.execute(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS files_fts USING fts5(
                    name,
                    parent,
                    content='files',
                    content_rowid='id',
                    tokenize='trigram'
                )
                """
            )
            conn.execute(
                """
                CREATE TRIGGER IF NOT EXISTS files_ai AFTER INSERT ON files BEGIN
                    INSERT INTO files_fts(rowid, name, parent)
                    VALUES (new.id, new.name, new.parent);
                END;
                """
            )
            conn.execute(
                """
                CREATE TRIGGER IF NOT EXISTS files_ad AFTER DELETE ON files BEGIN
                    INSERT INTO files_fts(files_fts, rowid, name, parent)
                    VALUES ('delete', old.id, old.name, old.parent);
                END;
                """
            )
            conn.execute(
                """
                CREATE TRIGGER IF NOT EXISTS files_au AFTER UPDATE OF name, parent ON files BEGIN
                    INSERT INTO files_fts(files_fts, rowid, name, parent)
                    VALUES ('delete', old.id, old.name, old.parent);
                    INSERT INTO files_fts(rowid, name, parent)
                    VALUES (new.id, new.name, new.parent);
                END;
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_files_ext ON files(ext)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_files_kind ON files(kind)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_files_mtime ON files(mtime DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_files_last_opened ON files(last_opened DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_files_root ON files(root)")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS index_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
                """
            )
            conn.commit()

    def set_meta(self, key: str, value: str) -> None:
        with self._write_lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO index_meta(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )
            conn.commit()

    def get_meta(self, key: str) -> Optional[str]:
        with self._connect() as conn:
            row = conn.execute("SELECT value FROM index_meta WHERE key = ?", (key,)).fetchone()
            return str(row["value"]) if row else None

    def get_last_crawl_ts(self) -> Optional[float]:
        val = self.get_meta("last_crawl_ts")
        if val is None:
            return None
        try:
            return float(val)
        except ValueError:
            return None

    def set_last_crawl_ts(self, ts: Optional[float] = None) -> None:
        self.set_meta("last_crawl_ts", str(ts if ts is not None else time.time()))

    def get_configured_roots(self) -> list[str]:
        raw = self.get_meta("configured_roots")
        if not raw:
            return []
        try:
            data = json.loads(raw)
            return [str(x) for x in data if isinstance(x, str)]
        except Exception:
            return []

    def set_configured_roots(self, roots: list[str]) -> None:
        self.set_meta("configured_roots", json.dumps(list(dict.fromkeys(roots))))

    def count_files(self) -> int:
        with self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS c FROM files").fetchone()
            return int(row["c"]) if row else 0

    def upsert_batch(self, entries: Iterable[tuple[str, str, str, str, int, float, int, str, str]]) -> int:
        """Upsert (path, name, ext, parent, size, mtime, is_dir, kind, root) rows, preserving open stats."""
        filtered = [row for row in entries if not is_secret_path(row[0])]
        if not filtered:
            return 0
        with self._write_lock, self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO files(path, name, ext, parent, size, mtime, is_dir, kind, root)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(path) DO UPDATE SET
                    name=excluded.name,
                    ext=excluded.ext,
                    parent=excluded.parent,
                    size=excluded.size,
                    mtime=excluded.mtime,
                    is_dir=excluded.is_dir,
                    kind=excluded.kind,
                    root=excluded.root
                """,
                filtered,
            )
            conn.commit()
        return len(filtered)

    def delete_path(self, path: str) -> None:
        norm = str(path)
        with self._write_lock, self._connect() as conn:
            conn.execute("DELETE FROM files WHERE path = ?", (norm,))
            conn.commit()

    def delete_missing_under_root(self, root: str, seen_paths: set[str]) -> int:
        """Remove stale rows under a crawled root that no longer exist on disk."""
        with self._write_lock, self._connect() as conn:
            existing = conn.execute("SELECT id, path FROM files WHERE root = ?", (root,)).fetchall()
            stale_ids = [(int(r["id"]),) for r in existing if r["path"] not in seen_paths]
            if stale_ids:
                conn.executemany("DELETE FROM files WHERE id = ?", stale_ids)
                conn.commit()
            return len(stale_ids)

    def purge_secrets(self) -> int:
        """Safety guard: remove any secret paths if present."""
        with self._write_lock, self._connect() as conn:
            rows = conn.execute("SELECT id, path FROM files").fetchall()
            bad_ids = [(int(r["id"]),) for r in rows if is_secret_path(r["path"])]
            if bad_ids:
                conn.executemany("DELETE FROM files WHERE id = ?", bad_ids)
                conn.commit()
            return len(bad_ids)

    def record_open(self, path: str, opened_at: Optional[float] = None) -> None:
        ts = opened_at if opened_at is not None else time.time()
        p = Path(path)
        norm = str(p)
        with self._write_lock, self._connect() as conn:
            cur = conn.execute(
                "UPDATE files SET last_opened = ?, open_count = open_count + 1 WHERE path = ?",
                (ts, norm),
            )
            if cur.rowcount == 0 and p.exists() and not is_secret_path(p):
                try:
                    st = p.stat()
                    ext = "" if p.is_dir() else p.suffix.lower()
                    from services.file_index.rules import classify_kind

                    conn.execute(
                        """
                        INSERT INTO files(path, name, ext, parent, size, mtime, is_dir, kind, root, last_opened, open_count)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
                        """,
                        (
                            norm,
                            p.name,
                            ext,
                            str(p.parent),
                            0 if p.is_dir() else int(st.st_size),
                            float(st.st_mtime),
                            1 if p.is_dir() else 0,
                            classify_kind(ext, p.is_dir()),
                            str(p.parent),
                            ts,
                        ),
                    )
                except Exception:
                    pass
            conn.commit()

    def get_recent(self, limit: int = 20, include_opened_only: bool = False) -> list[FileRecord]:
        lim = max(1, min(int(limit), 100))
        sql = "SELECT * FROM files "
        if include_opened_only:
            sql += "WHERE open_count > 0 ORDER BY last_opened DESC, mtime DESC LIMIT ?"
        else:
            sql += "ORDER BY CASE WHEN last_opened > 0 THEN last_opened ELSE mtime END DESC LIMIT ?"
        with self._connect() as conn:
            rows = conn.execute(sql, (lim,)).fetchall()
        return [self._row_to_record(r) for r in rows]

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> FileRecord:
        return FileRecord(
            id=int(row["id"]),
            path=str(row["path"]),
            name=str(row["name"]),
            ext=str(row["ext"]),
            parent=str(row["parent"]),
            size=int(row["size"]),
            mtime=float(row["mtime"]),
            is_dir=bool(row["is_dir"]),
            kind=str(row["kind"]),
            root=str(row["root"]),
            last_opened=float(row["last_opened"]),
            open_count=int(row["open_count"]),
        )

    @staticmethod
    def _build_filters(query: SearchQuery, table_alias: str = "f") -> tuple[list[str], list[Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        p = f"{table_alias}." if table_alias else ""

        if not query.include_dirs:
            clauses.append(f"{p}is_dir = 0")
        if query.ext:
            ext = query.ext.strip().lower()
            if not ext.startswith("."):
                ext = f".{ext}"
            clauses.append(f"{p}ext = ?")
            params.append(ext)
        if query.kind:
            clauses.append(f"{p}kind = ?")
            params.append(query.kind.strip().lower())
        if query.modified_after is not None:
            clauses.append(f"{p}mtime >= ?")
            params.append(float(query.modified_after))
        if query.modified_before is not None:
            clauses.append(f"{p}mtime <= ?")
            params.append(float(query.modified_before))
        if query.size_min is not None:
            clauses.append(f"{p}size >= ?")
            params.append(int(query.size_min))
        if query.location:
            loc = query.location.strip()
            # Filter if path/parent contains location hint (exact prefix or folder substring)
            clauses.append(f"({p}parent LIKE ? ESCAPE '\\' OR {p}root LIKE ? ESCAPE '\\')")
            like_loc = f"%{_escape_like(loc)}%"
            params.extend([like_loc, like_loc])

        return clauses, params

    def query_candidates(self, query: SearchQuery, max_candidates: int = 400) -> list[FileRecord]:
        """Fetch matching candidates quickly using FTS5 trigram or structured indexes."""
        clauses, filter_params = self._build_filters(query, table_alias="f")
        name_q = (query.name or "").strip()

        with self._connect() as conn:
            if name_q:
                # Extract >=3 char alphanumeric tokens for trigram FTS5
                raw_tokens = [t for t in re.split(r"[\W_]+", name_q) if t]
                tri_tokens = [t for t in raw_tokens if len(t) >= 3]

                rows: list[sqlite3.Row] = []
                if tri_tokens:
                    # Try strict AND of trigram tokens first
                    fts_expr_and = " AND ".join(_fts_quote(t) for t in tri_tokens)
                    where_sql = " AND ".join(["files_fts MATCH ?"] + clauses)
                    sql_and = (
                        "SELECT f.* FROM files_fts "
                        "JOIN files f ON f.id = files_fts.rowid "
                        f"WHERE {where_sql} "
                        "ORDER BY f.last_opened DESC, f.mtime DESC "
                        "LIMIT ?"
                    )
                    try:
                        rows = conn.execute(sql_and, [fts_expr_and, *filter_params, max_candidates]).fetchall()
                    except sqlite3.OperationalError:
                        rows = []

                    # If too few hits and multiple tokens, broaden to OR
                    if len(rows) < 5 and len(tri_tokens) > 1:
                        fts_expr_or = " OR ".join(_fts_quote(t) for t in tri_tokens)
                        try:
                            or_rows = conn.execute(
                                sql_and,
                                [fts_expr_or, *filter_params, max_candidates],
                            ).fetchall()
                            seen_ids = {int(r["id"]) for r in rows}
                            for r in or_rows:
                                if int(r["id"]) not in seen_ids:
                                    rows.append(r)
                        except sqlite3.OperationalError:
                            pass

                # Short-token (<3 chars) or typo fallback
                if not rows:
                    like_clauses = list(clauses)
                    like_params = list(filter_params)
                    like_clauses.append("f.name LIKE ? ESCAPE '\\'")
                    like_params.append(f"%{_escape_like(name_q)}%")
                    where_like = " AND ".join(like_clauses)
                    rows = conn.execute(
                        f"SELECT f.* FROM files f WHERE {where_like} "
                        "ORDER BY f.last_opened DESC, f.mtime DESC LIMIT ?",
                        [*like_params, max_candidates],
                    ).fetchall()

                # Last-resort fuzzy pool for minor typos (e.g. "Resme" -> "Resume")
                if not rows:
                    where_all = ("WHERE " + " AND ".join(clauses)) if clauses else ""
                    rows = conn.execute(
                        f"SELECT f.* FROM files f {where_all} "
                        "ORDER BY f.last_opened DESC, f.mtime DESC LIMIT ?",
                        [*filter_params, max(max_candidates, 1000)],
                    ).fetchall()

                return [self._row_to_record(r) for r in rows]

            # Metadata-only query (no name string)
            where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
            rows = conn.execute(
                f"SELECT f.* FROM files f {where_sql} "
                "ORDER BY CASE WHEN f.last_opened > 0 THEN f.last_opened ELSE f.mtime END DESC LIMIT ?",
                [*filter_params, max_candidates],
            ).fetchall()
            return [self._row_to_record(r) for r in rows]
