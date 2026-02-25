"""Anti-pattern detection from session history.

Detects:
  - File thrashing: same file modified 4+ times within a 5-minute window
  - Dead-end exploration: symbol added then removed in the same session
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class AntiPattern:
    """A detected anti-pattern during a session."""

    pattern_type: str  # 'file_thrashing', 'dead_end_exploration'
    description: str
    file_paths: list[str] = field(default_factory=list)
    symbols: list[str] = field(default_factory=list)


class AntiPatternDetector:
    """Analyze session observations to detect development anti-patterns."""

    def __init__(self, observations: list[dict]) -> None:
        self._observations = observations

    def detect_all(self) -> list[AntiPattern]:
        """Run all detectors and return any found anti-patterns."""
        patterns: list[AntiPattern] = []
        patterns.extend(self.detect_file_thrashing())
        patterns.extend(self.detect_dead_ends())
        return patterns

    def detect_file_thrashing(
        self,
        threshold: int = 4,
        window_seconds: int = 300,
    ) -> list[AntiPattern]:
        """Detect files modified too many times within a time window.

        Looks at 'change' observations and groups by file path.
        """
        from datetime import datetime

        # Group change observations by file
        file_changes: dict[str, list[str]] = {}  # file_path → [timestamps]
        for obs in self._observations:
            if obs["observation_type"] != "change":
                continue
            fpath = obs.get("file_path")
            ts = obs.get("created_at")
            if fpath and ts:
                file_changes.setdefault(fpath, []).append(ts)

        patterns: list[AntiPattern] = []
        for fpath, timestamps in file_changes.items():
            if len(timestamps) < threshold:
                continue

            # Parse timestamps and check for clusters
            try:
                parsed = sorted(
                    datetime.fromisoformat(t.replace("Z", "+00:00"))
                    if isinstance(t, str) else t
                    for t in timestamps
                )
            except (ValueError, TypeError):
                continue

            # Sliding window: count changes within window_seconds
            for i in range(len(parsed) - threshold + 1):
                window_end = parsed[i + threshold - 1]
                window_start = parsed[i]
                delta = (window_end - window_start).total_seconds()
                if delta <= window_seconds:
                    patterns.append(AntiPattern(
                        pattern_type="file_thrashing",
                        description=(
                            f"`{fpath}` modified {threshold}+ times within "
                            f"{int(delta)}s (threshold: {window_seconds}s). "
                            f"Consider a different approach."
                        ),
                        file_paths=[fpath],
                    ))
                    break  # One pattern per file

        return patterns

    def detect_dead_ends(self) -> list[AntiPattern]:
        """Detect symbols that were added then removed in the same session.

        This suggests exploratory code that was abandoned.
        """
        added: set[str] = set()
        removed: set[str] = set()

        for obs in self._observations:
            if obs["observation_type"] != "change":
                continue
            content = obs.get("content", "")
            symbol = obs.get("symbol_name", "")

            if content.startswith("Added:") and symbol:
                added.add(symbol)
            elif content.startswith("Removed:") and symbol:
                removed.add(symbol)

        dead_ends = added & removed
        if not dead_ends:
            return []

        return [AntiPattern(
            pattern_type="dead_end_exploration",
            description=(
                f"{len(dead_ends)} symbol(s) were added then removed in the same session: "
                f"{', '.join(f'`{s}`' for s in sorted(dead_ends)[:5])}"
                + (f" (+{len(dead_ends) - 5} more)" if len(dead_ends) > 5 else "")
            ),
            symbols=sorted(dead_ends),
        )]
