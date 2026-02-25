"""Content extractors — pull metadata from different file types."""

from __future__ import annotations

import ast
import csv
import json


def extract_python(filepath: str) -> list[str]:
    with open(filepath, encoding="utf-8", errors="replace") as f:
        source = f.read()
    tree = ast.parse(source, filename=filepath)
    lines: list[str] = []

    docstring = ast.get_docstring(tree)
    if docstring:
        lines.append(f"Docstring: {docstring.split(chr(10))[0][:120]}")

    classes = [n.name for n in ast.walk(tree) if isinstance(n, ast.ClassDef)]
    if classes:
        lines.append(f"Classes: {', '.join(classes)}")

    public_funcs = []
    private_count = 0
    for node in ast.iter_child_nodes(tree):
        if isinstance(node, ast.FunctionDef):
            params = [a.arg for a in node.args.args if a.arg != "self"]
            sig = f"{node.name}({', '.join(params)})"
            if node.name.startswith("_"):
                private_count += 1
            else:
                public_funcs.append(sig)
        elif isinstance(node, ast.ClassDef):
            for child in ast.iter_child_nodes(node):
                if isinstance(child, ast.FunctionDef):
                    params = [a.arg for a in child.args.args if a.arg != "self"]
                    sig = f"{node.name}.{child.name}({', '.join(params)})"
                    if child.name.startswith("_"):
                        private_count += 1
                    else:
                        public_funcs.append(sig)
    if public_funcs or private_count:
        display = ", ".join(public_funcs[:12])
        if len(public_funcs) > 12:
            display += f" ... (+{len(public_funcs) - 12} more)"
        if private_count:
            suffix = f" (+{private_count} private)"
            display = f"{display}{suffix}" if display else f"{private_count} private methods"
        lines.append(f"Functions: {display}")

    imports = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            imports.add(node.module.split(".")[0])
    stdlib_skip = {
        "__future__", "os", "sys", "json", "csv", "re", "math", "pathlib", "typing",
        "datetime", "collections", "itertools", "functools", "io",
        "copy", "dataclasses", "argparse", "textwrap", "abc", "enum",
        "subprocess", "fnmatch", "glob", "shutil", "tempfile",
        "unittest", "logging", "hashlib", "struct", "string",
    }
    notable = sorted(imports - stdlib_skip)
    if notable:
        lines.append(f"Imports: {', '.join(notable[:20])}")

    return lines


def extract_notebook(filepath: str) -> list[str]:
    with open(filepath, encoding="utf-8", errors="replace") as f:
        nb = json.load(f)
    cells = nb.get("cells", [])
    code_count = sum(1 for c in cells if c.get("cell_type") == "code")
    md_count = sum(1 for c in cells if c.get("cell_type") == "markdown")
    lines = [f"Cells: {code_count} code, {md_count} markdown"]

    headings = []
    for cell in cells:
        if cell.get("cell_type") == "markdown":
            for line in cell.get("source", []):
                stripped = line.strip()
                if stripped.startswith("#"):
                    text = stripped.lstrip("#").strip()
                    if text:  # Skip empty headings like bare "#"
                        headings.append(text[:80])
    if headings:
        display = " → ".join(headings[:10])
        if len(headings) > 10:
            display += f" ... (+{len(headings) - 10} more)"
        lines.append(f"Headings: {display}")

    imports = set()
    for cell in cells:
        if cell.get("cell_type") == "code":
            for line in cell.get("source", []):
                stripped = line.strip()
                if stripped.startswith("import ") or stripped.startswith("from "):
                    parts = stripped.split()
                    if len(parts) >= 2:
                        imports.add(parts[1].split(".")[0])
    if imports:
        lines.append(f"Imports: {', '.join(sorted(imports)[:15])}")
    return lines


