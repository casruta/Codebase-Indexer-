"""CLI entry point for codebase-index."""

from __future__ import annotations

import argparse
import os
import sys

from codebase_indexer.compressor import assign_priorities, compress_to_budget
from codebase_indexer.config import IndexConfig
from codebase_indexer.detectors import detect_projects, detect_vendor_directories
from codebase_indexer.renderer import render
from codebase_indexer.scanner import scan_repo


def _build_config(args: argparse.Namespace) -> IndexConfig:
    """Build IndexConfig from CLI args, with optional .indexconfig overlay."""
    root = os.path.abspath(args.path)

    # Start with defaults
    config = IndexConfig(root_path=root)

    # Load .indexconfig if it exists
    config_file = os.path.join(root, ".indexconfig")
    if os.path.isfile(config_file):
        try:
            file_config = IndexConfig.from_file(config_file)
            # File config provides defaults; CLI args override
            config = file_config
            config.root_path = root
        except Exception as e:
            print(f"Warning: failed to load .indexconfig: {e}", file=sys.stderr)

    # CLI overrides
    if args.max_lines is not None:
        config.max_output_lines = args.max_lines
    if args.exclude:
        config.exclude_patterns = [p.strip() for p in args.exclude.split(",")]
    if args.focus:
        config.focus_dirs = [p.strip() for p in args.focus.split(",")]
    if args.no_gitignore:
        config.respect_gitignore = False
    if args.compression:
        config.compression_mode = args.compression
    if args.output:
        config.output_path = os.path.abspath(args.output)
    if args.verbose:
        config.verbose = True

    return config


def _resolve_db_path(args: argparse.Namespace, config: IndexConfig) -> str:
    return args.db_path or os.path.join(config.root_path, ".codebase", "index.db")


def _resolve_codebase_dir(config: IndexConfig) -> str:
    return os.path.join(config.root_path, ".codebase")


# ── Pipelines ─────────────────────────────────────────────────────────

def _run_markdown_pipeline(config: IndexConfig) -> None:
    """Original pipeline: scan → detect → compress → render markdown."""
    print(f"Scanning: {config.root_path}")
    files = scan_repo(config)
    print(f"  Found {len(files)} files")

    collapsed_dirs, collapsed_prefixes = detect_vendor_directories(
        config.root_path, files, config,
    )
    if collapsed_dirs:
        collapsed_count = sum(d.file_count for d in collapsed_dirs)
        print(f"  Collapsed {len(collapsed_dirs)} vendor dirs ({collapsed_count} files)")

    projects = detect_projects(config.root_path, files)
    print(f"  Detected {len(projects)} projects")

    assign_priorities(files)

    if config.compression_mode != "none":
        budget = config.max_output_lines
        if config.compression_mode == "aggressive":
            budget = min(budget, 1000)
        files = compress_to_budget(files, budget, collapsed_prefixes)

    output = render(config, files, projects, collapsed_dirs, collapsed_prefixes)

    with open(config.output_path, "w", encoding="utf-8") as f:
        f.write(output)

    line_count = output.count("\n") + 1
    print(f"  Written: {config.output_path}")
    print(f"  Output: {line_count} lines | {len(output):,} chars")


def _run_graph_pipeline(config: IndexConfig, db_path: str) -> None:
    """Graph pipeline: scan → extract symbols → resolve edges → store in SQLite."""
    from codebase_indexer.graph.builder import build_graph
    from codebase_indexer.graph.database import GraphDatabase
    from codebase_indexer.session.manager import SessionManager

    print(f"Building dependency graph: {config.root_path}")
    print(f"  Database: {db_path}")

    db = GraphDatabase(db_path)
    try:
        # Check for active session to enable change detection
        mgr = SessionManager(db, _resolve_codebase_dir(config))
        session_id = mgr.get_active()

        if session_id is not None:
            print(f"  Active session: #{session_id} (change detection enabled)")

        stats = build_graph(config, db, session_id=session_id)
        db_stats = db.stats()

        print(f"  Scanned: {stats['files_scanned']} files "
              f"(skipped {stats['files_skipped']} unchanged)")
        if stats.get("changes", 0) > 0:
            print(f"  Detected {stats['changes']} AST-level changes")
        print(f"  Database totals: {db_stats['files']} files, "
              f"{db_stats['symbols']} symbols, {db_stats['edges']} edges")
    finally:
        db.close()


