"""Graph metrics: fan-in/fan-out analysis, bottleneck and god-object detection."""

from __future__ import annotations

from dataclasses import dataclass, field

from codebase_indexer.graph.database import GraphDatabase
from codebase_indexer.graph.models import SymbolNode


@dataclass
class SymbolMetrics:
    """Connectivity metrics for a single symbol."""

    symbol: SymbolNode
    fan_in: int = 0
    fan_out: int = 0
    coupling: float = 0.0
    edge_breakdown: dict[str, int] = field(default_factory=dict)

    @property
    def total_connections(self) -> int:
        return self.fan_in + self.fan_out


@dataclass
class CodebaseSummary:
    """High-level metrics for the entire codebase."""

    total_symbols: int = 0
    total_edges: int = 0
    avg_fan_in: float = 0.0
    avg_fan_out: float = 0.0
    bottlenecks: list[SymbolMetrics] = field(default_factory=list)
    god_objects: list[SymbolMetrics] = field(default_factory=list)


class GraphMetrics:
    """Compute connectivity metrics from the dependency graph."""

    def __init__(self, db: GraphDatabase) -> None:
        self._db = db

    def symbol_metrics(self, symbol_name: str) -> SymbolMetrics | None:
        """Get fan-in, fan-out, and coupling for a symbol."""
        sym_id = self._db.get_symbol_id(symbol_name)
        if sym_id is None:
            # Try substring search
            matches = self._db.find_symbols(symbol_name)
            if not matches:
                return None
            sym = matches[0]
            sym_id = sym.id
        else:
            sym = self._db.get_symbol_by_id(sym_id)
            if sym is None:
                return None

        counts = self._db.count_edges_for_symbol(sym_id)
        total_edges = self._db.stats()["edges"]
        total_conn = counts["fan_in"] + counts["fan_out"]
        coupling = total_conn / max(total_edges, 1)

        return SymbolMetrics(
            symbol=sym,
            fan_in=counts["fan_in"],
            fan_out=counts["fan_out"],
            coupling=coupling,
            edge_breakdown=counts["by_type"],
        )

    def find_bottlenecks(
        self, min_fan_in: int = 5, limit: int = 20,
    ) -> list[SymbolMetrics]:
        """Find symbols with highest fan-in (many dependents)."""
        all_counts = self._db.count_edges_by_symbol()
        total_edges = self._db.stats()["edges"]

        results: list[SymbolMetrics] = []
        for row in all_counts:
            if row["fan_in"] < min_fan_in:
                continue
            sym = self._db.get_symbol_by_id(row["symbol_id"])
            if sym is None:
                continue
            total_conn = row["fan_in"] + row["fan_out"]
            results.append(SymbolMetrics(
                symbol=sym,
                fan_in=row["fan_in"],
                fan_out=row["fan_out"],
                coupling=total_conn / max(total_edges, 1),
            ))
            if len(results) >= limit:
                break

        results.sort(key=lambda m: m.fan_in, reverse=True)
        return results

    def find_god_objects(
        self, min_fan_out: int = 10, limit: int = 20,
    ) -> list[SymbolMetrics]:
        """Find symbols with highest fan-out (too many dependencies)."""
        all_counts = self._db.count_edges_by_symbol()
        total_edges = self._db.stats()["edges"]

        results: list[SymbolMetrics] = []
        for row in all_counts:
            if row["fan_out"] < min_fan_out:
                continue
            sym = self._db.get_symbol_by_id(row["symbol_id"])
            if sym is None:
                continue
            total_conn = row["fan_in"] + row["fan_out"]
            results.append(SymbolMetrics(
                symbol=sym,
                fan_in=row["fan_in"],
                fan_out=row["fan_out"],
                coupling=total_conn / max(total_edges, 1),
            ))
            if len(results) >= limit:
                break

        results.sort(key=lambda m: m.fan_out, reverse=True)
        return results

    def codebase_summary(self) -> CodebaseSummary:
        """Compute a high-level summary of the codebase graph."""
        db_stats = self._db.stats()
        all_counts = self._db.count_edges_by_symbol()

        total_fan_in = sum(r["fan_in"] for r in all_counts)
        total_fan_out = sum(r["fan_out"] for r in all_counts)
        num_symbols = max(len(all_counts), 1)

        return CodebaseSummary(
            total_symbols=db_stats["symbols"],
            total_edges=db_stats["edges"],
            avg_fan_in=total_fan_in / num_symbols,
            avg_fan_out=total_fan_out / num_symbols,
            bottlenecks=self.find_bottlenecks(min_fan_in=3, limit=5),
            god_objects=self.find_god_objects(min_fan_out=5, limit=5),
        )
