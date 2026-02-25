"""Constants and configuration for the codebase indexer."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field

SKIP_DIRS = {
    ".git", "__pycache__", "node_modules", ".venv", "venv", ".env", ".tox",
    ".mypy_cache", ".pytest_cache", ".claude", ".obsidian", ".idea", ".vscode",
    "dist", "build",
}

VENDOR_DIR_NAMES = {
    "node_modules", "venv", ".venv", "env", "virtualenv",
    "poppler", "dist", "build", "_site", ".next",
    ".cache", ".pytest_cache", "__pycache__", ".mypy_cache",
    "vendor", "third_party", "3rdparty", "lib", "libs",
}

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".svg", ".bmp", ".ico", ".webp"}

BINARY_EXTS = (
    {".pdf", ".xlsx", ".xls", ".docx", ".zip", ".tar", ".gz", ".parquet",
     ".dll", ".exe", ".so", ".dylib", ".lib", ".a", ".o", ".obj",
     ".woff", ".woff2", ".ttf", ".otf", ".eot",
     ".db", ".sqlite", ".pyc", ".pyd", ".wasm", ".bin"}
    | IMAGE_EXTS
)


@dataclass
class IndexConfig:
    root_path: str = "."
    output_path: str = ""
    max_output_lines: int = 4000
    max_tree_depth: int = 4
    respect_gitignore: bool = True
    exclude_patterns: list[str] = field(default_factory=list)
    focus_dirs: list[str] = field(default_factory=list)
    vendor_collapse_threshold: int = 20
    compression_mode: str = "auto"  # "none", "auto", "aggressive"
    verbose: bool = False

    def __post_init__(self):
        self.root_path = os.path.abspath(self.root_path)
        if not self.output_path:
            self.output_path = os.path.join(self.root_path, "CODEBASE_INDEX.md")

    @classmethod
    def from_file(cls, path: str) -> IndexConfig:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})
