"""Chapter 6. Price distributions, episodes and the quarter-hour transition.

Run from the repository root after ``dk1 transform``. The script reads the local
warehouse and does not call the Energinet API.
"""

from __future__ import annotations

from dk1_power.research.chapters import run_chapter


def main() -> int:
    return run_chapter(6)


if __name__ == "__main__":
    raise SystemExit(main())
