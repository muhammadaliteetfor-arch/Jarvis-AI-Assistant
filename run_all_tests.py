"""Run all offline JARVIS unit tests.

Run:  python run_all_tests.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SRC_DIR = os.path.join(HERE, "src")
TESTS_DIR = os.path.join(HERE, "tests")

if os.path.isdir(SRC_DIR) and SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

if __name__ == "__main__":
    from core.venv_bootstrap import ensure_project_venv

    ensure_project_venv(__file__)

import unittest


def main() -> int:
    start_dir = TESTS_DIR if os.path.isdir(TESTS_DIR) else HERE
    suite = unittest.defaultTestLoader.discover(start_dir, pattern="test_*.py", top_level_dir=start_dir)
    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