def _estimate_csv_rows(filepath: str, size_bytes: int, sample_rows: int = 100) -> int:
    """Estimate row count from file size and average row length."""
    with open(filepath, encoding="utf-8", errors="replace") as f:
        header_line = f.readline()
        sample_bytes = len(header_line.encode("utf-8", errors="replace"))
        rows_read = 0
        for line in f:
            sample_bytes += len(line.encode("utf-8", errors="replace"))
            rows_read += 1
            if rows_read >= sample_rows:
                break
    if rows_read == 0:
        return 0
    avg_row_bytes = (sample_bytes - len(header_line.encode("utf-8", errors="replace"))) / rows_read
    if avg_row_bytes == 0:
        return rows_read
    remaining_bytes = size_bytes - sample_bytes
    return rows_read + int(remaining_bytes / avg_row_bytes)


def extract_csv_file(filepath: str, size_bytes: int) -> list[str]:
    lines: list[str] = []
    with open(filepath, encoding="utf-8", errors="replace") as f:
        reader = csv.reader(f)
        header = next(reader, None)
        if header:
            display = ", ".join(header[:12])
            if len(header) > 12:
                display += f" ... (+{len(header) - 12} more)"
            lines.append(f"Columns ({len(header)}): {display}")

            if size_bytes > 1 * 1024 * 1024:
                # Large file: estimate rows instead of counting every one
                estimated = _estimate_csv_rows(filepath, size_bytes)
                lines.append(f"Rows: ~{estimated:,} (estimated)")
            elif size_bytes <= 50 * 1024 * 1024:
                row_count = sum(1 for _ in reader)
                lines.append(f"Rows: {row_count:,}")
    return lines


def extract_markdown(filepath: str) -> list[str]:
    headings = []
    with open(filepath, encoding="utf-8", errors="replace") as f:
        for line in f:
            stripped = line.strip()
            if stripped.startswith("#"):
                text = stripped.lstrip("#").strip()
                if text:
                    headings.append(text[:80])
                if len(headings) >= 15:
                    break
    return [f"Headings: {' → '.join(headings)}"] if headings else []


def extract_requirements(filepath: str) -> list[str]:
    packages = []
    with open(filepath, encoding="utf-8", errors="replace") as f:
        for line in f:
            stripped = line.strip()
            if stripped and not stripped.startswith("#"):
                packages.append(stripped.split("==")[0].split(">=")[0].split("<=")[0])
    if packages:
        return [f"Packages: {', '.join(packages[:25])}"]
    return []


def extract_package_json(filepath: str) -> list[str]:
    with open(filepath, encoding="utf-8", errors="replace") as f:
        data = json.load(f)
    lines: list[str] = []
    if data.get("name"):
        lines.append(f"Name: {data['name']}")
    deps = list(data.get("dependencies", {}).keys())
    dev_deps = list(data.get("devDependencies", {}).keys())
    if deps:
        lines.append(f"Dependencies: {', '.join(deps[:15])}")
    if dev_deps:
        lines.append(f"Dev dependencies: {', '.join(dev_deps[:10])}")
    return lines


def extract_yaml(filepath: str) -> list[str]:
    """Extract top-level keys from YAML files."""
    keys: list[str] = []
    with open(filepath, encoding="utf-8", errors="replace") as f:
        for line in f:
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            # Top-level keys have no leading whitespace
            if not line[0].isspace() and ":" in stripped:
                key = stripped.split(":")[0].strip().rstrip(":")
                if key and not key.startswith("-"):
                    keys.append(key)
                    if len(keys) >= 20:
                        break
    if keys:
        return [f"Top-level keys: {', '.join(keys)}"]
    return []


def extract_toml(filepath: str) -> list[str]:
    """Extract section headers from TOML files."""
    sections: list[str] = []
    with open(filepath, encoding="utf-8", errors="replace") as f:
        for line in f:
            stripped = line.strip()
            if stripped.startswith("[") and stripped.endswith("]"):
                sections.append(stripped)
                if len(sections) >= 15:
                    break
    if sections:
        return [f"Sections: {', '.join(sections)}"]
    return []


