"""JS/TS dependency analysis using tree-sitter.

Extracts symbols (functions, classes, methods, arrow functions) and
edges (calls, imports, inheritance, instantiation) from JavaScript
and TypeScript source files.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from codebase_indexer.graph.models import (
    DependencyEdge,
    EdgeType,
    SymbolNode,
    SymbolType,
)

try:
    import tree_sitter
    import tree_sitter_javascript as _tsjs
    import tree_sitter_typescript as _tsts

    _JS_LANGUAGE = tree_sitter.Language(_tsjs.language())
    _TS_LANGUAGE = tree_sitter.Language(_tsts.language_typescript())
    _TSX_LANGUAGE = tree_sitter.Language(_tsts.language_tsx())
    _TREE_SITTER_AVAILABLE = True
except ImportError:
    _TREE_SITTER_AVAILABLE = False


def tree_sitter_available() -> bool:
    return _TREE_SITTER_AVAILABLE


@dataclass
class _ImportEntry:
    """One import/require resolved to a module path."""

    local_name: str
    source_module: str  # the string from import/require
    imported_name: str  # the specific export name, or "*" / "default"


class TreeSitterAnalyzer:
    """Extract symbols and dependencies from a JS/TS file."""

    def __init__(self, source: str, module_name: str, rel_path: str, language: str) -> None:
        if not _TREE_SITTER_AVAILABLE:
            raise RuntimeError("tree-sitter is not installed. Install with: pip install codebase-indexer[graph]")

        self._source = source
        self._source_bytes = source.encode("utf-8")
        self._module_name = module_name
        self._rel_path = rel_path
        self._language = language

        lang_obj = _get_language(language)
        parser = tree_sitter.Parser()
        parser.language = lang_obj
        self._tree = parser.parse(self._source_bytes)
        self._root = self._tree.root_node

        self._imports: list[_ImportEntry] = []
        self._symbols: list[SymbolNode] = []

    # ── Pass 1: symbol extraction ─────────────────────────────────────

    def extract_symbols(self) -> list[SymbolNode]:
        self._imports = self._collect_imports()
        self._symbols = []

        # Module-level symbol
        self._symbols.append(SymbolNode(
            name=self._module_name.rsplit(".", 1)[-1],
            qualified_name=self._module_name,
            symbol_type=SymbolType.MODULE,
            file_rel_path=self._rel_path,
            line_start=1,
            line_end=self._source.count("\n") + 1,
        ))

        for child in self._root.children:
            self._visit_top_level(child)

        return self._symbols

    def _visit_top_level(self, node) -> None:
        ntype = node.type

        if ntype == "function_declaration":
            self._extract_function_decl(node)

        elif ntype == "class_declaration":
            self._extract_class_decl(node)

        elif ntype in ("lexical_declaration", "variable_declaration"):
            # const foo = (...) => { ... }  or  const Foo = class { ... }
            for declarator in _children_of_type(node, "variable_declarator"):
                name_node = _child_of_type(declarator, "identifier")
                value_node = declarator.child_by_field_name("value") if name_node else None
                if name_node and value_node:
                    if value_node.type == "arrow_function":
                        self._extract_arrow_function(name_node, value_node)
                    elif value_node.type == "function":
                        self._extract_arrow_function(name_node, value_node)
                    elif value_node.type == "class":
                        self._extract_class_expr(name_node, value_node)

        elif ntype == "export_statement":
            # export default function/class/const ...
            declaration = node.child_by_field_name("declaration")
            if declaration:
                self._visit_top_level(declaration)
            else:
                # export { foo } or export default <expr>
                for child in node.children:
                    if child.type in ("function_declaration", "class_declaration",
                                      "lexical_declaration", "variable_declaration"):
                        self._visit_top_level(child)

    def _extract_function_decl(self, node) -> None:
        name_node = node.child_by_field_name("name")
        if not name_node:
            return
        name = _node_text(name_node, self._source_bytes)
        params = self._extract_params(node)
        return_type = self._extract_return_type(node)

        sig = f"{name}({', '.join(params)})"
        if return_type:
            sig += f" -> {return_type}"

        self._symbols.append(SymbolNode(
            name=name,
            qualified_name=f"{self._module_name}.{name}",
            symbol_type=SymbolType.FUNCTION,
            file_rel_path=self._rel_path,
            line_start=node.start_point[0] + 1,
            line_end=node.end_point[0] + 1,
            signature=sig,
            is_public=not name.startswith("_"),
        ))

    def _extract_arrow_function(self, name_node, value_node) -> None:
        name = _node_text(name_node, self._source_bytes)
        params = self._extract_params(value_node)
        return_type = self._extract_return_type(value_node)

        sig = f"{name}({', '.join(params)})"
        if return_type:
            sig += f" -> {return_type}"

        self._symbols.append(SymbolNode(
            name=name,
            qualified_name=f"{self._module_name}.{name}",
            symbol_type=SymbolType.FUNCTION,
            file_rel_path=self._rel_path,
            line_start=name_node.start_point[0] + 1,
            line_end=value_node.end_point[0] + 1,
            signature=sig,
            is_public=not name.startswith("_"),
        ))

    def _extract_class_decl(self, node) -> None:
        name_node = node.child_by_field_name("name")
        if not name_node:
            return
        name = _node_text(name_node, self._source_bytes)
        bases = self._extract_class_heritage(node)
        qualified = f"{self._module_name}.{name}"

        sig = f"class {name}"
        if bases:
            sig += f" extends {', '.join(bases)}"

        self._symbols.append(SymbolNode(
            name=name,
            qualified_name=qualified,
            symbol_type=SymbolType.CLASS,
            file_rel_path=self._rel_path,
            line_start=node.start_point[0] + 1,
            line_end=node.end_point[0] + 1,
            signature=sig,
            is_public=not name.startswith("_"),
        ))

        # Extract methods
        body = node.child_by_field_name("body")
        if body:
            self._extract_methods(body, qualified)

    def _extract_class_expr(self, name_node, class_node) -> None:
        name = _node_text(name_node, self._source_bytes)
        qualified = f"{self._module_name}.{name}"
        bases = self._extract_class_heritage(class_node)

        sig = f"class {name}"
        if bases:
            sig += f" extends {', '.join(bases)}"

        self._symbols.append(SymbolNode(
            name=name,
            qualified_name=qualified,
            symbol_type=SymbolType.CLASS,
            file_rel_path=self._rel_path,
            line_start=name_node.start_point[0] + 1,
            line_end=class_node.end_point[0] + 1,
            signature=sig,
            is_public=not name.startswith("_"),
        ))

        body = class_node.child_by_field_name("body")
        if body:
            self._extract_methods(body, qualified)

    def _extract_methods(self, body_node, class_qualified: str) -> None:
        for child in body_node.children:
            if child.type == "method_definition":
                name_node = child.child_by_field_name("name")
                if not name_node:
                    continue
                name = _node_text(name_node, self._source_bytes)
                params = self._extract_params(child)
                return_type = self._extract_return_type(child)

                sig = f"{name}({', '.join(params)})"
                if return_type:
                    sig += f" -> {return_type}"

                self._symbols.append(SymbolNode(
                    name=name,
                    qualified_name=f"{class_qualified}.{name}",
                    symbol_type=SymbolType.METHOD,
                    file_rel_path=self._rel_path,
                    line_start=child.start_point[0] + 1,
                    line_end=child.end_point[0] + 1,
                    signature=sig,
                    is_public=not name.startswith("_") and not name.startswith("#"),
                ))

    # ── Pass 2: edge extraction ───────────────────────────────────────

    def extract_edges(self, resolve_fn) -> list[DependencyEdge]:
        edges: list[DependencyEdge] = []

        module_id = resolve_fn(self._module_name)

        # Import edges
        if module_id is not None:
            for imp in self._imports:
                target_module = self._resolve_import_source(imp.source_module)
                # Try the specific imported name first, then the module
                candidates = []
                if imp.imported_name and imp.imported_name not in ("*", "default"):
                    candidates.append(f"{target_module}.{imp.imported_name}")
                candidates.append(target_module)

                for candidate in candidates:
                    target_id = resolve_fn(candidate)
                    if target_id is not None and target_id != module_id:
                        edges.append(DependencyEdge(
                            from_symbol_id=module_id,
                            to_symbol_id=target_id,
                            edge_type=EdgeType.IMPORTS,
                        ))
                        break

        # Inheritance edges
        for sym in self._symbols:
            if sym.symbol_type != SymbolType.CLASS:
                continue
            sym_id = resolve_fn(sym.qualified_name)
            if sym_id is None:
                continue
            # Find the class node and extract heritage
            for node in self._root.children:
                actual = _unwrap_export(node)
                if actual and actual.type == "class_declaration":
                    cname = actual.child_by_field_name("name")
                    if cname and _node_text(cname, self._source_bytes) == sym.name:
                        for base in self._extract_class_heritage(actual):
                            target_qname = self._resolve_local_name(base)
                            target_id = resolve_fn(target_qname)
                            if target_id is not None:
                                edges.append(DependencyEdge(
                                    from_symbol_id=sym_id,
                                    to_symbol_id=target_id,
                                    edge_type=EdgeType.INHERITS,
                                    line_number=actual.start_point[0] + 1,
                                ))

        # Call and instantiation edges
        for sym in self._symbols:
            if sym.symbol_type not in (SymbolType.FUNCTION, SymbolType.METHOD):
                continue
            caller_id = resolve_fn(sym.qualified_name)
            if caller_id is None:
                continue

            ast_node = self._find_symbol_node(sym)
            if ast_node is None:
                continue

            for call_node in _walk_tree(ast_node):
                if call_node.type == "call_expression":
                    callee_name = self._call_target_name(call_node)
                    if callee_name is None:
                        continue
                    target_qname = self._resolve_local_name(callee_name)
                    target_id = resolve_fn(target_qname)
                    if target_id is not None and target_id != caller_id:
                        edges.append(DependencyEdge(
                            from_symbol_id=caller_id,
                            to_symbol_id=target_id,
                            edge_type=EdgeType.CALLS,
                            line_number=call_node.start_point[0] + 1,
                        ))

                elif call_node.type == "new_expression":
                    ctor_name = self._new_target_name(call_node)
                    if ctor_name is None:
                        continue
                    target_qname = self._resolve_local_name(ctor_name)
                    target_id = resolve_fn(target_qname)
                    if target_id is not None and target_id != caller_id:
                        edges.append(DependencyEdge(
                            from_symbol_id=caller_id,
                            to_symbol_id=target_id,
                            edge_type=EdgeType.INSTANTIATES,
                            line_number=call_node.start_point[0] + 1,
                        ))

        return edges

    # ── Import collection ─────────────────────────────────────────────

    def _collect_imports(self) -> list[_ImportEntry]:
        entries: list[_ImportEntry] = []

        for node in self._root.children:
            actual = _unwrap_export(node) or node

            if actual.type == "import_statement":
                entries.extend(self._parse_es_import(actual))

            elif actual.type in ("lexical_declaration", "variable_declaration"):
                # const foo = require('bar')
                for decl in _children_of_type(actual, "variable_declarator"):
                    name_node = _child_of_type(decl, "identifier")
                    value = decl.child_by_field_name("value")
                    if name_node and value and value.type == "call_expression":
                        fn = value.child_by_field_name("function")
                        if fn and _node_text(fn, self._source_bytes) == "require":
                            args = value.child_by_field_name("arguments")
                            if args and args.child_count > 1:
                                # First real child after "("
                                for arg_child in args.children:
                                    if arg_child.type == "string":
                                        source = _strip_quotes(_node_text(arg_child, self._source_bytes))
                                        local = _node_text(name_node, self._source_bytes)
                                        entries.append(_ImportEntry(
                                            local_name=local,
                                            source_module=source,
                                            imported_name="default",
                                        ))
                                        break

        return entries

    def _parse_es_import(self, node) -> list[_ImportEntry]:
        """Parse: import { a, b as c } from 'module'; import d from 'module';"""
        entries: list[_ImportEntry] = []

        # Find source string
        source_node = None
        for child in node.children:
            if child.type == "string":
                source_node = child
                break
        if source_node is None:
            return entries

        source = _strip_quotes(_node_text(source_node, self._source_bytes))

        # Find import clause
        for child in node.children:
            if child.type == "import_clause":
                for clause_child in child.children:
                    if clause_child.type == "identifier":
                        # default import: import Foo from 'module'
                        local = _node_text(clause_child, self._source_bytes)
                        entries.append(_ImportEntry(local, source, "default"))

                    elif clause_child.type == "named_imports":
                        # { a, b as c }
                        for spec in _children_of_type(clause_child, "import_specifier"):
                            name_node = spec.child_by_field_name("name")
                            alias_node = spec.child_by_field_name("alias")
                            if name_node:
                                imported = _node_text(name_node, self._source_bytes)
                                local = _node_text(alias_node, self._source_bytes) if alias_node else imported
                                entries.append(_ImportEntry(local, source, imported))

                    elif clause_child.type == "namespace_import":
                        # import * as ns from 'module'
                        ident = _child_of_type(clause_child, "identifier")
                        if ident:
                            local = _node_text(ident, self._source_bytes)
                            entries.append(_ImportEntry(local, source, "*"))

        return entries

    # ── Name resolution ───────────────────────────────────────────────

    def _resolve_local_name(self, name: str) -> str:
        """Resolve a name used in code to a qualified name via imports."""
        parts = name.split(".")
        base = parts[0]

        for imp in self._imports:
            if base == imp.local_name:
                target_module = self._resolve_import_source(imp.source_module)
                if len(parts) == 1:
                    if imp.imported_name not in ("*", "default"):
                        return f"{target_module}.{imp.imported_name}"
                    return target_module
                else:
                    suffix = ".".join(parts[1:])
                    return f"{target_module}.{suffix}"

        # Not imported — assume same module
        return f"{self._module_name}.{name}"

    def _resolve_import_source(self, source: str) -> str:
        """Convert an import source path to a module name.

        './utils' relative to 'src/components/App' → 'src.components.utils'
        'react' → 'react'
        """
        if not source.startswith("."):
            # Bare module (npm package)
            return source.replace("/", ".").replace("-", "_")

        # Relative import
        current_dir = os.path.dirname(self._rel_path).replace(os.sep, "/")
        parts = source.split("/")
        base_parts = current_dir.split("/") if current_dir else []

        for part in parts:
            if part == ".":
                continue
            elif part == "..":
                if base_parts:
                    base_parts.pop()
            else:
                base_parts.append(part)

        resolved = "/".join(base_parts)
        return resolved.replace("/", ".").replace("-", "_")

    # ── Helper: find AST node for a symbol ────────────────────────────

    def _find_symbol_node(self, sym: SymbolNode):
        """Find the tree-sitter node corresponding to a symbol by line number."""
        target_line = sym.line_start - 1  # 0-indexed

        for node in self._root.children:
            actual = _unwrap_export(node) or node

            if actual.start_point[0] == target_line:
                return actual

            # Check inside class bodies for methods
            if actual.type in ("class_declaration", "class"):
                body = actual.child_by_field_name("body")
                if body:
                    for child in body.children:
                        if child.start_point[0] == target_line:
                            return child

            # Check variable declarations (arrow functions)
            if actual.type in ("lexical_declaration", "variable_declaration"):
                for decl in _children_of_type(actual, "variable_declarator"):
                    value = decl.child_by_field_name("value")
                    if value and actual.start_point[0] == target_line:
                        return value

        return None

    # ── Helpers ────────────────────────────────────────────────────────

    def _extract_params(self, node) -> list[str]:
        """Extract parameter names from a function/method node."""
        params_node = node.child_by_field_name("parameters")
        if params_node is None:
            return []

        params: list[str] = []
        for child in params_node.children:
            if child.type in ("identifier", "required_parameter", "optional_parameter"):
                name = child.child_by_field_name("pattern") or child
                if name.type == "identifier":
                    text = _node_text(name, self._source_bytes)
                    if text == "this":
                        continue
                    # Check for type_annotation child (TS: "baseUrl: string")
                    type_ann = _child_of_type(child, "type_annotation")
                    if type_ann:
                        # type_annotation text includes ": ", strip it
                        ann_text = _node_text(type_ann, self._source_bytes).lstrip(": ")
                        params.append(f"{text}: {ann_text}")
                    else:
                        params.append(text)
            elif child.type == "rest_pattern":
                ident = _child_of_type(child, "identifier")
                if ident:
                    params.append(f"...{_node_text(ident, self._source_bytes)}")

        return params

    def _extract_return_type(self, node) -> str:
        """Extract return type annotation (TS only)."""
        ret = node.child_by_field_name("return_type")
        if ret:
            # Skip the ": " prefix
            text = _node_text(ret, self._source_bytes).lstrip(": ")
            return text
        return ""

    def _extract_class_heritage(self, node) -> list[str]:
        """Extract base class names from a class declaration."""
        bases: list[str] = []
        heritage = _child_of_type(node, "class_heritage")
        if heritage:
            for child in heritage.children:
                if child.type == "identifier":
                    bases.append(_node_text(child, self._source_bytes))
                elif child.type == "member_expression":
                    bases.append(_node_text(child, self._source_bytes))
        return bases

    def _call_target_name(self, call_node) -> str | None:
        fn = call_node.child_by_field_name("function")
        if fn is None:
            return None
        if fn.type == "identifier":
            return _node_text(fn, self._source_bytes)
        if fn.type == "member_expression":
            return _node_text(fn, self._source_bytes)
        return None

    def _new_target_name(self, new_node) -> str | None:
        """Extract the constructor name from `new Foo()`."""
        for child in new_node.children:
            if child.type == "identifier":
                return _node_text(child, self._source_bytes)
            if child.type == "member_expression":
                return _node_text(child, self._source_bytes)
        return None


# ── Module-name derivation for JS/TS ─────────────────────────────────

def derive_js_module_name(rel_path: str) -> str:
    """Convert a JS/TS file path to a module-like qualified name.

    Examples:
        "src/components/App.tsx" → "src.components.App"
        "lib/utils/index.js"    → "lib.utils.index"
    """
    path = rel_path.replace(os.sep, "/")
    # Remove extension
    for ext in (".tsx", ".ts", ".jsx", ".js", ".mjs", ".cjs"):
        if path.endswith(ext):
            path = path[:-len(ext)]
            break
    return path.replace("/", ".").replace("-", "_")


# ── Tree-sitter helpers ──────────────────────────────────────────────

def _get_language(language: str):
    """Return the tree-sitter Language object for a given language name."""
    mapping = {
        "javascript": _JS_LANGUAGE,
        "typescript": _TS_LANGUAGE,
        "tsx": _TSX_LANGUAGE,
    }
    lang = mapping.get(language)
    if lang is None:
        raise ValueError(f"Unsupported language: {language}")
    return lang


def _node_text(node, source_bytes: bytes) -> str:
    return source_bytes[node.start_byte:node.end_byte].decode("utf-8", errors="replace")


def _child_of_type(node, type_name: str):
    for child in node.children:
        if child.type == type_name:
            return child
    return None


def _children_of_type(node, type_name: str) -> list:
    return [c for c in node.children if c.type == type_name]


def _unwrap_export(node):
    """If node is an export_statement, return its declaration child."""
    if node.type == "export_statement":
        decl = node.child_by_field_name("declaration")
        if decl:
            return decl
        for child in node.children:
            if child.type in ("function_declaration", "class_declaration",
                              "lexical_declaration", "variable_declaration"):
                return child
    return None


def _walk_tree(node):
    """Depth-first walk of a tree-sitter node."""
    yield node
    for child in node.children:
        yield from _walk_tree(child)


def _strip_quotes(s: str) -> str:
    if len(s) >= 2 and s[0] in ('"', "'", "`") and s[-1] == s[0]:
        return s[1:-1]
    return s
