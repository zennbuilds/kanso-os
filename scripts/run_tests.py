#!/usr/bin/env python3
"""Run selected regression tests; missing dependencies and skipped tests fail."""
from __future__ import annotations

import argparse
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]


def run(pattern: str = "test_*.py") -> int:
    suite = unittest.defaultTestLoader.discover(str(ROOT / "tests"), pattern=pattern)
    if not suite.countTestCases():
        print(f"No tests matched {pattern!r}.", file=sys.stderr)
        return 1
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if result.skipped:
        print("Required tests were skipped; install packages/dev-arch.txt or use make check.", file=sys.stderr)
    return int(not result.wasSuccessful() or bool(result.skipped))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pattern", default="test_*.py")
    raise SystemExit(run(parser.parse_args().pattern))
