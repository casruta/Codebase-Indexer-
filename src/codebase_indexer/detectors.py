"""Detect project boundaries and vendor directories."""

from __future__ import annotations

import os
from collections import Counter

from codebase_indexer.config import BINARY_EXTS, VENDOR_DIR_NAMES, IndexConfig
from codebase_indexer.models import DirectorySummary, FileSummary, ProjectInfo


def _read_readme_excerpt(filepath: str, max_lines: int = 5) -> tuple[str, str]:
    """Extract project name (first heading) and excerpt from a README."""
    name = ""
    excerpt_lines: list[str] = []
    try:
        with open(filepath, encoding="utf-8", errors="replace") as f:
            for line in f:
                stripped = line.strip()
                if not name and stripped.startswith("# "):
                    name = stripped.lstrip("# ").strip()
                    continue
                if name and stripped and not stripped.startswith("#"):
                    # Skip markdown tables, link references, and code fences
                    if stripped.startswith("|") or stripped.startswith("---") or stripped.startswith("[") or stripped.startswith("`"):
                        continue
                    excerpt_lines.append(stripped)
                    if len(excerpt_lines) >= max_lines:
                        break
    except OSError:
        pass
    excerpt = " ".join(excerpt_lines)
    if len(excerpt) > 300:
        # Truncate at the last sentence boundary within 300 chars
        truncated = excerpt[:300]
        last_period = max(truncated.rfind(". "), truncated.rfind("! "), truncated.rfind("? "))
        if last_period > 100:
            excerpt = truncated[:last_period + 1]
        else:
            excerpt = truncated[:297] + "..."
    return name, excerpt


def detect_projects(
    root: str, files: list[FileSummary],
) -> list[ProjectInfo]:
    """Identify sub-projects by scanning for README.md files at depth 1-2."""
    projects: list[ProjectInfo] = []
    seen_dirs: set[str] = set()

    # Group files by their top-level directory
    dir_files: dict[str, list[FileSummary]] = {}
    for f in files:
        parts = f.rel_path.split(os.sep)
        if len(parts) == 1:
            dir_files.setdefault("", []).append(f)
        else:
            dir_files.setdefault(parts[0], []).append(f)

    # Check each directory for project signals
    for dirpath, dir_file_list in sorted(dir_files.items()):
        if not dirpath or dirpath in seen_dirs:
            continue

        score = 0
        readme_path = ""
        has_pkg_manager = False

        # Check for README.md at this level or one level deeper
        for f in dir_file_list:
            rel_parts = f.rel_path.split(os.sep)
            depth_in_dir = len(rel_parts) - 1  # depth relative to this dir

            if f.path.lower() == "readme.md" and depth_in_dir <= 1:
                score += 10
                readme_path = os.path.join(root, f.rel_path)
            elif f.path.lower() in ("requirements.txt", "package.json", "pyproject.toml"):
                if depth_in_dir <= 1:
                    score += 5
                    has_pkg_manager = True

        # Count source files
        py_count = sum(1 for f in dir_file_list if f.file_type in (".py", ".ipynb"))
        if py_count >= 3:
            score += 3

        if score >= 8:
            name, excerpt = ("", "")
            if readme_path:
                name, excerpt = _read_readme_excerpt(readme_path)
            if not name:
                name = dirpath

            # Collect file type counts
            type_counts: dict[str, int] = {}
            for f in dir_file_list:
                type_counts[f.file_type] = type_counts.get(f.file_type, 0) + 1

            # Collect dependencies
            deps: list[str] = []
            for f in dir_file_list:
                if f.path.lower() == "requirements.txt":
                    for line in f.summary_lines:
                        if line.startswith("Packages:"):
                            deps = [p.strip() for p in line[9:].split(",")]
                elif f.path.lower() == "package.json":
                    for line in f.summary_lines:
                        if line.startswith("Dependencies:"):
                            deps = [p.strip() for p in line[13:].split(",")]

            projects.append(ProjectInfo(
                name=name,
                path=dirpath,
                readme_excerpt=excerpt,
                total_files=len(dir_file_list),
                file_type_counts=type_counts,
                dependencies=deps,
            ))
            seen_dirs.add(dirpath)

    # Root project (always present)
    root_readme = os.path.join(root, "README.md")
    root_name, root_excerpt = ("", "")
    if os.path.isfile(root_readme):
        root_name, root_excerpt = _read_readme_excerpt(root_readme)
    if not root_name:
        root_name = os.path.basename(root)

    root_files = dir_files.get("", [])
    root_type_counts: dict[str, int] = {}
    for f in root_files:
        root_type_counts[f.file_type] = root_type_counts.get(f.file_type, 0) + 1

    projects.insert(0, ProjectInfo(
        name=root_name,
        path="",
        readme_excerpt=root_excerpt,
        total_files=len(root_files),
        file_type_counts=root_type_counts,
    ))

    return projects