def extract_sql(filepath: str) -> list[str]:
    """Extract CREATE TABLE names and header comments from SQL files."""
    import re
    tables: list[str] = []
    comments: list[str] = []
    with open(filepath, encoding="utf-8", errors="replace") as f:
        for line in f:
            stripped = line.strip()
            match = re.match(r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?[`\"]?(\w+)", stripped, re.IGNORECASE)
            if match:
                tables.append(match.group(1))
            elif stripped.startswith("--") and len(comments) < 3:
                text = stripped.lstrip("- ").strip()
                if text and len(text) > 5:
                    comments.append(text[:80])
    lines: list[str] = []
    if tables:
        lines.append(f"Tables: {', '.join(tables[:15])}")
    if comments:
        lines.append(f"Comments: {'; '.join(comments)}")
    return lines


def extract_dockerfile(filepath: str) -> list[str]:
    """Extract FROM base image and EXPOSE ports from Dockerfiles."""
    lines_out: list[str] = []
    with open(filepath, encoding="utf-8", errors="replace") as f:
        for line in f:
            stripped = line.strip()
            upper = stripped.upper()
            if upper.startswith("FROM "):
                lines_out.append(f"Base: {stripped[5:].strip()}")
            elif upper.startswith("EXPOSE "):
                lines_out.append(f"Expose: {stripped[7:].strip()}")
    return lines_out[:5]


def extract_shell(filepath: str) -> list[str]:
    """Extract shebang and description comment from shell scripts."""
    lines_out: list[str] = []
    with open(filepath, encoding="utf-8", errors="replace") as f:
        for i, line in enumerate(f):
            stripped = line.strip()
            if i == 0 and stripped.startswith("#!"):
                lines_out.append(f"Shebang: {stripped}")
            elif stripped.startswith("# Description:") or stripped.startswith("# description:"):
                lines_out.append(stripped[2:].strip())
            if i > 10:
                break
    return lines_out


def extract_env_example(filepath: str) -> list[str]:
    """List variable names from .env.example files (without values)."""
    vars_found: list[str] = []
    with open(filepath, encoding="utf-8", errors="replace") as f:
        for line in f:
            stripped = line.strip()
            if stripped and not stripped.startswith("#") and "=" in stripped:
                var_name = stripped.split("=")[0].strip()
                if var_name:
                    vars_found.append(var_name)
    if vars_found:
        return [f"Variables: {', '.join(vars_found[:20])}"]
    return []


def extract_javascript(filepath: str) -> list[str]:
    """Extract functions, classes, imports from JS/JSX files via tree-sitter."""
    try:
        from codebase_indexer.graph.treesitter_analyzer import (
            TreeSitterAnalyzer,
            derive_js_module_name,
            tree_sitter_available,
        )
        if not tree_sitter_available():
            return _extract_js_fallback(filepath)
    except ImportError:
        return _extract_js_fallback(filepath)

    with open(filepath, encoding="utf-8", errors="replace") as f:
        source = f.read()

    module_name = derive_js_module_name(filepath)
    analyzer = TreeSitterAnalyzer(source, module_name, filepath, "javascript")
    return _symbols_to_summary_lines(analyzer.extract_symbols())


def extract_typescript(filepath: str) -> list[str]:
    """Extract functions, classes, imports from TS/TSX files via tree-sitter."""
    try:
        from codebase_indexer.graph.treesitter_analyzer import (
            TreeSitterAnalyzer,
            derive_js_module_name,
            tree_sitter_available,
        )
        if not tree_sitter_available():
            return _extract_js_fallback(filepath)
    except ImportError:
        return _extract_js_fallback(filepath)

    with open(filepath, encoding="utf-8", errors="replace") as f:
        source = f.read()

    ext = filepath.rsplit(".", 1)[-1].lower()
    language = "tsx" if ext == "tsx" else "typescript"
    module_name = derive_js_module_name(filepath)
    analyzer = TreeSitterAnalyzer(source, module_name, filepath, language)
    return _symbols_to_summary_lines(analyzer.extract_symbols())


def _symbols_to_summary_lines(symbols) -> list[str]:
    """Convert SymbolNode list to markdown summary lines."""
    from codebase_indexer.graph.models import SymbolType

    classes = [s for s in symbols if s.symbol_type == SymbolType.CLASS]
    functions = [s for s in symbols if s.symbol_type == SymbolType.FUNCTION]
    methods = [s for s in symbols if s.symbol_type == SymbolType.METHOD]

    lines: list[str] = []
    if classes:
        lines.append(f"Classes: {', '.join(s.name for s in classes)}")
    if functions:
        public = [s for s in functions if s.is_public]
        private_count = len(functions) - len(public)
        display = ", ".join(s.signature for s in public[:12])
        if len(public) > 12:
            display += f" ... (+{len(public) - 12} more)"
        if private_count:
            suffix = f" (+{private_count} private)"
            display = f"{display}{suffix}" if display else f"{private_count} private"
        if display:
            lines.append(f"Functions: {display}")
    if methods:
        public = [s for s in methods if s.is_public]
        if public:
            display = ", ".join(f"{s.qualified_name.rsplit('.', 2)[-2]}.{s.name}" for s in public[:10])
            if len(public) > 10:
                display += f" ... (+{len(public) - 10} more)"
            lines.append(f"Methods: {display}")
    return lines


def _extract_js_fallback(filepath: str) -> list[str]:
    """Regex-based fallback for JS/TS when tree-sitter is unavailable."""
    import re

    functions: list[str] = []
    classes: list[str] = []
    imports: set[str] = set()

    with open(filepath, encoding="utf-8", errors="replace") as f:
        for line in f:
            stripped = line.strip()
            # function declarations
            m = re.match(r"(?:export\s+)?(?:async\s+)?function\s+(\w+)", stripped)
            if m:
                functions.append(m.group(1))
                continue
            # class declarations
            m = re.match(r"(?:export\s+)?class\s+(\w+)", stripped)
            if m:
                classes.append(m.group(1))
                continue
            # const arrow = (...) =>
            m = re.match(r"(?:export\s+)?(?:const|let|var)\s+(\w+)\s*=\s*(?:async\s+)?\(", stripped)
            if m:
                functions.append(m.group(1))
                continue
            # imports
            m = re.match(r"import\s+.*from\s+['\"]([^'\"]+)", stripped)
            if m:
                imports.add(m.group(1).split("/")[-1])
            m = re.match(r"(?:const|let|var)\s+\w+\s*=\s*require\(['\"]([^'\"]+)", stripped)
            if m:
                imports.add(m.group(1).split("/")[-1])

    lines: list[str] = []
    if classes:
        lines.append(f"Classes: {', '.join(classes[:10])}")
    if functions:
        lines.append(f"Functions: {', '.join(functions[:12])}")
    if imports:
        lines.append(f"Imports: {', '.join(sorted(imports)[:15])}")
    return lines


def extract_file(filepath: str, filename: str, ext: str, size_bytes: int) -> list[str]:
    """Dispatch to the appropriate extractor based on file type."""
    try:
        if ext == ".py":
            return extract_python(filepath)
        if ext == ".ipynb":
            return extract_notebook(filepath)
        if ext == ".csv":
            return extract_csv_file(filepath, size_bytes)
        if filename.lower() == "requirements.txt":
            return extract_requirements(filepath)
        if filename.lower() == "package.json":
            return extract_package_json(filepath)
        if ext == ".md":
            return extract_markdown(filepath)
        if ext in (".yaml", ".yml"):
            return extract_yaml(filepath)
        if ext == ".toml":
            return extract_toml(filepath)
        if ext == ".sql":
            return extract_sql(filepath)
        if ext in (".sh", ".bash"):
            return extract_shell(filepath)
        if ext in (".js", ".jsx", ".mjs", ".cjs"):
            return extract_javascript(filepath)
        if ext in (".ts", ".tsx"):
            return extract_typescript(filepath)
        if filename.lower() in ("dockerfile", "dockerfile.dev", "dockerfile.prod"):
            return extract_dockerfile(filepath)
        if filename.lower() in (".env.example", ".env.template", ".env.sample"):
            return extract_env_example(filepath)
    except Exception as e:
        return [f"(parse error: {type(e).__name__}: {e})"]
    return []
