"""Data models for the dependency graph."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class SymbolType(Enum):
    MODULE = "module"
    CLASS = "class"
    FUNCTION = "function"
    METHOD = "method"


class EdgeType(Enum):
    CALLS = "calls"
    IMPORTS = "imports"
    INHERITS = "inherits"
    INSTANTIATES = "instantiates"


@dataclass
class SymbolNode:
    """A code symbol (function, class, method, or module) in the dependency graph."""

    name: str
    qualified_name: str  # e.g. "codebase_indexer.scanner.scan_repo"
    symbol_type: SymbolType
    file_rel_path: str
    line_start: int
    line_end: int
    signature: str = ""
    docstring: str = ""
    is_public: bool = True
    id: int | None = None
    file_id: int | None = None


@dataclass
class DependencyEdge:
    """A directed edge between two symbols in the graph."""

    from_symbol_id: int
    to_symbol_id: int
    edge_type: EdgeType
    line_number: int = 0
    id: int | None = None


@dataclass
class FileRecord:
    """Tracks a file's indexing state for incremental updates."""

    rel_path: str
    content_hash: str
    size_bytes: int = 0
    file_type: str = ""
    is_stale: bool = False
    id: int | None = None


@dataclass
class ModuleMapping:
    """Maps a Python module name to its file path for cross-file resolution."""

    module_name: str  # e.g. "codebase_indexer.scanner"
    rel_path: str     # e.g. "src/codebase_indexer/scanner.py"