def _run_session_start(config: IndexConfig, db_path: str) -> None:
    from codebase_indexer.graph.database import GraphDatabase
    from codebase_indexer.session.manager import SessionManager

    if not os.path.isfile(db_path):
        print(f"Error: database not found at {db_path}", file=sys.stderr)
        print("Run 'codebase-index --build-graph' first.", file=sys.stderr)
        raise SystemExit(1)

    db = GraphDatabase(db_path)
    try:
        mgr = SessionManager(db, _resolve_codebase_dir(config))
        session_id = mgr.start()
        print(f"Session #{session_id} started.")
        print(f"  Re-run with --build-graph to detect changes.")
        print(f"  Use --observe \"text\" to add notes.")
        print(f"  Use --session-end to finish.")
    finally:
        db.close()


def _run_session_end(config: IndexConfig, db_path: str) -> None:
    from codebase_indexer.graph.database import GraphDatabase
    from codebase_indexer.session.manager import SessionManager
    from codebase_indexer.session.patterns import AntiPatternDetector

    if not os.path.isfile(db_path):
        print("Error: no database found.", file=sys.stderr)
        raise SystemExit(1)

    db = GraphDatabase(db_path)
    try:
        mgr = SessionManager(db, _resolve_codebase_dir(config))
        session_id = mgr.get_active()
        if session_id is None:
            print("No active session to end.")
            return

        # Get observations and check for anti-patterns
        observations = mgr.get_observations(session_id)
        detector = AntiPatternDetector(observations)
        patterns = detector.detect_all()

        mgr.end(session_id)

        print(f"Session #{session_id} ended.")
        print(f"  Observations: {len(observations)}")

        if patterns:
            print(f"  Anti-patterns detected ({len(patterns)}):")
            for p in patterns:
                print(f"    [{p.pattern_type}] {p.description}")
        else:
            print("  No anti-patterns detected.")
    finally:
        db.close()


def _run_observe(config: IndexConfig, db_path: str, text: str) -> None:
    from codebase_indexer.graph.database import GraphDatabase
    from codebase_indexer.session.manager import SessionManager

    if not os.path.isfile(db_path):
        print("Error: no database found.", file=sys.stderr)
        raise SystemExit(1)

    db = GraphDatabase(db_path)
    try:
        mgr = SessionManager(db, _resolve_codebase_dir(config))
        obs_id = mgr.add_observation(text)
        if obs_id is None:
            print("No active session. Run --session-start first.")
        else:
            print(f"Observation #{obs_id} saved.")
    finally:
        db.close()


def _run_check_staleness(config: IndexConfig, db_path: str) -> None:
    from codebase_indexer.graph.database import GraphDatabase
    from codebase_indexer.session.manager import SessionManager

    if not os.path.isfile(db_path):
        print("Error: no database found.", file=sys.stderr)
        raise SystemExit(1)

    db = GraphDatabase(db_path)
    try:
        mgr = SessionManager(db, _resolve_codebase_dir(config))
        stale = mgr.check_staleness()

        if not stale:
            print("No stale observations.")
            return

        print(f"Stale observations ({len(stale)}):")
        for obs in stale:
            symbol = obs.get("symbol_name", "")
            fpath = obs.get("file_path", "")
            context = f" [{symbol}]" if symbol else (f" [{fpath}]" if fpath else "")
            print(f"  #{obs['id']}{context}: {obs['content']}")
            print(f"    [!] Previous context exists but code changed since -- re-evaluate.")
    finally:
        db.close()


