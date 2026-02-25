"""AST-level file change detection.

Compares symbol snapshots before and after a re-index to detect
granular changes: signature modifications, symbol additions/removals.
Automatically generates observations and marks linked data as stale.
"""

from __future__ import annotations

from dataclasses import dataclass

from codebase_indexer.graph.database import GraphDatabase, _hash_str


@dataclass
class Change:
    """One detected change at the symbol level."""

    change_type: str  # 'symbol_added', 'symbol_removed', 'signature_changed'
    symbol_name: str
    file_rel_path: str
    old_value: str | None = None
    new_value: str | None = None
    line_number: int = 0


class FileWatcher:
    """Detect AST-level changes by comparing pre/post symbol snapshots.

    Usage:
        watcher = FileWatcher(db)
        snapshot = watcher.snapshot_file(file_id)
        # ... re-index happens ...
        changes = watcher.detect_changes(file_id, snapshot)
    """

    def __init__(self, db: GraphDatabase) -> None:
        self._db = db

    def snapshot_file(self, file_id: int) -> list[dict]:
        """Take a snapshot of a file's symbols before re-indexing."""
        return self._db.get_file_symbols_with_hashes(file_id)

    def detect_changes(
        self,
        file_id: int,
        old_snapshot: list[dict],
        file_rel_path: str = "",
    ) -> list[Change]:
        """Compare current symbols against a previous snapshot.

        Returns a list of granular changes.
        """
        new_snapshot = self._db.get_file_symbols_with_hashes(file_id)

        old_by_name = {s["qualified_name"]: s for s in old_snapshot}
        new_by_name = {s["qualified_name"]: s for s in new_snapshot}

        changes: list[Change] = []

        # Symbols removed
        for name, old_sym in old_by_name.items():
            if name not in new_by_name:
                changes.append(Change(
                    change_type="symbol_removed",
                    symbol_name=name,
                    file_rel_path=file_rel_path,
                    old_value=old_sym["signature"],
                ))

        # Symbols added
        for name, new_sym in new_by_name.items():
            if name not in old_by_name:
                changes.append(Change(
                    change_type="symbol_added",
                    symbol_name=name,
                    file_rel_path=file_rel_path,
                    new_value=new_sym["signature"],
                ))

        # Signature changes
        for name in old_by_name.keys() & new_by_name.keys():
            old_hash = old_by_name[name]["signature_hash"]
            new_hash = new_by_name[name]["signature_hash"]
            if old_hash != new_hash:
                changes.append(Change(
                    change_type="signature_changed",
                    symbol_name=name,
                    file_rel_path=file_rel_path,
                    old_value=old_by_name[name]["signature"],
                    new_value=new_by_name[name]["signature"],
                ))

        return changes

    def apply_staleness(
        self,
        changes: list[Change],
        session_id: int | None = None,
    ) -> int:
        """Mark observations as stale based on detected changes.

        Also auto-generates observations describing what changed.
        Returns total observations marked stale.
        """
        stale_count = 0

        for change in changes:
            # Mark linked observations as stale
            symbol_id = self._db.get_symbol_id(change.symbol_name)
            if symbol_id is not None:
                stale_count += self._db.mark_observations_stale_for_symbol(symbol_id)

            # Auto-generate change observation if session is active
            if session_id is not None:
                description = _describe_change(change)
                file_id = None
                if change.file_rel_path:
                    file_id = self._db.get_file_id(change.file_rel_path)

                self._db.add_observation(
                    session_id=session_id,
                    content=description,
                    observation_type="change",
                    symbol_id=symbol_id,
                    file_id=file_id,
                )

        return stale_count


def _describe_change(change: Change) -> str:
    """Generate a human-readable description of a change."""
    if change.change_type == "symbol_added":
        return f"Added: `{change.symbol_name}` ({change.new_value or 'no signature'})"

    if change.change_type == "symbol_removed":
        return f"Removed: `{change.symbol_name}` ({change.old_value or 'no signature'})"

    if change.change_type == "signature_changed":
        return (
            f"Signature changed: `{change.symbol_name}` — "
            f"`{change.old_value}` → `{change.new_value}`"
        )

    return f"{change.change_type}: `{change.symbol_name}`"
