"""Format query results as compact markdown for Claude."""

from __future__ import annotations

from typing import TYPE_CHECKING

from codebase_indexer.graph.models import EdgeType, SymbolNode, SymbolType
from codebase_indexer.mcp_server.query_engine import QueryResult

if TYPE_CHECKING:
    from codebase_indexer.graph.metrics import CodebaseSummary, SymbolMetrics


class ContextFormatter:
    """Render QueryResult objects as concise markdown capsules."""

    def format_subgraph(self, result: QueryResult) -> str:
        """Format a BFS subgraph result."""
        if result.center is None:
            return "Symbol not found."

        lines = [f"## Context: `{result.center.qualified_name}`"]
        lines.append(f"_~{result.estimated_tokens} tokens"
                      f"{' (truncated)' if result.truncated else ''}_\n")

        # Group symbols by file
        by_file: dict[str, list[SymbolNode]] = {}
        for sym in result.symbols:
            by_file.setdefault(sym.file_rel_path or "unknown", []).append(sym)

        for fpath, symbols in sorted(by_file.items()):
            lines.append(f"### `{fpath}`")
            for sym in sorted(symbols, key=lambda s: s.line_start):
                lines.append(_format_symbol(sym))
            lines.append("")

        # Edges
        if result.edges:
            lines.append("### Relationships")
            for edge in result.edges:
                lines.append(_format_edge(edge, result.symbols))

        return "\n".join(lines)

    def format_dependencies(self, result: QueryResult) -> str:
        """Format direct dependency listing."""
        if result.center is None:
            return "Symbol not found."

        lines = [f"## Dependencies of `{result.center.qualified_name}`\n"]

        upstream = []
        downstream = []

        for edge in result.edges:
            if edge.from_symbol_id == result.center.id:
                target = _find_symbol(result.symbols, edge.to_symbol_id)
                if target:
                    upstream.append((edge, target))
            else:
                source = _find_symbol(result.symbols, edge.from_symbol_id)
                if source:
                    downstream.append((edge, source))

        if upstream:
            lines.append("**Depends on:**")
            for edge, target in upstream:
                lines.append(f"- `{target.qualified_name}` ({edge.edge_type.value})")
            lines.append("")

        if downstream:
            lines.append("**Used by:**")
            for edge, source in downstream:
                lines.append(f"- `{source.qualified_name}` ({edge.edge_type.value}"
                             f"{f', L{edge.line_number}' if edge.line_number else ''})")

        if not upstream and not downstream:
            lines.append("No dependencies found.")

        return "\n".join(lines)

    def format_callers(self, result: QueryResult) -> str:
        """Format caller listing."""
        if result.center is None:
            return "Symbol not found."

        lines = [f"## Callers of `{result.center.qualified_name}`\n"]

        if len(result.symbols) <= 1:
            lines.append("No callers found.")
            return "\n".join(lines)

        for edge in result.edges:
            caller = _find_symbol(result.symbols, edge.from_symbol_id)
            if caller:
                loc = f" (L{edge.line_number})" if edge.line_number else ""
                lines.append(
                    f"- `{caller.qualified_name}` in `{caller.file_rel_path}`{loc}"
                )

        return "\n".join(lines)

    def format_path(self, result: QueryResult) -> str:
        """Format a path between two symbols."""
        if not result.symbols:
            return "No path found."

        if len(result.symbols) < 2:
            return "No connection found between these symbols."

        if not result.edges:
            return (f"No path found between "
                    f"`{result.symbols[0].qualified_name}` and "
                    f"`{result.symbols[-1].qualified_name}`.")

        lines = [f"## Path: `{result.symbols[0].qualified_name}` "
                 f"-> `{result.symbols[-1].qualified_name}`\n"]

        for i, sym in enumerate(result.symbols):
            prefix = "  " * i
            lines.append(f"{prefix}- `{sym.qualified_name}` [{sym.symbol_type.value}]")
            if i < len(result.edges):
                edge = result.edges[i]
                lines.append(f"{prefix}  | {edge.edge_type.value}")

        return "\n".join(lines)

    def format_observations(self, observations: list[dict]) -> str:
        """Format session observations."""
        if not observations:
            return "No observations."

        lines = ["## Session Observations\n"]
        for obs in observations:
            stale = " **[STALE]**" if obs.get("is_stale") else ""
            symbol = obs.get("symbol_name", "")
            fpath = obs.get("file_path", "")
            context = f" (`{symbol}`)" if symbol else (f" (`{fpath}`)" if fpath else "")

            lines.append(f"- [{obs['observation_type']}]{stale}{context}: {obs['content']}")

        return "\n".join(lines)

    def format_symbol_list(self, symbols: list[SymbolNode]) -> str:
        """Format a list of matching symbols."""
        if not symbols:
            return "No matching symbols found."

        lines = ["## Matching Symbols\n"]
        for sym in symbols[:30]:
            loc = f"`{sym.file_rel_path}` L{sym.line_start}" if sym.file_rel_path else ""
            sig = f" `{sym.signature}`" if sym.signature else ""
            lines.append(f"- `{sym.qualified_name}` [{sym.symbol_type.value}]{sig} ({loc})")

        if len(symbols) > 30:
            lines.append(f"\n_...and {len(symbols) - 30} more_")

        return "\n".join(lines)

    def format_symbol_metrics(self, metrics: SymbolMetrics) -> str:
        """Format connectivity metrics for a single symbol."""
        sym = metrics.symbol
        lines = [f"## Metrics: `{sym.qualified_name}`\n"]
        lines.append(f"- **Type:** {sym.symbol_type.value}")
        if sym.file_rel_path:
            lines.append(f"- **Location:** `{sym.file_rel_path}` L{sym.line_start}")
        lines.append(f"- **Fan-in:** {metrics.fan_in} (dependents)")
        lines.append(f"- **Fan-out:** {metrics.fan_out} (dependencies)")
        lines.append(f"- **Coupling:** {metrics.coupling:.3f}")

        if metrics.edge_breakdown:
            lines.append("\n**Edge breakdown:**")
            for etype, count in sorted(
                metrics.edge_breakdown.items(), key=lambda x: -x[1],
            ):
                lines.append(f"- {etype}: {count}")

        return "\n".join(lines)

    def format_bottleneck_list(
        self, items: list[SymbolMetrics], title: str,
    ) -> str:
        """Format a ranked list of symbols by connectivity."""
        if not items:
            return f"No {title.lower()} found."

        lines = [f"## {title}\n"]
        for i, m in enumerate(items, 1):
            sym = m.symbol
            loc = f"`{sym.file_rel_path}`" if sym.file_rel_path else ""
            lines.append(
                f"{i}. **`{sym.qualified_name}`** [{sym.symbol_type.value}] "
                f"-- fan-in: {m.fan_in}, fan-out: {m.fan_out} ({loc})"
            )

        return "\n".join(lines)

    def format_codebase_summary(self, summary: CodebaseSummary) -> str:
        """Format high-level codebase metrics."""
        lines = ["## Codebase Summary\n"]
        lines.append(f"- **Symbols:** {summary.total_symbols}")
        lines.append(f"- **Edges:** {summary.total_edges}")
        lines.append(f"- **Avg fan-in:** {summary.avg_fan_in:.2f}")
        lines.append(f"- **Avg fan-out:** {summary.avg_fan_out:.2f}")

        if summary.bottlenecks:
            lines.append("\n### Top Bottlenecks (high fan-in)")
            for m in summary.bottlenecks:
                lines.append(
                    f"- `{m.symbol.qualified_name}` "
                    f"(fan-in: {m.fan_in}, fan-out: {m.fan_out})"
                )

        if summary.god_objects:
            lines.append("\n### Top God Objects (high fan-out)")
            for m in summary.god_objects:
                lines.append(
                    f"- `{m.symbol.qualified_name}` "
                    f"(fan-in: {m.fan_in}, fan-out: {m.fan_out})"
                )

        return "\n".join(lines)


# ── Helpers ───────────────────────────────────────────────────────────

def _format_symbol(sym: SymbolNode) -> str:
    """One-line markdown representation of a symbol."""
    parts = [f"- **`{sym.name}`**"]
    parts.append(f"[{sym.symbol_type.value}]")

    if sym.signature:
        parts.append(f"`{sym.signature}`")

    parts.append(f"L{sym.line_start}")

    if sym.docstring:
        parts.append(f"-- {sym.docstring}")

    return " ".join(parts)


def _format_edge(edge, symbols: list[SymbolNode]) -> str:
    source = _find_symbol(symbols, edge.from_symbol_id)
    target = _find_symbol(symbols, edge.to_symbol_id)
    src = source.qualified_name if source else f"#{edge.from_symbol_id}"
    tgt = target.qualified_name if target else f"#{edge.to_symbol_id}"
    loc = f" L{edge.line_number}" if edge.line_number else ""
    return f"- `{src}` --{edge.edge_type.value}--> `{tgt}`{loc}"


def _find_symbol(symbols: list[SymbolNode], sym_id: int) -> SymbolNode | None:
    for s in symbols:
        if s.id == sym_id:
            return s
    return None