def _run_find_bottlenecks(config: IndexConfig, db_path: str) -> None:
    """Print symbols with the highest fan-in."""
    from codebase_indexer.graph.database import GraphDatabase
    from codebase_indexer.graph.metrics import GraphMetrics

    if not os.path.isfile(db_path):
        print(f"Error: database not found at {db_path}", file=sys.stderr)
        print("Run 'codebase-index --build-graph' first.", file=sys.stderr)
        raise SystemExit(1)

    db = GraphDatabase(db_path)
    try:
        gm = GraphMetrics(db)
        summary = gm.codebase_summary()

        print(f"Codebase: {summary.total_symbols} symbols, {summary.total_edges} edges")
        print(f"  Avg fan-in: {summary.avg_fan_in:.2f} | Avg fan-out: {summary.avg_fan_out:.2f}\n")

        bottlenecks = gm.find_bottlenecks(min_fan_in=3, limit=15)
        if bottlenecks:
            print("Bottlenecks (high fan-in -- risky to change):")
            for i, m in enumerate(bottlenecks, 1):
                loc = f" ({m.symbol.file_rel_path})" if m.symbol.file_rel_path else ""
                print(f"  {i:2d}. {m.symbol.qualified_name} "
                      f"[{m.symbol.symbol_type.value}] "
                      f"fan-in={m.fan_in} fan-out={m.fan_out}{loc}")
        else:
            print("No bottlenecks found (no symbol has fan-in >= 3).")

        god_objects = gm.find_god_objects(min_fan_out=5, limit=10)
        if god_objects:
            print("\nGod objects (high fan-out -- doing too much):")
            for i, m in enumerate(god_objects, 1):
                loc = f" ({m.symbol.file_rel_path})" if m.symbol.file_rel_path else ""
                print(f"  {i:2d}. {m.symbol.qualified_name} "
                      f"[{m.symbol.symbol_type.value}] "
                      f"fan-in={m.fan_in} fan-out={m.fan_out}{loc}")
    finally:
        db.close()


def _run_export_dot(config: IndexConfig, db_path: str, output: str) -> None:
    """Export the dependency graph as a DOT file."""
    from codebase_indexer.export.graphviz import export_dot
    from codebase_indexer.graph.database import GraphDatabase

    if not os.path.isfile(db_path):
        print(f"Error: database not found at {db_path}", file=sys.stderr)
        print("Run 'codebase-index --build-graph' first.", file=sys.stderr)
        raise SystemExit(1)

    db = GraphDatabase(db_path)
    try:
        dot = export_dot(db, output_path=output)
        node_count = dot.count('label="')
        edge_count = dot.count("->")
        print(f"Exported graph to {output}")
        print(f"  {node_count} nodes, {edge_count} edges")
        print(f"  Render with: dot -Tpng {output} -o graph.png")
    finally:
        db.close()


def _run_mcp_server(config: IndexConfig, db_path: str) -> None:
    """Launch the MCP server over stdio."""
    if not os.path.isfile(db_path):
        print(f"Error: database not found at {db_path}", file=sys.stderr)
        print("Run 'codebase-index --build-graph' first.", file=sys.stderr)
        raise SystemExit(1)

    os.environ["CODEBASE_INDEX_DB"] = db_path
    os.environ["CODEBASE_INDEX_ROOT"] = config.root_path

    from codebase_indexer.mcp_server.server import run_server
    run_server()


def _print_mcp_config(config: IndexConfig, db_path: str) -> None:
    """Print a .mcp.json snippet for Claude Code integration."""
    import json

    mcp_config = {
        "mcpServers": {
            "codebase-indexer": {
                "command": sys.executable,
                "args": ["-m", "codebase_indexer.mcp_server"],
                "env": {
                    "CODEBASE_INDEX_DB": os.path.abspath(db_path),
                },
            }
        }
    }

    print("Add this to your .mcp.json (or claude_desktop_config.json):\n")
    print(json.dumps(mcp_config, indent=2))


