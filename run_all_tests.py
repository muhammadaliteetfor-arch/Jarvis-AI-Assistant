"""Run all offline JARVIS unit tests.

Run:  python run_all_tests.py
"""
import os
import sys

if __name__ == "__main__":
    from core.venv_bootstrap import ensure_project_venv

    ensure_project_venv(__file__)

import unittest


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    suite = unittest.defaultTestLoader.discover(here, pattern="test_*.py")
    tests_dir = os.path.join(here, "tests")
    if os.path.isdir(tests_dir):
        suite.addTests(unittest.defaultTestLoader.discover(tests_dir, pattern="test_*.py"))
    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
