"""Factory for creating language-specific analyzers.

Uses a Protocol so analyzers are duck-typed — no inheritance required.
"""

from __future__ import annotations

import os
from typing import Protocol

from codebase_indexer.graph.models import DependencyEdge, SymbolNode


class SymbolAnalyzer(Protocol):
    """Interface that all language analyzers must satisfy."""

    def extract_symbols(self) -> list[SymbolNode]: ...
    def extract_edges(self, resolve_fn) -> list[DependencyEdge]: ...


def create_analyzer(
    source: str,
    rel_path: str,
    file_type: str,
) -> SymbolAnalyzer | None:
    """Create the appropriate analyzer for a file type.

    Returns None for unsupported file types.
    """
    if file_type == ".py":
        from codebase_indexer.graph.python_analyzer import (
            PythonDependencyAnalyzer,
            derive_module_name,
        )
        module_name = derive_module_name(rel_path)
        return PythonDependencyAnalyzer(source, module_name, rel_path)

    if file_type in (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"):
        from codebase_indexer.graph.treesitter_analyzer import (
            TreeSitterAnalyzer,
            derive_js_module_name,
            tree_sitter_available,
        )
        if not tree_sitter_available():
            return None

        module_name = derive_js_module_name(rel_path)
        language = _file_type_to_language(file_type)
        return TreeSitterAnalyzer(source, module_name, rel_path, language)

    return None


_ANALYZABLE_EXTENSIONS = {".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"}


def is_analyzable(file_type: str) -> bool:
    """Return True if we have an analyzer for this file type."""
    return file_type in _ANALYZABLE_EXTENSIONS


def _file_type_to_language(file_type: str) -> str:
    return {
        ".js": "javascript",
        ".jsx": "javascript",
        ".mjs": "javascript",
        ".cjs": "javascript",
        ".ts": "typescript",
        ".tsx": "tsx",
    }[file_type]