def _is_vendor_like(dir_path: str, dir_files: list[FileSummary], threshold: int) -> bool:
    """Heuristic: is this directory a vendor/dependency directory?"""
    basename = os.path.basename(dir_path).lower()

    # Known vendor directory names (exact match)
    if basename in VENDOR_DIR_NAMES:
        return True

    # Don't collapse data directories — they contain user content
    data_keywords = {"data", "budget", "raw", "clean", "analysis", "plots", "output"}
    if basename in data_keywords:
        return False

    # Heuristic: needs many files to trigger
    if len(dir_files) < threshold:
        return False

    ext_counts = Counter(f.file_type for f in dir_files)
    if not ext_counts:
        return False

    # Only collapse if overwhelmingly one type (>85%) AND no source code
    has_source = any(f.file_type in (".py", ".ipynb", ".js", ".ts") for f in dir_files)
    if has_source:
        return False

    most_common_ext, most_common_count = ext_counts.most_common(1)[0]
    ratio = most_common_count / len(dir_files)

    if ratio > 0.85:
        return True

    # >90% binary files with 50+ files = likely vendor
    binary_count = sum(1 for f in dir_files if f.file_type in BINARY_EXTS)
    if len(dir_files) >= 50 and binary_count / len(dir_files) > 0.90:
        return True

    return False


def _format_size(size_bytes: int) -> str:
    if size_bytes < 1024:
        return f"{size_bytes} B"
    if size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} KB"
    return f"{size_bytes / (1024 * 1024):.1f} MB"


def detect_vendor_directories(
    root: str,
    files: list[FileSummary],
    config: IndexConfig,
) -> tuple[list[DirectorySummary], set[str]]:
    """Find vendor directories and create collapsed summaries.

    Returns:
        - List of DirectorySummary for collapsed directories
        - Set of relative directory prefixes that were collapsed
    """
    # Group files by their top-level (or second-level) directory
    dir_groups: dict[str, list[FileSummary]] = {}
    for f in files:
        parts = f.rel_path.split(os.sep)
        # Try depth-1 and depth-2 groupings
        for depth in (1, 2, 3):
            if len(parts) > depth:
                prefix = os.sep.join(parts[:depth])
                dir_groups.setdefault(prefix, []).append(f)

    collapsed: list[DirectorySummary] = []
    collapsed_prefixes: set[str] = set()

    for dir_path, dir_files in sorted(dir_groups.items(), key=lambda x: -len(x[1])):
        # Skip if already within a collapsed parent
        if any(dir_path.startswith(p + os.sep) for p in collapsed_prefixes):
            continue

        if not _is_vendor_like(dir_path, dir_files, config.vendor_collapse_threshold):
            continue

        ext_counts = Counter(f.file_type for f in dir_files)
        total_size = sum(f.size_bytes for f in dir_files)

        breakdown_parts = []
        for ext, count in ext_counts.most_common(5):
            label = ext.lstrip(".").upper() if ext else "other"
            breakdown_parts.append(f"{count} {label}")

        description = (
            f"{len(dir_files)} files ({_format_size(total_size)}): "
            + ", ".join(breakdown_parts)
        )

        collapsed.append(DirectorySummary(
            path=dir_path,
            description=description,
            file_count=len(dir_files),
            total_size=total_size,
            type_breakdown=dict(ext_counts),
        ))
        collapsed_prefixes.add(dir_path)

    return collapsed, collapsed_prefixes
