"""Export the dependency graph as a Graphviz DOT file.

No external dependencies — generates DOT text that can be rendered
with ``dot -Tpng graph.dot -o graph.png``.
"""

from __future__ import annotations

from codebase_indexer.graph.database import GraphDatabase
from codebase_indexer.graph.models import SymbolType

# Color palette by symbol type
_NODE_COLORS: dict[str, str] = {
    SymbolType.CLASS.value: "#4A90D9",      # blue
    SymbolType.FUNCTION.value: "#50C878",    # green
    SymbolType.METHOD.value: "#F5A623",      # orange
    SymbolType.MODULE.value: "#B0B0B0",      # gray
}

_EDGE_STYLES: dict[str, str] = {
    "calls": "solid",
    "imports": "dashed",
    "inherits": "bold",
    "instantiates": "dotted",
}


def export_dot(
    db: GraphDatabase,
    output_path: str | None = None,
    max_nodes: int = 100,
) -> str:
    """Generate a DOT representation of the dependency graph.

    Args:
        db: Open database connection.
        output_path: If provided, write the DOT string to this file.
        max_nodes: Maximum number of symbols to include (most connected first).

    Returns:
        The DOT format string.
    """
    # Get the most connected symbols
    ranked = db.count_edges_by_symbol()[:max_nodes]
    included_ids = {r["symbol_id"] for r in ranked}

    # Build node lines
    node_lines: list[str] = []
    for row in ranked:
        sym = db.get_symbol_by_id(row["symbol_id"])
        if sym is None:
            continue
        color = _NODE_COLORS.get(sym.symbol_type.value, "#B0B0B0")
        label = f"{sym.name}\\n[{sym.symbol_type.value}]"
        tooltip = sym.qualified_name
        node_lines.append(
            f'  "{sym.id}" ['
            f'label="{label}" '
            f'tooltip="{tooltip}" '
            f'style="filled" '
            f'fillcolor="{color}" '
            f'fontcolor="white" '
            f'fontname="Helvetica"'
            f"];"
        )

    # Build edge lines (only between included nodes)
    edge_lines: list[str] = []
    seen_edges: set[tuple[int, int]] = set()

    for row in ranked:
        sid = row["symbol_id"]
        for edge in db.get_edges_from(sid):
            if edge.to_symbol_id in included_ids:
                key = (edge.from_symbol_id, edge.to_symbol_id)
                if key not in seen_edges:
                    seen_edges.add(key)
                    style = _EDGE_STYLES.get(edge.edge_type.value, "solid")
                    edge_lines.append(
                        f'  "{edge.from_symbol_id}" -> "{edge.to_symbol_id}" ['
                        f'label="{edge.edge_type.value}" '
                        f'style="{style}" '
                        f'fontsize="9"'
                        f"];"
                    )

    # Assemble DOT
    dot_parts = [
        "digraph codebase {",
        '  rankdir="LR";',
        '  node [shape="box" fontsize="10"];',
        '  edge [fontsize="9" color="#666666"];',
        "",
        "  // Nodes",
        *node_lines,
        "",
        "  // Edges",
        *edge_lines,
        "}",
    ]
    dot_str = "\n".join(dot_parts)

    if output_path:
        with open(output_path, "w", encoding="utf-8") as f:
            f.write(dot_str)

    return dot_str
