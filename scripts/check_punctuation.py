"""Fail when tracked text files contain em dashes or en dashes.

House style is plain ASCII punctuation in prose, comments, and UI strings.
Run from the repo root:  python scripts/check_punctuation.py
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

BANNED = {chr(0x2014): "em dash", chr(0x2013): "en dash"}
SKIP_SUFFIXES = {".png", ".jpg", ".jpeg", ".ico", ".woff2", ".wav", ".lock"}
SKIP_NAMES = {"package-lock.json"}


def tracked_files() -> list[Path]:
    out = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [Path(line) for line in out.splitlines() if line.strip()]


def main() -> int:
    problems: list[str] = []
    for path in tracked_files():
        if path.suffix in SKIP_SUFFIXES or path.name in SKIP_NAMES or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for number, line in enumerate(text.splitlines(), start=1):
            for char, name in BANNED.items():
                if char in line:
                    problems.append(f"{path}:{number}: {name}")
    for problem in problems:
        print(problem)
    if problems:
        print(f"{len(problems)} banned punctuation character(s) found")
        return 1
    print("punctuation check passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
