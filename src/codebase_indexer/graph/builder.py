"""Orchestrates the graph-building pipeline.

Performs a two-pass analysis:
  Pass 1 — Scan files, compute hashes, extract symbols (incremental)
  Pass 2 — Resolve cross-file references, insert edges

Supports Python (via ast) and JS/TS (via tree-sitter) through
the analyzer factory.
"""

from __future__ import annotations

import os

from codebase_indexer.config import IndexConfig, SKIP_DIRS
from codebase_indexer.graph.analyzer_factory import create_analyzer, is_analyzable
from codebase_indexer.graph.database import GraphDatabase
from codebase_indexer.graph.models import FileRecord
from codebase_indexer.scanner import compute_file_hash


def build_graph(
    config: IndexConfig,
    db: GraphDatabase,
    session_id: int | None = None,
) -> dict[str, int]:
    """Build (or incrementally update) the dependency graph.

    If *session_id* is provided, AST-level changes are detected and
    linked observations are automatically marked stale.

    Returns a stats dict: {files_scanned, files_skipped, symbols, edges, changes}.
    """
    from codebase_indexer.session.watcher import FileWatcher

    stats = {
        "files_scanned": 0, "files_skipped": 0,
        "symbols": 0, "edges": 0, "changes": 0,
    }

    watcher = FileWatcher(db) if session_id is not None else None

    # Collect all analyzable files (Python + JS/TS)
    source_files = _collect_source_files(config)

    if config.verbose:
        print(f"  Found {len(source_files)} source files for graph analysis")

    # Detect removed files
    indexed_paths = db.get_all_file_paths()
    current_paths = {rel for rel, _ in source_files}
    for removed in indexed_paths - current_paths:
        db.delete_file(removed)

    # ── Pass 1: extract symbols (incremental) ─────────────────────────
    analyzers: dict[str, object] = {}  # rel_path → analyzer (SymbolAnalyzer protocol)

    for rel_path, abs_path in source_files:
        content_hash = compute_file_hash(abs_path)
        stored_hash = db.get_file_hash(rel_path)

        if stored_hash == content_hash:
            stats["files_skipped"] += 1
            continue

        stats["files_scanned"] += 1
        if config.verbose:
            print(f"    Indexing: {rel_path}")

        try:
            with open(abs_path, encoding="utf-8", errors="replace") as f:
                source = f.read()
        except OSError:
            continue

        ext = os.path.splitext(rel_path)[1].lower()
        size = len(source.encode("utf-8", errors="replace"))

        # Snapshot existing symbols before re-indexing (for change detection)
        file_id_before = db.get_file_id(rel_path)
        old_snapshot = None
        if watcher and file_id_before is not None:
            old_snapshot = watcher.snapshot_file(file_id_before)
            # Mark observations stale BEFORE clearing symbols (cascade would NULL them)
            if old_snapshot:
                for sym_info in old_snapshot:
                    db.mark_observations_stale_for_symbol(sym_info["id"])
                db.mark_observations_stale_for_file(file_id_before)

        # Upsert file record
        file_record = FileRecord(
            rel_path=rel_path,
            content_hash=content_hash,
            size_bytes=size,
            file_type=ext,
        )
        file_id = db.upsert_file(file_record)

        # Clear old symbols/edges for this file
        db.clear_symbols_for_file(file_id)
        db.clear_edges_from_file(file_id)

        # Create language-specific analyzer
        analyzer = create_analyzer(source, rel_path, ext)
        if analyzer is None:
            continue

        symbols = analyzer.extract_symbols()
        for sym in symbols:
            db.insert_symbol(sym, file_id)
            stats["symbols"] += 1

        analyzers[rel_path] = analyzer

        # Record granular change observations
        if watcher and old_snapshot is not None:
            changes = watcher.detect_changes(file_id, old_snapshot, rel_path)
            if changes:
                stats["changes"] += len(changes)
                # Generate change observation entries (but staleness already applied above)
                for c in changes:
                    if session_id is not None:
                        from codebase_indexer.session.watcher import _describe_change
                        new_sym_id = db.get_symbol_id(c.symbol_name)
                        db.add_observation(
                            session_id=session_id,
                            content=_describe_change(c),
                            observation_type="change",
                            symbol_id=new_sym_id,
                            file_id=file_id,
                        )
                    if config.verbose:
                        print(f"      Change: {c.change_type} {c.symbol_name}")

    # ── Pass 2: resolve cross-file edges ──────────────────────────────

    def resolve_fn(qualified_name: str) -> int | None:
        return db.get_symbol_id(qualified_name)

    for rel_path, analyzer in analyzers.items():
        edges = analyzer.extract_edges(resolve_fn)
        for edge in edges:
            db.insert_edge(edge)
            stats["edges"] += 1

    return stats


def _collect_source_files(config: IndexConfig) -> list[tuple[str, str]]:
    """Walk the repo and return (rel_path, abs_path) for all analyzable files."""
    root = config.root_path
    results: list[tuple[str, str]] = []

    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)

        rel_dir = os.path.relpath(dirpath, root)
        if rel_dir == ".":
            rel_dir = ""

        if config.focus_dirs:
            if rel_dir and not any(
                rel_dir == fd or rel_dir.startswith(fd + os.sep)
                for fd in config.focus_dirs
            ):
                dirnames.clear()
                continue

        for fname in sorted(filenames):
            ext = os.path.splitext(fname)[1].lower()
            if not is_analyzable(ext):
                continue

            abs_path = os.path.join(dirpath, fname)
            rel_path = os.path.join(rel_dir, fname) if rel_dir else fname
            results.append((rel_path, abs_path))

    return results
