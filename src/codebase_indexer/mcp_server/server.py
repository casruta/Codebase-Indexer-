"""FastMCP server exposing codebase graph queries as tools.

Reads DB_PATH and ROOT_PATH from environment variables set by the
CLI launcher or MCP config.
"""

from __future__ import annotations

import os

from mcp.server.fastmcp import FastMCP

from codebase_indexer.graph.database import GraphDatabase
from codebase_indexer.mcp_server.formatters import ContextFormatter
from codebase_indexer.mcp_server.query_engine import GraphQueryEngine

# ── Server setup ─────────────────────────────────────────────────────

mcp = FastMCP(
    "codebase-indexer",
    instructions="Token-budgeted codebase context from a dependency graph.",
)

_formatter = ContextFormatter()


def _get_engine() -> GraphQueryEngine:
    """Lazily open the database and return a query engine."""
    db_path = os.environ.get("CODEBASE_INDEX_DB", "")
    if not db_path or not os.path.isfile(db_path):
        raise RuntimeError(
            f"Database not found at '{db_path}'. "
            "Set CODEBASE_INDEX_DB to the path of your index.db."
        )
    db = GraphDatabase(db_path)
    return GraphQueryEngine(db)


def _get_db() -> GraphDatabase:
    """Open a raw database connection for session queries."""
    db_path = os.environ.get("CODEBASE_INDEX_DB", "")
    if not db_path or not os.path.isfile(db_path):
        raise RuntimeError(
            f"Database not found at '{db_path}'. "
            "Set CODEBASE_INDEX_DB to the path of your index.db."
        )
    return GraphDatabase(db_path)


# ── Tools ────────────────────────────────────────────────────────────

@mcp.tool()
def query_context(
    symbol: str,
    depth: int = 2,
    max_tokens: int = 2400,
) -> str:
    """Get token-budgeted context around a symbol.

    Performs a BFS from the symbol through the dependency graph,
    collecting definitions, signatures, and relationships until the
    token budget is reached.

    Args:
        symbol: Qualified name or substring to search for.
        depth: Maximum BFS hops from the starting symbol (default 2).
        max_tokens: Approximate token budget for the response (default 2400).
    """
    engine = _get_engine()
    result = engine.subgraph_bfs(symbol, depth=depth, max_tokens=max_tokens)
    return _formatter.format_subgraph(result)


@mcp.tool()
def get_dependencies(
    symbol: str,
    direction: str = "both",
) -> str:
    """List direct dependencies of a symbol.

    Args:
        symbol: Qualified name or substring to search for.
        direction: "upstream" (what this depends on), "downstream"
                   (what depends on this), or "both" (default).
    """
    if direction not in ("upstream", "downstream", "both"):
        return f"Invalid direction '{direction}'. Use upstream, downstream, or both."
    engine = _get_engine()
    result = engine.get_dependencies(symbol, direction=direction)
    return _formatter.format_dependencies(result)


@mcp.tool()
def get_callers(function: str) -> str:
    """Find all call sites for a function or method.

    Args:
        function: Qualified name or substring of the function to look up.
    """
    engine = _get_engine()
    result = engine.get_callers(function)
    return _formatter.format_callers(result)


@mcp.tool()
def find_symbol(pattern: str) -> str:
    """Search for symbols matching a name pattern.

    Args:
        pattern: Substring to match against qualified symbol names.
    """
    engine = _get_engine()
    symbols = engine.find_symbols(pattern)
    return _formatter.format_symbol_list(symbols)


@mcp.tool()
def explain_connection(from_symbol: str, to_symbol: str) -> str:
    """Show the shortest dependency path between two symbols.

    Args:
        from_symbol: Starting symbol (qualified name or substring).
        to_symbol: Target symbol (qualified name or substring).
    """
    engine = _get_engine()
    result = engine.find_path(from_symbol, to_symbol)
    return _formatter.format_path(result)


@mcp.tool()
def get_session_notes(session_id: int | None = None) -> str:
    """Retrieve observations from the current or a specific session.

    Args:
        session_id: Session ID to query. If omitted, uses the most
                    recent active session.
    """
    db = _get_db()
    try:
        if session_id is None:
            # Try active session first, then most recent
            session_id = db.get_active_session()
            if session_id is None:
                session_id = db.get_latest_session_id()
                if session_id is None:
                    return "No sessions found."

        observations = db.get_observations(session_id)
        return _formatter.format_observations(observations)
    finally:
        db.close()


@mcp.tool()
def get_stale_observations() -> str:
    """List observations that have been invalidated by code changes.

    These observations reference symbols or files that changed since
    the observation was recorded, and may need re-evaluation.
    """
    db = _get_db()
    try:
        stale = db.get_stale_observations()
        if not stale:
            return "No stale observations."

        lines = ["## Stale Observations\n"]
        lines.append("_These observations reference code that changed "
                      "since they were recorded._\n")
        for obs in stale:
            symbol = obs.get("symbol_name", "")
            fpath = obs.get("file_path", "")
            context = (f" (`{symbol}`)" if symbol
                       else (f" (`{fpath}`)" if fpath else ""))
            lines.append(
                f"- [{obs['observation_type']}]{context}: {obs['content']}"
            )
        return "\n".join(lines)
    finally:
        db.close()


@mcp.tool()
def get_metrics(symbol: str) -> str:
    """Get connectivity metrics for a symbol (fan-in, fan-out, coupling).

    Args:
        symbol: Qualified name or substring to search for.
    """
    from codebase_indexer.graph.metrics import GraphMetrics

    db = _get_db()
    try:
        gm = GraphMetrics(db)
        metrics = gm.symbol_metrics(symbol)
        if metrics is None:
            return f"Symbol '{symbol}' not found."
        return _formatter.format_symbol_metrics(metrics)
    finally:
        db.close()


@mcp.tool()
def find_bottlenecks(min_fan_in: int = 5, limit: int = 10) -> str:
    """Find high fan-in symbols that are risky to change.

    Bottlenecks are symbols with many dependents. Changing them
    has a large blast radius.

    Args:
        min_fan_in: Minimum inbound edges to qualify (default 5).
        limit: Maximum results to return (default 10).
    """
    from codebase_indexer.graph.metrics import GraphMetrics

    db = _get_db()
    try:
        gm = GraphMetrics(db)
        results = gm.find_bottlenecks(min_fan_in=min_fan_in, limit=limit)
        return _formatter.format_bottleneck_list(results, "Bottlenecks (high fan-in)")
    finally:
        db.close()


def run_server() -> None:
    """Start the MCP server (stdio transport)."""
    mcp.run()
