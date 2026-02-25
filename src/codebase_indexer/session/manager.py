"""Session lifecycle management.

A session represents a working period (e.g. one Claude Code conversation).
The manager handles:
  - Starting/ending sessions
  - Persisting the active session id to disk
  - Adding observations (manual or auto-generated)
  - Detecting stale observations after code changes
"""

from __future__ import annotations

import os
from pathlib import Path

from codebase_indexer.graph.database import GraphDatabase


_SESSION_FILE = "current_session.txt"


class SessionManager:
    """Manage session lifecycle and observations."""

    def __init__(self, db: GraphDatabase, codebase_dir: str) -> None:
        self._db = db
        self._codebase_dir = codebase_dir  # path to .codebase/

    # ── Session lifecycle ─────────────────────────────────────────────

    def start(self) -> int:
        """Start a new session. Returns the session id."""
        # End any active session first
        active = self._db.get_active_session()
        if active is not None:
            self._db.end_session(active)

        session_id = self._db.start_session()
        self._write_session_file(session_id)
        return session_id

    def end(self, session_id: int | None = None) -> int | None:
        """End a session. Returns the session id that was ended, or None."""
        sid = session_id or self._read_session_file()
        if sid is None:
            sid = self._db.get_active_session()
        if sid is None:
            return None

        self._db.end_session(sid)
        self._remove_session_file()
        return sid

    def get_active(self) -> int | None:
        """Return the currently active session id, or None."""
        sid = self._read_session_file()
        if sid is not None:
            return sid
        return self._db.get_active_session()

    # ── Observations ──────────────────────────────────────────────────

    def add_observation(
        self,
        content: str,
        observation_type: str = "note",
        symbol_name: str | None = None,
        file_path: str | None = None,
    ) -> int | None:
        """Add an observation to the active session.

        Optionally link it to a symbol (by qualified name) or file (by rel_path).
        Returns the observation id, or None if no active session.
        """
        session_id = self.get_active()
        if session_id is None:
            return None

        symbol_id = None
        file_id = None

        if symbol_name:
            symbol_id = self._db.get_symbol_id(symbol_name)
        if file_path:
            file_id = self._db.get_file_id(file_path)

        return self._db.add_observation(
            session_id=session_id,
            content=content,
            observation_type=observation_type,
            symbol_id=symbol_id,
            file_id=file_id,
        )

    def get_observations(self, session_id: int | None = None) -> list[dict]:
        """Get observations for a session (or all if None)."""
        return self._db.get_observations(session_id=session_id)

    # ── Staleness ─────────────────────────────────────────────────────

    def check_staleness(self) -> list[dict]:
        """Return all stale observations (code changed since observation was made)."""
        stale = [
            obs for obs in self._db.get_observations(include_stale=True)
            if obs["is_stale"]
        ]
        return stale

    def mark_stale_for_changed_file(self, file_id: int) -> int:
        """Mark observations linked to a file as stale. Returns count."""
        count = self._db.mark_observations_stale_for_file(file_id)
        # Also mark observations for all symbols in this file
        symbols = self._db.get_symbols_by_file(file_id)
        for sym in symbols:
            if sym.id is not None:
                count += self._db.mark_observations_stale_for_symbol(sym.id)
        return count

    # ── Session file persistence ──────────────────────────────────────

    def _session_file_path(self) -> str:
        return os.path.join(self._codebase_dir, _SESSION_FILE)

    def _write_session_file(self, session_id: int) -> None:
        Path(self._codebase_dir).mkdir(parents=True, exist_ok=True)
        with open(self._session_file_path(), "w") as f:
            f.write(str(session_id))

    def _read_session_file(self) -> int | None:
        path = self._session_file_path()
        if not os.path.isfile(path):
            return None
        try:
            with open(path) as f:
                return int(f.read().strip())
        except (ValueError, OSError):
            return None

    def _remove_session_file(self) -> None:
        path = self._session_file_path()
        if os.path.isfile(path):
            os.remove(path)
