"""Render the final CODEBASE_INDEX.md output."""

from __future__ import annotations

import os
from collections import defaultdict
from datetime import date

from codebase_indexer.compressor import group_files_by_type
from codebase_indexer.config import SKIP_DIRS, IndexConfig
from codebase_indexer.models import DirectorySummary, FileSummary, ProjectInfo


def _format_size(size_bytes: int) -> str:
    if size_bytes < 1024:
        return f"{size_bytes} B"
    if size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} KB"
    return f"{size_bytes / (1024 * 1024):.1f} MB"


def _to_posix(path: str) -> str:
    """Normalize path separators to forward slashes for display."""
    return path.replace(os.sep, "/")


def _build_dir_tree(root: str, max_depth: int, collapsed_prefixes: set[str]) -> str:
    """Build a visual directory tree, collapsing vendor dirs."""
    root = os.path.abspath(root)
    lines = [os.path.basename(root) + "/"]

    def _walk(dirpath: str, prefix: str, depth: int):
        if depth >= max_depth:
            return
        try:
            entries = sorted(os.listdir(dirpath))
        except OSError:
            return
        dirs = [e for e in entries
                if os.path.isdir(os.path.join(dirpath, e)) and e not in SKIP_DIRS]

        for i, d in enumerate(dirs):
            is_last = (i == len(dirs) - 1)
            connector = "└── " if is_last else "├── "
            rel = os.path.relpath(os.path.join(dirpath, d), root)

            is_collapsed = rel in collapsed_prefixes or any(
                rel.startswith(p + os.sep) for p in collapsed_prefixes
            )

            if is_collapsed:
                lines.append(f"{prefix}{connector}{d}/ (collapsed)")
            else:
                lines.append(f"{prefix}{connector}{d}/")
                extension = "    " if is_last else "│   "
                _walk(os.path.join(dirpath, d), prefix + extension, depth + 1)

    _walk(root, "", 0)
    return "\n".join(lines)


def _render_file(f: FileSummary) -> list[str]:
    """Render a single file entry."""
    lines = [f"- **{f.path}** ({_format_size(f.size_bytes)})"]
    for sl in f.summary_lines:
        lines.append(f"  - {sl}")
    return lines


def _group_files_by_dir(
    files: list[FileSummary], project_path: str,
) -> dict[str, list[FileSummary]]:
    """Group files by their directory relative to the project root."""
    groups: dict[str, list[FileSummary]] = defaultdict(list)
    for f in files:
        if project_path:
            if not f.rel_path.startswith(project_path + os.sep) and f.rel_path != project_path:
                continue
            rel = os.path.relpath(f.rel_path, project_path)
        else:
            if os.sep in f.rel_path:
                continue
            rel = f.rel_path

        dir_part = os.path.dirname(rel)
        groups[dir_part].append(f)

    return dict(sorted(groups.items()))


def _build_quick_reference(files: list[FileSummary]) -> list[str]:
    """Build a quick-reference section for common AI queries."""
    entry_points: list[str] = []
    notebooks: list[str] = []
    data_files: list[tuple[int, str]] = []
    all_deps: list[str] = []

    for f in files:
        if f.path.lower() in ("main.py", "__main__.py", "app.py", "index.py"):
            desc = ""
            for sl in f.summary_lines:
                if sl.startswith("Docstring: "):
                    desc = sl[11:]
                    break
            label = f"{_to_posix(f.rel_path)} ({desc})" if desc else _to_posix(f.rel_path)
            entry_points.append(label)

        if f.file_type == ".ipynb":
            notebooks.append(_to_posix(f.rel_path))

        if f.file_type == ".csv" and f.summary_lines:
            label = f"{_to_posix(f.rel_path)} ({_format_size(f.size_bytes)})"
            data_files.append((f.size_bytes, label))

        if f.path.lower() == "requirements.txt":
            for sl in f.summary_lines:
                if sl.startswith("Packages: "):
                    all_deps.extend(p.strip() for p in sl[10:].split(","))

    lines = ["## Quick Reference"]

    if entry_points:
        lines.append(f"**Entry points:** {', '.join(entry_points[:5])}")

    if notebooks:
        nb_display = ", ".join(notebooks[:6])
        if len(notebooks) > 6:
            nb_display += f" (+{len(notebooks) - 6} more)"
        lines.append(f"**Notebooks:** {nb_display}")

    if data_files:
        data_files.sort(key=lambda x: -x[0])
        df_display = ", ".join(label for _, label in data_files[:5])
        if len(data_files) > 5:
            df_display += f" (+{len(data_files) - 5} more)"
        lines.append(f"**Data:** {df_display}")

    if all_deps:
        seen: set[str] = set()
        unique: list[str] = []
        for d in all_deps:
            if d.lower() not in seen:
                seen.add(d.lower())
                unique.append(d)
        lines.append(f"**Dependencies:** {', '.join(unique[:15])}")

    lines.append("")
    return lines


