"""SQLite-backed storage for the dependency graph."""

from __future__ import annotations

import sqlite3
from dataclasses import asdict
from pathlib import Path

from codebase_indexer.graph.models import (
    DependencyEdge,
    EdgeType,
    FileRecord,
    SymbolNode,
    SymbolType,
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    rel_path TEXT UNIQUE NOT NULL,
    content_hash TEXT NOT NULL,
    size_bytes INTEGER DEFAULT 0,
    file_type TEXT DEFAULT '',
    last_indexed TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    is_stale INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS symbols (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    file_id INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    qualified_name TEXT UNIQUE NOT NULL,
    symbol_type TEXT NOT NULL,
    line_start INTEGER DEFAULT 0,
    line_end INTEGER DEFAULT 0,
    signature TEXT DEFAULT '',
    docstring TEXT DEFAULT '',
    is_public INTEGER DEFAULT 1,
    signature_hash TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS edges (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    from_symbol_id INTEGER NOT NULL REFERENCES symbols(id) ON DELETE CASCADE,
    to_symbol_id INTEGER NOT NULL REFERENCES symbols(id) ON DELETE CASCADE,
    edge_type TEXT NOT NULL,
    line_number INTEGER DEFAULT 0,
    UNIQUE(from_symbol_id, to_symbol_id, edge_type)
);

CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    ended_at TIMESTAMP,
    file_count_at_start INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS observations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER REFERENCES sessions(id),
    symbol_id INTEGER REFERENCES symbols(id) ON DELETE SET NULL,
    file_id INTEGER REFERENCES files(id) ON DELETE SET NULL,
    observation_type TEXT NOT NULL DEFAULT 'note',
    content TEXT NOT NULL,
    is_stale INTEGER DEFAULT 0,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_symbols_file ON symbols(file_id);
CREATE INDEX IF NOT EXISTS idx_symbols_qualified ON symbols(qualified_name);
CREATE INDEX IF NOT EXISTS idx_edges_from ON edges(from_symbol_id);
CREATE INDEX IF NOT EXISTS idx_edges_to ON edges(to_symbol_id);
CREATE INDEX IF NOT EXISTS idx_observations_session ON observations(session_id);
CREATE INDEX IF NOT EXISTS idx_observations_symbol ON observations(symbol_id);
"""


class GraphDatabase:
    """SQLite-backed storage for symbols, edges, and observations."""

    def __init__(self, db_path: str) -> None:
        self._db_path = db_path
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(db_path)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._create_schema()

    def _create_schema(self) -> None:
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    # ── File operations ───────────────────────────────────────────────

    def get_file_hash(self, rel_path: str) -> str | None:
        """Return the stored content hash for a file, or None if not indexed."""
        row = self._conn.execute(
            "SELECT content_hash FROM files WHERE rel_path = ?", (rel_path,)
        ).fetchone()
        return row[0] if row else None

    def upsert_file(self, record: FileRecord) -> int:
        """Insert or update a file record. Returns the file id."""
        self._conn.execute(
            """INSERT INTO files (rel_path, content_hash, size_bytes, file_type, is_stale)
               VALUES (?, ?, ?, ?, 0)
               ON CONFLICT(rel_path) DO UPDATE SET
                   content_hash = excluded.content_hash,
                   size_bytes = excluded.size_bytes,
                   file_type = excluded.file_type,
                   last_indexed = CURRENT_TIMESTAMP,
                   is_stale = 0""",
            (record.rel_path, record.content_hash, record.size_bytes, record.file_type),
        )
        self._conn.commit()
        row = self._conn.execute(
            "SELECT id FROM files WHERE rel_path = ?", (record.rel_path,)
        ).fetchone()
        return row[0]

    def get_file_id(self, rel_path: str) -> int | None:
        row = self._conn.execute(
            "SELECT id FROM files WHERE rel_path = ?", (rel_path,)
        ).fetchone()
        return row[0] if row else None

    def mark_file_stale(self, rel_path: str) -> None:
        self._conn.execute(
            "UPDATE files SET is_stale = 1 WHERE rel_path = ?", (rel_path,)
        )
        self._conn.commit()

    def get_all_file_paths(self) -> set[str]:
        rows = self._conn.execute("SELECT rel_path FROM files").fetchall()
        return {r[0] for r in rows}

    def delete_file(self, rel_path: str) -> None:
        """Remove a file and all its symbols/edges (cascading)."""
        self._conn.execute("DELETE FROM files WHERE rel_path = ?", (rel_path,))
        self._conn.commit()

    # ── Symbol operations ─────────────────────────────────────────────

    def clear_symbols_for_file(self, file_id: int) -> None:
        """Remove all symbols (and their edges) for a file before re-indexing."""
        self._conn.execute("DELETE FROM symbols WHERE file_id = ?", (file_id,))
        self._conn.commit()

    def insert_symbol(self, symbol: SymbolNode, file_id: int) -> int:
        """Insert a symbol. Returns the symbol id."""
        sig_hash = _hash_str(symbol.signature)
        self._conn.execute(
            """INSERT OR REPLACE INTO symbols
               (file_id, name, qualified_name, symbol_type, line_start, line_end,
                signature, docstring, is_public, signature_hash)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                file_id,
                symbol.name,
                symbol.qualified_name,
                symbol.symbol_type.value,
                symbol.line_start,
                symbol.line_end,
                symbol.signature,
                symbol.docstring,
                int(symbol.is_public),
                sig_hash,
            ),
        )
        self._conn.commit()
        row = self._conn.execute(
            "SELECT id FROM symbols WHERE qualified_name = ?",
            (symbol.qualified_name,),
        ).fetchone()
        return row[0]

    def get_symbol_id(self, qualified_name: str) -> int | None:
        row = self._conn.execute(
            "SELECT id FROM symbols WHERE qualified_name = ?", (qualified_name,)
        ).fetchone()
        return row[0] if row else None

    def get_symbol_by_id(self, symbol_id: int) -> SymbolNode | None:
        row = self._conn.execute(
            """SELECT s.id, s.name, s.qualified_name, s.symbol_type,
                      s.line_start, s.line_end, s.signature, s.docstring,
                      s.is_public, s.file_id, f.rel_path
               FROM symbols s JOIN files f ON s.file_id = f.id
               WHERE s.id = ?""",
            (symbol_id,),
        ).fetchone()
        if row is None:
            return None
        return SymbolNode(
            id=row[0], name=row[1], qualified_name=row[2],
            symbol_type=SymbolType(row[3]),
            line_start=row[4], line_end=row[5],
            signature=row[6], docstring=row[7],
            is_public=bool(row[8]), file_id=row[9],
            file_rel_path=row[10],
        )

    def get_symbols_by_file(self, file_id: int) -> list[SymbolNode]:
        rows = self._conn.execute(
            """SELECT id, name, qualified_name, symbol_type, line_start, line_end,
                      signature, docstring, is_public
               FROM symbols WHERE file_id = ?""",
            (file_id,),
        ).fetchall()
        return [
            SymbolNode(
                id=r[0],
                name=r[1],
                qualified_name=r[2],
                symbol_type=SymbolType(r[3]),
                file_rel_path="",  # caller can fill in
                line_start=r[4],
                line_end=r[5],
                signature=r[6],
                docstring=r[7],
                is_public=bool(r[8]),
                file_id=file_id,
            )
            for r in rows
        ]

    def find_symbols(self, pattern: str) -> list[SymbolNode]:
        """Find symbols whose qualified_name matches a LIKE pattern."""
        rows = self._conn.execute(
            """SELECT s.id, s.name, s.qualified_name, s.symbol_type,
                      s.line_start, s.line_end, s.signature, s.docstring,
                      s.is_public, s.file_id, f.rel_path
               FROM symbols s JOIN files f ON s.file_id = f.id
               WHERE s.qualified_name LIKE ?""",
            (f"%{pattern}%",),
        ).fetchall()
        return [
            SymbolNode(
                id=r[0], name=r[1], qualified_name=r[2],
                symbol_type=SymbolType(r[3]),
                line_start=r[4], line_end=r[5],
                signature=r[6], docstring=r[7],
                is_public=bool(r[8]), file_id=r[9],
                file_rel_path=r[10],
            )
            for r in rows
        ]

    # ── Edge operations ───────────────────────────────────────────────

    def insert_edge(self, edge: DependencyEdge) -> None:
        """Insert an edge, ignoring duplicates."""
        self._conn.execute(
            """INSERT OR IGNORE INTO edges
               (from_symbol_id, to_symbol_id, edge_type, line_number)
               VALUES (?, ?, ?, ?)""",
            (edge.from_symbol_id, edge.to_symbol_id, edge.edge_type.value, edge.line_number),
        )
        self._conn.commit()

    def get_edges_from(self, symbol_id: int) -> list[DependencyEdge]:
        rows = self._conn.execute(
            "SELECT id, from_symbol_id, to_symbol_id, edge_type, line_number "
            "FROM edges WHERE from_symbol_id = ?",
            (symbol_id,),
        ).fetchall()
        return [
            DependencyEdge(
                id=r[0], from_symbol_id=r[1], to_symbol_id=r[2],
                edge_type=EdgeType(r[3]), line_number=r[4],
            )
            for r in rows
        ]

    def get_edges_to(self, symbol_id: int) -> list[DependencyEdge]:
        rows = self._conn.execute(
            "SELECT id, from_symbol_id, to_symbol_id, edge_type, line_number "
            "FROM edges WHERE to_symbol_id = ?",
            (symbol_id,),
        ).fetchall()
        return [
            DependencyEdge(
                id=r[0], from_symbol_id=r[1], to_symbol_id=r[2],
                edge_type=EdgeType(r[3]), line_number=r[4],
            )
            for r in rows
        ]

    def clear_edges_from_file(self, file_id: int) -> None:
        """Remove all edges originating from symbols in a given file."""
        self._conn.execute(
            "DELETE FROM edges WHERE from_symbol_id IN "
            "(SELECT id FROM symbols WHERE file_id = ?)",
            (file_id,),
        )
        self._conn.commit()

    # ── Session operations ─────────────────────────────────────────────

    def start_session(self) -> int:
        """Create a new session. Returns the session id."""
        file_count = self._conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
        cursor = self._conn.execute(
            "INSERT INTO sessions (file_count_at_start) VALUES (?)",
            (file_count,),
        )
        self._conn.commit()
        return cursor.lastrowid

    def end_session(self, session_id: int) -> None:
        self._conn.execute(
            "UPDATE sessions SET ended_at = CURRENT_TIMESTAMP WHERE id = ?",
            (session_id,),
        )
        self._conn.commit()

    def get_active_session(self) -> int | None:
        """Return the most recent session that hasn't been ended, or None."""
        row = self._conn.execute(
            "SELECT id FROM sessions WHERE ended_at IS NULL ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return row[0] if row else None

    def get_session_info(self, session_id: int) -> dict | None:
        row = self._conn.execute(
            "SELECT id, started_at, ended_at, file_count_at_start FROM sessions WHERE id = ?",
            (session_id,),
        ).fetchone()
        if row is None:
            return None
        return {
            "id": row[0], "started_at": row[1],
            "ended_at": row[2], "file_count_at_start": row[3],
        }

    def get_latest_session_id(self) -> int | None:
        """Return the ID of the most recent session (active or ended)."""
        row = self._conn.execute(
            "SELECT id FROM sessions ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return row[0] if row else None

    # ── Observation operations ────────────────────────────────────────

    def add_observation(
        self,
        session_id: int,
        content: str,
        observation_type: str = "note",
        symbol_id: int | None = None,
        file_id: int | None = None,
    ) -> int:
        cursor = self._conn.execute(
            """INSERT INTO observations
               (session_id, symbol_id, file_id, observation_type, content)
               VALUES (?, ?, ?, ?, ?)""",
            (session_id, symbol_id, file_id, observation_type, content),
        )
        self._conn.commit()
        return cursor.lastrowid

    def get_observations(
        self, session_id: int | None = None, include_stale: bool = True,
    ) -> list[dict]:
        """Return observations, optionally filtered by session."""
        query = """
            SELECT o.id, o.session_id, o.symbol_id, o.file_id,
                   o.observation_type, o.content, o.is_stale, o.created_at,
                   s.qualified_name, f.rel_path
            FROM observations o
            LEFT JOIN symbols s ON o.symbol_id = s.id
            LEFT JOIN files f ON o.file_id = f.id
        """
        params: list = []
        conditions: list[str] = []

        if session_id is not None:
            conditions.append("o.session_id = ?")
            params.append(session_id)
        if not include_stale:
            conditions.append("o.is_stale = 0")

        if conditions:
            query += " WHERE " + " AND ".join(conditions)
        query += " ORDER BY o.created_at"

        rows = self._conn.execute(query, params).fetchall()
        return [
            {
                "id": r[0], "session_id": r[1], "symbol_id": r[2],
                "file_id": r[3], "observation_type": r[4], "content": r[5],
                "is_stale": bool(r[6]), "created_at": r[7],
                "symbol_name": r[8], "file_path": r[9],
            }
            for r in rows
        ]

    def mark_observations_stale_for_symbol(self, symbol_id: int) -> int:
        """Mark all observations linked to a symbol as stale. Returns count."""
        cursor = self._conn.execute(
            "UPDATE observations SET is_stale = 1 WHERE symbol_id = ? AND is_stale = 0",
            (symbol_id,),
        )
        self._conn.commit()
        return cursor.rowcount

    def mark_observations_stale_for_file(self, file_id: int) -> int:
        """Mark all observations linked to a file as stale. Returns count."""
        cursor = self._conn.execute(
            "UPDATE observations SET is_stale = 1 WHERE file_id = ? AND is_stale = 0",
            (file_id,),
        )
        self._conn.commit()
        return cursor.rowcount

    def get_stale_observations(self) -> list[dict]:
        """Return all stale observations."""
        return self.get_observations(include_stale=True)

    def get_symbol_signature_hash(self, symbol_id: int) -> str | None:
        row = self._conn.execute(
            "SELECT signature_hash FROM symbols WHERE id = ?", (symbol_id,)
        ).fetchone()
        return row[0] if row else None

    # ── File modification tracking (for session watcher) ──────────────

    def get_file_symbols_with_hashes(self, file_id: int) -> list[dict]:
        """Return symbols with their signature hashes for change detection."""
        rows = self._conn.execute(
            """SELECT id, qualified_name, signature, signature_hash
               FROM symbols WHERE file_id = ?""",
            (file_id,),
        ).fetchall()
        return [
            {"id": r[0], "qualified_name": r[1], "signature": r[2], "signature_hash": r[3]}
            for r in rows
        ]

    # ── Metrics queries ─────────────────────────────────────────────────

    def count_edges_by_symbol(self) -> list[dict]:
        """Return fan-in and fan-out for every symbol, ordered by total."""
        rows = self._conn.execute("""
            SELECT
                s.id,
                s.qualified_name,
                s.symbol_type,
                COALESCE(fi.cnt, 0) AS fan_in,
                COALESCE(fo.cnt, 0) AS fan_out
            FROM symbols s
            LEFT JOIN (
                SELECT to_symbol_id AS sid, COUNT(*) AS cnt
                FROM edges GROUP BY to_symbol_id
            ) fi ON fi.sid = s.id
            LEFT JOIN (
                SELECT from_symbol_id AS sid, COUNT(*) AS cnt
                FROM edges GROUP BY from_symbol_id
            ) fo ON fo.sid = s.id
            ORDER BY (COALESCE(fi.cnt, 0) + COALESCE(fo.cnt, 0)) DESC
        """).fetchall()
        return [
            {
                "symbol_id": r[0], "qualified_name": r[1],
                "symbol_type": r[2], "fan_in": r[3], "fan_out": r[4],
            }
            for r in rows
        ]

    def count_edges_for_symbol(self, symbol_id: int) -> dict:
        """Return fan-in, fan-out, and edge-type breakdown for one symbol."""
        fan_in = self._conn.execute(
            "SELECT COUNT(*) FROM edges WHERE to_symbol_id = ?", (symbol_id,)
        ).fetchone()[0]
        fan_out = self._conn.execute(
            "SELECT COUNT(*) FROM edges WHERE from_symbol_id = ?", (symbol_id,)
        ).fetchone()[0]

        by_type: dict[str, int] = {}
        for row in self._conn.execute(
            "SELECT edge_type, COUNT(*) FROM edges "
            "WHERE to_symbol_id = ? OR from_symbol_id = ? "
            "GROUP BY edge_type",
            (symbol_id, symbol_id),
        ).fetchall():
            by_type[row[0]] = row[1]

        return {"fan_in": fan_in, "fan_out": fan_out, "by_type": by_type}

    # ── Stats ─────────────────────────────────────────────────────────

    def stats(self) -> dict[str, int]:
        file_count = self._conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
        symbol_count = self._conn.execute("SELECT COUNT(*) FROM symbols").fetchone()[0]
        edge_count = self._conn.execute("SELECT COUNT(*) FROM edges").fetchone()[0]
        obs_count = self._conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0]
        session_count = self._conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
        return {
            "files": file_count, "symbols": symbol_count,
            "edges": edge_count, "observations": obs_count,
            "sessions": session_count,
        }


def _hash_str(s: str) -> str:
    import hashlib
    return hashlib.sha256(s.encode()).hexdigest()[:16]
