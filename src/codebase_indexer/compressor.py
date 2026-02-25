"""Priority assignment and budget-based compression."""

from __future__ import annotations

import os
from collections import Counter

from codebase_indexer.config import BINARY_EXTS, IMAGE_EXTS
from codebase_indexer.models import FileSummary


# File importance — lower number = more important
_PRIORITY_CRITICAL = 1  # README, main entry points
_PRIORITY_IMPORTANT = 2  # .py scripts, .ipynb notebooks
_PRIORITY_USEFUL = 3  # Other source, config files
_PRIORITY_REFERENCE = 4  # CSV schemas, docs
_PRIORITY_OPTIONAL = 5  # Binary, images, large data


def assign_priorities(files: list[FileSummary]) -> None:
    """Set priority on each FileSummary based on file importance."""
    for f in files:
        name_lower = f.path.lower()
        ext = f.file_type

        if name_lower in ("readme.md", "claude.md"):
            f.priority = _PRIORITY_CRITICAL
        elif name_lower in ("main.py", "__main__.py", "index.py", "app.py"):
            f.priority = _PRIORITY_CRITICAL
        elif ext == ".py":
            f.priority = _PRIORITY_IMPORTANT
        elif ext == ".ipynb":
            f.priority = _PRIORITY_IMPORTANT
        elif name_lower in ("package.json", "requirements.txt", "pyproject.toml"):
            f.priority = _PRIORITY_IMPORTANT
        elif ext in (".js", ".ts", ".jsx", ".tsx", ".html", ".css"):
            f.priority = _PRIORITY_USEFUL
        elif ext == ".md":
            f.priority = _PRIORITY_USEFUL
        elif ext == ".csv" and f.size_bytes < 1 * 1024 * 1024:
            f.priority = _PRIORITY_REFERENCE
        elif ext in BINARY_EXTS or ext in IMAGE_EXTS:
            f.priority = _PRIORITY_OPTIONAL
        elif ext == ".csv":
            f.priority = _PRIORITY_OPTIONAL
        else:
            f.priority = _PRIORITY_USEFUL


def _estimate_file_lines(f: FileSummary) -> int:
    """Estimate how many output lines a file will consume."""
    return 2 + len(f.summary_lines)  # header + summary + blank


def _format_size(size_bytes: int) -> str:
    if size_bytes < 1024:
        return f"{size_bytes} B"
    if size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} KB"
    return f"{size_bytes / (1024 * 1024):.1f} MB"


def group_files_by_type(
    files: list[FileSummary],
) -> tuple[list[FileSummary], list[str]]:
    """Separate files into detailed entries and grouped summary lines.

    Returns:
        - Files that should be listed individually
        - Group summary lines (e.g., "8 PNG files (total 1.2 MB)")
    """
    ext_buckets: dict[str, list[FileSummary]] = {}
    detailed: list[FileSummary] = []

    for f in files:
        # Group binary/image files that have no useful summary
        if f.file_type in BINARY_EXTS and not f.summary_lines:
            ext_buckets.setdefault(f.file_type, []).append(f)
        else:
            detailed.append(f)

    group_lines: list[str] = []
    for ext, bucket in sorted(ext_buckets.items()):
        if len(bucket) >= 2:
            total_size = sum(f.size_bytes for f in bucket)
            label = ext.lstrip(".").upper() if ext else "other"
            names = [f.path for f in bucket]
            if len(names) <= 8:
                name_list = ", ".join(names)
            else:
                name_list = ", ".join(names[:6]) + f" ... (+{len(names) - 6} more)"
            group_lines.append(f"_{len(bucket)} {label}: {name_list} ({_format_size(total_size)})_")
        else:
            detailed.extend(bucket)

    return detailed, group_lines


def compress_to_budget(
    files: list[FileSummary],
    max_lines: int,
    collapsed_prefixes: set[str],
) -> list[FileSummary]:
    """Progressively compress file summaries to fit within line budget.

    Compression tiers:
    1. Truncate P5 summary lines
    2. Truncate P4 summary lines to 1
    3. Truncate P3 summary lines to 2
    4. Drop P5 files entirely (they'll be in type groups)
    5. Truncate P2 summary lines to 3
    """
    # Filter out files in collapsed vendor dirs
    active = [f for f in files
              if not any(f.rel_path.startswith(p + os.sep) for p in collapsed_prefixes)]

    estimated = sum(_estimate_file_lines(f) for f in active) + 80  # overhead

    if estimated <= max_lines:
        return active

    # Tier 1: Drop all summary lines from P5 files
    for f in active:
        if f.priority >= 5:
            f.summary_lines = []
    estimated = sum(_estimate_file_lines(f) for f in active) + 80
    if estimated <= max_lines:
        return active

    # Tier 2: Truncate P4 to 1 summary line
    for f in active:
        if f.priority >= 4 and len(f.summary_lines) > 1:
            f.summary_lines = f.summary_lines[:1]
    estimated = sum(_estimate_file_lines(f) for f in active) + 80
    if estimated <= max_lines:
        return active

    # Tier 3: Truncate P3 to 2 summary lines
    for f in active:
        if f.priority >= 3 and len(f.summary_lines) > 2:
            f.summary_lines = f.summary_lines[:2]
    estimated = sum(_estimate_file_lines(f) for f in active) + 80
    if estimated <= max_lines:
        return active

    # Tier 4: Remove P5 files entirely (they appear in grouped summaries)
    active = [f for f in active if f.priority < 5]
    estimated = sum(_estimate_file_lines(f) for f in active) + 80
    if estimated <= max_lines:
        return active

    # Tier 5: Truncate P2 to 3 summary lines
    for f in active:
        if f.priority >= 2 and len(f.summary_lines) > 3:
            f.summary_lines = f.summary_lines[:3]

    return active