def _deduplicate_files(
    files: list[FileSummary], projects: list[ProjectInfo],
) -> dict[str, set[str]]:
    """Track which rel_paths should be skipped per project to avoid duplicates.

    Files are shown under the deepest matching project only.
    """
    sorted_projects = sorted(
        [p for p in projects if p.path],
        key=lambda p: p.path.count(os.sep),
        reverse=True,
    )

    file_owner: dict[str, str] = {}
    for f in files:
        for project in sorted_projects:
            if f.rel_path.startswith(project.path + os.sep):
                file_owner[f.rel_path] = project.path
                break

    skip_sets: dict[str, set[str]] = defaultdict(set)
    for rel_path, owner_path in file_owner.items():
        for project in projects:
            if project.path and project.path != owner_path:
                if owner_path.startswith(project.path + os.sep):
                    skip_sets[project.path].add(rel_path)

    return dict(skip_sets)


def render(
    config: IndexConfig,
    files: list[FileSummary],
    projects: list[ProjectInfo],
    collapsed_dirs: list[DirectorySummary],
    collapsed_prefixes: set[str],
) -> str:
    """Generate the complete CODEBASE_INDEX.md content."""
    parts: list[str] = []
    repo_name = os.path.basename(config.root_path)

    # Header
    parts.append(f"# CODEBASE INDEX: {repo_name}")
    parts.append(f"> Auto-generated {date.today().isoformat()}. Optimized for AI assistant context.\n")

    # Overview
    parts.append("## Overview")
    root_project = projects[0] if projects else None
    if root_project and root_project.readme_excerpt:
        parts.append(root_project.readme_excerpt)
        parts.append("")

    total_files = len(files)
    type_counts: dict[str, int] = {}
    for f in files:
        type_counts[f.file_type] = type_counts.get(f.file_type, 0) + 1
    type_summary = " | ".join(
        f"{ext}: {c}" for ext, c in
        sorted(type_counts.items(), key=lambda x: -x[1])[:10]
    )
    parts.append(f"**Stats:** {total_files} files | {type_summary}\n")

    # Quick Reference
    parts.extend(_build_quick_reference(files))

    # Sub-Projects table
    sub_projects = [p for p in projects if p.path]
    if sub_projects:
        parts.append("## Sub-Projects")
        parts.append("| Project | Path | Files | Description |")
        parts.append("|---------|------|-------|-------------|")
        for p in sub_projects:
            excerpt = p.readme_excerpt[:100] + "..." if len(p.readme_excerpt) > 100 else p.readme_excerpt
            parts.append(f"| {p.name} | `{_to_posix(p.path)}/` | {p.total_files} | {excerpt} |")
        parts.append("")

    # Directory tree
    parts.append("## Directory Tree")
    parts.append("```")
    parts.append(_build_dir_tree(config.root_path, config.max_tree_depth, collapsed_prefixes))
    parts.append("```\n")

    # Collapsed vendor directories
    if collapsed_dirs:
        parts.append("## Collapsed Directories")
        parts.append("_These vendor/dependency directories are summarized to save space._\n")
        for d in collapsed_dirs:
            parts.append(f"- **{_to_posix(d.path)}/**: {d.description}")
        parts.append("")

    # Compute deduplication
    skip_sets = _deduplicate_files(files, projects)

    # Files by project
    parts.append("## Files\n")

    for project in projects:
        if project.path:
            parts.append(f"### Project: {project.name}")
            if project.readme_excerpt:
                parts.append(f"_{project.readme_excerpt[:200]}_\n")
        else:
            parts.append("### Root")

        project_skip = skip_sets.get(project.path, set()) if project.path else set()

        dir_groups = _group_files_by_dir(files, project.path)
        for dir_path, dir_files in dir_groups.items():
            # Filter out files that belong to a deeper project
            dir_files = [f for f in dir_files if f.rel_path not in project_skip]
            if not dir_files:
                continue

            if dir_path:
                display_dir = os.path.join(project.path, dir_path) if project.path else dir_path
                parts.append(f"#### {_to_posix(display_dir)}/")
            elif project.path:
                parts.append(f"#### {_to_posix(project.path)}/")

            detailed, group_lines = group_files_by_type(dir_files)
            for f in sorted(detailed, key=lambda x: (x.priority, x.path.lower())):
                parts.extend(_render_file(f))

            for gl in group_lines:
                parts.append(gl)

            parts.append("")

    return "\n".join(parts)
