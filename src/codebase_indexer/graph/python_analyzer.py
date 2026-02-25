"""Cross-file Python dependency analysis using the ast module.

Two-pass approach:
  1. First pass (extract_symbols): parse one file, emit SymbolNode objects
  2. Second pass (extract_edges): walk function bodies, resolve calls/imports
     through an import table + a global module→file mapping
"""

from __future__ import annotations

import ast
from dataclasses import dataclass, field

from codebase_indexer.graph.models import (
    DependencyEdge,
    EdgeType,
    ModuleMapping,
    SymbolNode,
    SymbolType,
)


@dataclass
class _ImportEntry:
    """One import line resolved to a qualified target."""

    local_name: str       # the name used in this file
    qualified_name: str   # what it actually refers to


class PythonDependencyAnalyzer:
    """Extract symbols and cross-file dependencies from a single Python file.

    Usage:
        analyzer = PythonDependencyAnalyzer(source, module_name, rel_path)
        symbols = analyzer.extract_symbols()
        edges   = analyzer.extract_edges(resolve_fn)

    The *resolve_fn* callback maps a qualified symbol name to a database
    symbol id (or None if the target is external / not indexed).
    """

    def __init__(
        self,
        source: str,
        module_name: str,
        rel_path: str,
    ) -> None:
        self._source = source
        self._module_name = module_name
        self._rel_path = rel_path
        self._tree = ast.parse(source, filename=rel_path)
        self._imports: list[_ImportEntry] = []
        self._symbols: list[SymbolNode] = []

    # ── Pass 1: symbol extraction ─────────────────────────────────────

    def extract_symbols(self) -> list[SymbolNode]:
        """Return all classes, functions, and methods defined in this file."""
        self._symbols = []
        self._imports = self._collect_imports()

        # Module-level symbol
        docstring = ast.get_docstring(self._tree) or ""
        self._symbols.append(SymbolNode(
            name=self._module_name.rsplit(".", 1)[-1],
            qualified_name=self._module_name,
            symbol_type=SymbolType.MODULE,
            file_rel_path=self._rel_path,
            line_start=1,
            line_end=len(self._source.splitlines()),
            docstring=_first_line(docstring),
        ))

        for node in ast.iter_child_nodes(self._tree):
            if isinstance(node, ast.ClassDef):
                self._extract_class(node)
            elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                self._extract_function(node, parent_qualified=self._module_name)

        return self._symbols

    def _extract_class(self, node: ast.ClassDef) -> None:
        qualified = f"{self._module_name}.{node.name}"
        docstring = ast.get_docstring(node) or ""
        bases = [_name_of(b) for b in node.bases if _name_of(b)]

        self._symbols.append(SymbolNode(
            name=node.name,
            qualified_name=qualified,
            symbol_type=SymbolType.CLASS,
            file_rel_path=self._rel_path,
            line_start=node.lineno,
            line_end=node.end_lineno or node.lineno,
            signature=f"class {node.name}({', '.join(bases)})" if bases else f"class {node.name}",
            docstring=_first_line(docstring),
            is_public=not node.name.startswith("_"),
        ))

        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                self._extract_function(child, parent_qualified=qualified, is_method=True)

    def _extract_function(
        self,
        node: ast.FunctionDef | ast.AsyncFunctionDef,
        parent_qualified: str,
        is_method: bool = False,
    ) -> None:
        qualified = f"{parent_qualified}.{node.name}"
        params = self._build_param_list(node)
        return_ann = _annotation_str(node.returns) if node.returns else ""
        sig = f"{node.name}({', '.join(params)})"
        if return_ann:
            sig += f" -> {return_ann}"

        docstring = ast.get_docstring(node) or ""

        self._symbols.append(SymbolNode(
            name=node.name,
            qualified_name=qualified,
            symbol_type=SymbolType.METHOD if is_method else SymbolType.FUNCTION,
            file_rel_path=self._rel_path,
            line_start=node.lineno,
            line_end=node.end_lineno or node.lineno,
            signature=sig,
            docstring=_first_line(docstring),
            is_public=not node.name.startswith("_"),
        ))

    @staticmethod
    def _build_param_list(node: ast.FunctionDef | ast.AsyncFunctionDef) -> list[str]:
        params: list[str] = []
        for arg in node.args.args:
            if arg.arg == "self" or arg.arg == "cls":
                continue
            ann = _annotation_str(arg.annotation) if arg.annotation else ""
            params.append(f"{arg.arg}: {ann}" if ann else arg.arg)
        return params

    # ── Pass 2: edge extraction ───────────────────────────────────────

    def extract_edges(
        self,
        resolve_fn: _ResolveFn,
    ) -> list[DependencyEdge]:
        """Walk function bodies and resolve calls to symbol ids.

        *resolve_fn(qualified_name) -> symbol_id | None* is provided by the
        caller (typically the GraphDatabase).
        """
        edges: list[DependencyEdge] = []

        # Import edges: module → imported module
        module_sym_id = resolve_fn(self._module_name)
        if module_sym_id is not None:
            for imp in self._imports:
                # The import target might be a module or a symbol
                target_id = resolve_fn(imp.qualified_name)
                if target_id is not None and target_id != module_sym_id:
                    edges.append(DependencyEdge(
                        from_symbol_id=module_sym_id,
                        to_symbol_id=target_id,
                        edge_type=EdgeType.IMPORTS,
                    ))

        # Inheritance edges
        for node in ast.iter_child_nodes(self._tree):
            if isinstance(node, ast.ClassDef):
                class_qname = f"{self._module_name}.{node.name}"
                class_id = resolve_fn(class_qname)
                if class_id is None:
                    continue
                for base in node.bases:
                    base_name = _name_of(base)
                    if base_name:
                        target_qname = self._resolve_local_name(base_name)
                        target_id = resolve_fn(target_qname)
                        if target_id is not None:
                            edges.append(DependencyEdge(
                                from_symbol_id=class_id,
                                to_symbol_id=target_id,
                                edge_type=EdgeType.INHERITS,
                                line_number=node.lineno,
                            ))

        # Call edges: function → called function
        for symbol in self._symbols:
            if symbol.symbol_type not in (SymbolType.FUNCTION, SymbolType.METHOD):
                continue
            caller_id = resolve_fn(symbol.qualified_name)
            if caller_id is None:
                continue

            # Find the AST node for this symbol
            ast_node = self._find_ast_node(symbol.qualified_name)
            if ast_node is None:
                continue

            for call_node in ast.walk(ast_node):
                if not isinstance(call_node, ast.Call):
                    continue
                callee_name = _call_target_name(call_node)
                if callee_name is None:
                    continue

                target_qname = self._resolve_local_name(callee_name)
                target_id = resolve_fn(target_qname)
                if target_id is not None and target_id != caller_id:
                    edge_type = EdgeType.CALLS
                    # Detect instantiation: ClassName(...) where target is a class
                    if callee_name[0].isupper() and not "." in callee_name:
                        edge_type = EdgeType.INSTANTIATES
                    edges.append(DependencyEdge(
                        from_symbol_id=caller_id,
                        to_symbol_id=target_id,
                        edge_type=edge_type,
                        line_number=getattr(call_node, "lineno", 0),
                    ))

        return edges

    # ── Import collection ─────────────────────────────────────────────

    def _collect_imports(self) -> list[_ImportEntry]:
        entries: list[_ImportEntry] = []
        for node in ast.walk(self._tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    local = alias.asname or alias.name
                    entries.append(_ImportEntry(local_name=local, qualified_name=alias.name))
            elif isinstance(node, ast.ImportFrom) and node.module:
                for alias in node.names:
                    local = alias.asname or alias.name
                    qualified = f"{node.module}.{alias.name}"
                    entries.append(_ImportEntry(local_name=local, qualified_name=qualified))
        return entries

    def _resolve_local_name(self, name: str) -> str:
        """Map a name used in source code to its qualified form via imports.

        Examples:
            - "scan_repo" → "codebase_indexer.scanner.scan_repo" (if imported)
            - "os.path.join" → "os.path.join" (stdlib import)
            - "helper" → "codebase_indexer.cli.helper" (local name, assume same module)
        """
        # Direct import match
        for imp in self._imports:
            if name == imp.local_name:
                return imp.qualified_name
            # Attribute access: e.g. name="scanner.scan_repo", import="scanner"
            if name.startswith(imp.local_name + "."):
                suffix = name[len(imp.local_name) + 1:]
                return f"{imp.qualified_name}.{suffix}"

        # Not imported — assume it's defined in the same module
        return f"{self._module_name}.{name}"

    def _find_ast_node(self, qualified_name: str) -> ast.AST | None:
        """Find the AST node for a given qualified name in this file."""
        parts = qualified_name.replace(self._module_name + ".", "", 1).split(".")

        if len(parts) == 1:
            # Top-level function
            for node in ast.iter_child_nodes(self._tree):
                if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                    if node.name == parts[0]:
                        return node
        elif len(parts) == 2:
            # Class.method
            for node in ast.iter_child_nodes(self._tree):
                if isinstance(node, ast.ClassDef) and node.name == parts[0]:
                    for child in ast.iter_child_nodes(node):
                        if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                            if child.name == parts[1]:
                                return child
        return None


# Type alias for the resolution callback
type _ResolveFn = callable  # (qualified_name: str) -> int | None


# ── AST helpers ───────────────────────────────────────────────────────

def _name_of(node: ast.expr) -> str | None:
    """Extract a dotted name from an AST expression node."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        prefix = _name_of(node.value)
        if prefix:
            return f"{prefix}.{node.attr}"
    return None


def _call_target_name(node: ast.Call) -> str | None:
    """Extract the function/method name from a Call node."""
    return _name_of(node.func)


def _annotation_str(node: ast.expr | None) -> str:
    """Best-effort string representation of a type annotation."""
    if node is None:
        return ""
    if isinstance(node, ast.Constant):
        return repr(node.value)
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        prefix = _name_of(node)
        return prefix or ""
    if isinstance(node, ast.Subscript):
        base = _annotation_str(node.value)
        sl = _annotation_str(node.slice)
        return f"{base}[{sl}]"
    return ""


def _first_line(text: str, max_len: int = 120) -> str:
    """Return the first line of text, truncated."""
    line = text.split("\n")[0].strip()
    return line[:max_len] if len(line) > max_len else line


# ── Module name derivation ────────────────────────────────────────────

def derive_module_name(rel_path: str, src_roots: list[str] | None = None) -> str:
    """Convert a relative file path to a Python module name.

    Strips known source roots (e.g. "src/") and converts path separators
    to dots.  Removes __init__.py and .py suffix.

    Examples:
        "src/codebase_indexer/scanner.py" → "codebase_indexer.scanner"
        "codebase_indexer/__init__.py"    → "codebase_indexer"
        "main.py"                         → "main"
    """
    import os

    path = rel_path.replace(os.sep, "/")

    # Strip known source roots
    default_roots = ["src/"]
    for root in (src_roots or default_roots):
        if path.startswith(root):
            path = path[len(root):]
            break

    # Remove .py / __init__.py
    if path.endswith("/__init__.py"):
        path = path[:-len("/__init__.py")]
    elif path.endswith(".py"):
        path = path[:-3]

    return path.replace("/", ".")
