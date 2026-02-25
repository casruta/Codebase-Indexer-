"""Filesystem scanning with .gitignore support."""

from __future__ import annotations

import fnmatch
import hashlib
import os
import subprocess

from codebase_indexer.config import BINARY_EXTS, SKIP_DIRS, IndexConfig
from codebase_indexer.extractors import extract_file
from codebase_indexer.models import FileSummary


def compute_file_hash(filepath: str) -> str:
    """Return a SHA-256 hex digest (first 32 chars) for a file's contents."""
    h = hashlib.sha256()
    try:
        with open(filepath, "rb") as f:
            for chunk in iter(lambda: f.read(8192), b""):
                h.update(chunk)
    except OSError:
        return ""
    return h.hexdigest()[:32]


def get_git_tracked_files(root: str) -> tuple[set[str], set[str]] | None:
    """Use git ls-files to get tracked + untracked-but-not-ignored files.

    Returns (file_paths, untracked_dir_prefixes) or None if git unavailable.
    Git returns bare directory names for fully-untracked directories,
    so we track those as allowed prefixes.
    """
    try:
        tracked = subprocess.run(
            ["git", "-C", root, "ls-files"],
            capture_output=True, text=True, check=True,
        )
        untracked = subprocess.run(
            ["git", "-C", root, "ls-files", "--others", "--exclude-standard"],
            capture_output=True, text=True, check=True,
        )
        files = set()
        dir_prefixes = set()
        for line in tracked.stdout.strip().split("\n"):
            if line:
                files.add(line.replace("/", os.sep))
        for line in untracked.stdout.strip().split("\n"):
            if not line:
                continue
            normalized = line.replace("/", os.sep)
            if line.endswith("/"):
                dir_prefixes.add(normalized.rstrip(os.sep))
            else:
                files.add(normalized)
        return files, dir_prefixes
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None


def parse_gitignore(root: str) -> list[str]:
    """Parse .gitignore files into a list of patterns."""
    patterns: list[str] = []
    gitignore_path = os.path.join(root, ".gitignore")
    if os.path.isfile(gitignore_path):
        with open(gitignore_path, encoding="utf-8", errors="replace") as f:
            for line in f:
                stripped = line.strip()
                if stripped and not stripped.startswith("#"):
                    patterns.append(stripped)
    return patterns


def matches_gitignore(rel_path: str, patterns: list[str]) -> bool:
    """Check if a relative path matches any gitignore pattern."""
    parts = rel_path.replace(os.sep, "/")
    basename = os.path.basename(rel_path)
    for pattern in patterns:
        pat = pattern.rstrip("/")
        if fnmatch.fnmatch(parts, pat) or fnmatch.fnmatch(basename, pat):
            return True
        if fnmatch.fnmatch(parts, f"**/{pat}") or fnmatch.fnmatch(parts, f"{pat}/**"):
            return True
    return False


def scan_repo(config: IndexConfig) -> list[FileSummary]:
    """Walk the repo and return FileSummary for every relevant file."""
    root = config.root_path
    git_files: set[str] | None = None
    git_dir_prefixes: set[str] = set()

    if config.respect_gitignore:
        result = get_git_tracked_files(root)
        if result is not None:
            git_files, git_dir_prefixes = result

    gitignore_patterns = parse_gitignore(root) if git_files is None else []

    # Always exclude the output file itself
    output_rel = os.path.relpath(config.output_path, root)

    files: list[FileSummary] = []

    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)

        rel_dir = os.path.relpath(dirpath, root)
        if rel_dir == ".":
            rel_dir = ""

        # Skip focused dirs if specified
        if config.focus_dirs:
            if rel_dir and not any(
                rel_dir == fd or rel_dir.startswith(fd + os.sep)
                for fd in config.focus_dirs
            ):
                dirnames.clear()
                continue

        for fname in sorted(filenames):
            fpath = os.path.join(dirpath, fname)
            rel_path = os.path.join(rel_dir, fname) if rel_dir else fname

            # Skip the output file itself
            if rel_path == output_rel:
                continue

            # .gitignore filtering
            if git_files is not None:
                in_tracked = rel_path in git_files
                in_untracked_dir = any(
                    rel_path.startswith(prefix + os.sep)
                    for prefix in git_dir_prefixes
                )
                if not in_tracked and not in_untracked_dir:
                    continue
            elif gitignore_patterns and matches_gitignore(rel_path, gitignore_patterns):
                continue

            # User exclude patterns
            if any(fnmatch.fnmatch(rel_path, p) for p in config.exclude_patterns):
                continue

            ext = os.path.splitext(fname)[1].lower()
            try:
                size = os.path.getsize(fpath)
            except OSError:
                size = 0

            summary_lines: list[str] = []
            if ext not in BINARY_EXTS:
                summary_lines = extract_file(fpath, fname, ext, size)

            if config.verbose:
                print(f"    {rel_path}")

            files.append(FileSummary(
                path=fname,
                rel_path=rel_path,
                file_type=ext,
                size_bytes=size,
                summary_lines=summary_lines,
            ))

    return files
