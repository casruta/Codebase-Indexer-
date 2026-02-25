"""Graph query engine with token-budgeted BFS traversal.

The core idea: when Claude asks "what's relevant to symbol X?", we do
a BFS from X through the dependency graph, collecting symbols until we
hit the token budget. Direct dependencies are prioritized over transitive ones.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

from codebase_indexer.graph.database import GraphDatabase
from codebase_indexer.graph.models import DependencyEdge, EdgeType, SymbolNode, SymbolType


@dataclass
class QueryResult:
    """Result of a graph query, ready for formatting."""

    center: SymbolNode | None
    symbols: list[SymbolNode] = field(default_factory=list)
    edges: list[DependencyEdge] = field(default_factory=list)
    estimated_tokens: int = 0
    truncated: bool = False


class GraphQueryEngine:
    """Execute graph queries with token budgeting."""

    def __init__(self, db: GraphDatabase) -> None:
        self._db = db

    def subgraph_bfs(
        self,
        start: str,
        depth: int = 2,
        max_tokens: int = 2400,
    ) -> QueryResult:
        """BFS from a symbol, collecting the subgraph within token budget.

        *start* can be a qualified name or a substring to search for.
        """
        # Find the starting symbol
        center = self._resolve_symbol(start)
        if center is None:
            return QueryResult(center=None)

        result = QueryResult(center=center)
        visited_ids: set[int] = set()
        token_count = 0

        # BFS queue: (symbol_id, current_depth)
        queue: deque[tuple[int, int]] = deque()
        queue.append((center.id, 0))
        visited_ids.add(center.id)

        # Add center symbol
        token_count += _estimate_symbol_tokens(center)
        result.symbols.append(center)

        while queue:
            sym_id, current_depth = queue.popleft()

            if current_depth >= depth:
                continue

            # Get all edges from and to this symbol
            edges_out = self._db.get_edges_from(sym_id)
            edges_in = self._db.get_edges_to(sym_id)

            # Prioritize: calls > imports > inherits > instantiates
            all_edges = sorted(
                edges_out + edges_in,
                key=lambda e: _edge_priority(e.edge_type),
            )

            for edge in all_edges:
                neighbor_id = (
                    edge.to_symbol_id if edge.from_symbol_id == sym_id
                    else edge.from_symbol_id
                )

                if neighbor_id in visited_ids:
                    continue

                # Look up the neighbor symbol
                neighbor = self._get_symbol_by_id(neighbor_id)
                if neighbor is None:
                    continue

                cost = _estimate_symbol_tokens(neighbor)
                if token_count + cost > max_tokens:
                    result.truncated = True
                    continue

                visited_ids.add(neighbor_id)
                token_count += cost
                result.symbols.append(neighbor)
                result.edges.append(edge)
                queue.append((neighbor_id, current_depth + 1))

        result.estimated_tokens = token_count
        return result

    def get_dependencies(
        self,
        symbol_name: str,
        direction: str = "both",
    ) -> QueryResult:
        """Get direct dependencies of a symbol.

        *direction*: "upstream" (what this symbol depends on),
                     "downstream" (what depends on this symbol),
                     "both"
        """
        center = self._resolve_symbol(symbol_name)
        if center is None:
            return QueryResult(center=None)

        result = QueryResult(center=center)
        result.symbols.append(center)

        if direction in ("upstream", "both"):
            for edge in self._db.get_edges_from(center.id):
                target = self._get_symbol_by_id(edge.to_symbol_id)
                if target:
                    result.symbols.append(target)
                    result.edges.append(edge)

        if direction in ("downstream", "both"):
            for edge in self._db.get_edges_to(center.id):
                caller = self._get_symbol_by_id(edge.from_symbol_id)
                if caller:
                    result.symbols.append(caller)
                    result.edges.append(edge)

        result.estimated_tokens = sum(
            _estimate_symbol_tokens(s) for s in result.symbols
        )
        return result

    def get_callers(self, function_name: str) -> QueryResult:
        """Find all call sites for a function."""
        center = self._resolve_symbol(function_name)
        if center is None:
            return QueryResult(center=None)

        result = QueryResult(center=center)
        result.symbols.append(center)

        # Get edges where this symbol is called
        for edge in self._db.get_edges_to(center.id):
            if edge.edge_type in (EdgeType.CALLS, EdgeType.INSTANTIATES):
                caller = self._get_symbol_by_id(edge.from_symbol_id)
                if caller:
                    result.symbols.append(caller)
                    result.edges.append(edge)

        result.estimated_tokens = sum(
            _estimate_symbol_tokens(s) for s in result.symbols
        )
        return result

    def find_path(
        self,
        from_name: str,
        to_name: str,
    ) -> QueryResult:
        """Find the shortest path between two symbols in the graph."""
        start = self._resolve_symbol(from_name)
        end = self._resolve_symbol(to_name)
        if start is None or end is None:
            return QueryResult(center=start)

        # BFS for shortest path
        visited: dict[int, int | None] = {start.id: None}  # sym_id → parent_id
        edge_map: dict[tuple[int, int], DependencyEdge] = {}
        queue: deque[int] = deque([start.id])

        found = False
        while queue and not found:
            current = queue.popleft()
            for edge in self._db.get_edges_from(current) + self._db.get_edges_to(current):
                neighbor = (
                    edge.to_symbol_id if edge.from_symbol_id == current
                    else edge.from_symbol_id
                )
                if neighbor in visited:
                    continue
                visited[neighbor] = current
                edge_map[(current, neighbor)] = edge
                edge_map[(neighbor, current)] = edge
                if neighbor == end.id:
                    found = True
                    break
                queue.append(neighbor)

        result = QueryResult(center=start)
        if not found:
            result.symbols = [start, end]
            return result

        # Reconstruct path
        path_ids: list[int] = []
        current = end.id
        while current is not None:
            path_ids.append(current)
            current = visited.get(current)
        path_ids.reverse()

        for sym_id in path_ids:
            sym = self._get_symbol_by_id(sym_id)
            if sym:
                result.symbols.append(sym)

        for i in range(len(path_ids) - 1):
            key = (path_ids[i], path_ids[i + 1])
            if key in edge_map:
                result.edges.append(edge_map[key])

        result.estimated_tokens = sum(
            _estimate_symbol_tokens(s) for s in result.symbols
        )
        return result

    def find_symbols(self, pattern: str) -> list[SymbolNode]:
        """Search for symbols matching a pattern."""
        return self._db.find_symbols(pattern)

    # ── Internal helpers ──────────────────────────────────────────────

    def _resolve_symbol(self, name: str) -> SymbolNode | None:
        """Find a symbol by exact qualified name or best substring match."""
        # Try exact match first
        sym_id = self._db.get_symbol_id(name)
        if sym_id is not None:
            return self._get_symbol_by_id(sym_id)

        # Substring search — return the most specific (longest qualified name)
        matches = self._db.find_symbols(name)
        if not matches:
            return None

        # Prefer exact name matches, then shortest qualified name
        exact = [m for m in matches if m.name == name]
        if exact:
            return exact[0]

        # Filter out module-level symbols unless that's all we have
        non_module = [m for m in matches if m.symbol_type != SymbolType.MODULE]
        candidates = non_module or matches

        return min(candidates, key=lambda s: len(s.qualified_name))

    def _get_symbol_by_id(self, sym_id: int) -> SymbolNode | None:
        return self._db.get_symbol_by_id(sym_id)


def _estimate_symbol_tokens(symbol: SymbolNode) -> int:
    """Estimate how many tokens a symbol will consume when rendered."""
    tokens = 5  # qualified name + type label
    if symbol.signature:
        tokens += max(5, len(symbol.signature) // 4)
    if symbol.docstring:
        tokens += max(3, len(symbol.docstring) // 4)
    # Classes and modules are heavier
    if symbol.symbol_type in (SymbolType.CLASS, SymbolType.MODULE):
        tokens += 10
    return tokens


def _edge_priority(edge_type: EdgeType) -> int:
    """Lower = higher priority in BFS."""
    return {
        EdgeType.CALLS: 0,
        EdgeType.INSTANTIATES: 1,
        EdgeType.INHERITS: 2,
        EdgeType.IMPORTS: 3,
    }.get(edge_type, 4)