# ── Main ──────────────────────────────────────────────────────────────

def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="codebase-index",
        description="Generate CODEBASE_INDEX.md for AI assistant context.",
    )
    parser.add_argument(
        "path", nargs="?", default=".",
        help="Path to the repository root (default: current directory)",
    )
    parser.add_argument(
        "--max-lines", type=int, default=None,
        help="Maximum output lines (default: 4000)",
    )
    parser.add_argument(
        "--exclude", type=str, default=None,
        help="Comma-separated glob patterns to exclude (e.g. '*.xlsx,plots/*')",
    )
    parser.add_argument(
        "--focus", type=str, default=None,
        help="Comma-separated directories to focus on (index only these)",
    )
    parser.add_argument(
        "--no-gitignore", action="store_true",
        help="Disable .gitignore integration",
    )
    parser.add_argument(
        "--compression", choices=["none", "auto", "aggressive"], default=None,
        help="Compression mode (default: auto)",
    )
    parser.add_argument(
        "-o", "--output", type=str, default=None,
        help="Output file path (default: CODEBASE_INDEX.md in repo root)",
    )
    parser.add_argument(
        "-v", "--verbose", action="store_true",
        help="Show per-file progress during scanning",
    )

    # Graph pipeline flags
    parser.add_argument(
        "--build-graph", action="store_true",
        help="Build a SQLite dependency graph (symbols + cross-file edges)",
    )
    parser.add_argument(
        "--db-path", type=str, default=None,
        help="Path to the graph database (default: .codebase/index.db in repo root)",
    )

    # Session flags
    parser.add_argument(
        "--session-start", action="store_true",
        help="Start a new observation session",
    )
    parser.add_argument(
        "--session-end", action="store_true",
        help="End the active session and show anti-pattern report",
    )
    parser.add_argument(
        "--observe", type=str, default=None, metavar="TEXT",
        help="Add an observation to the active session",
    )
    parser.add_argument(
        "--check-staleness", action="store_true",
        help="Show observations invalidated by code changes",
    )

    # Metrics flags
    parser.add_argument(
        "--find-bottlenecks", action="store_true",
        help="Show symbols with the highest fan-in (most dependents)",
    )
    parser.add_argument(
        "--export-dot", type=str, default=None, metavar="FILE",
        help="Export the dependency graph as a Graphviz DOT file",
    )

    # MCP flags
    parser.add_argument(
        "--serve-mcp", action="store_true",
        help="Start the MCP server (stdio transport) for Claude Code integration",
    )
    parser.add_argument(
        "--generate-mcp-config", action="store_true",
        help="Print a .mcp.json config snippet for Claude Code",
    )

    args = parser.parse_args(argv)
    config = _build_config(args)

    if not os.path.isdir(config.root_path):
        print(f"Error: '{config.root_path}' is not a directory.", file=sys.stderr)
        raise SystemExit(1)

    db_path = _resolve_db_path(args, config)

    # Dispatch to the right pipeline
    if args.serve_mcp:
        _run_mcp_server(config, db_path)
        return
    if args.generate_mcp_config:
        _print_mcp_config(config, db_path)
        return

    if args.session_start:
        _run_session_start(config, db_path)
    elif args.session_end:
        _run_session_end(config, db_path)
    elif args.observe:
        _run_observe(config, db_path, args.observe)
    elif args.check_staleness:
        _run_check_staleness(config, db_path)
    elif args.find_bottlenecks:
        _run_find_bottlenecks(config, db_path)
    elif args.export_dot:
        _run_export_dot(config, db_path, args.export_dot)
    elif args.build_graph:
        _run_graph_pipeline(config, db_path)
    else:
        _run_markdown_pipeline(config)


if __name__ == "__main__":
    main()
