"""Data models for the codebase indexer."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class FileSummary:
    path: str
    rel_path: str
    file_type: str
    size_bytes: int
    summary_lines: list[str] = field(default_factory=list)
    priority: int = 5  # 1=critical … 5=skippable

    @property
    def is_binary(self) -> bool:
        from codebase_indexer.config import BINARY_EXTS
        return self.file_type in BINARY_EXTS


@dataclass
class DirectorySummary:
    path: str
    description: str
    file_count: int
    total_size: int
    type_breakdown: dict[str, int] = field(default_factory=dict)


@dataclass
class ProjectInfo:
    name: str
    path: str
    readme_excerpt: str = ""
    total_files: int = 0
    file_type_counts: dict[str, int] = field(default_factory=dict)
    dependencies: list[str] = field(default_factory=list)
