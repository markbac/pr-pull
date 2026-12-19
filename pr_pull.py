#!/usr/bin/env python3
"""Launcher: python pr_pull.py <PR URL or number> [options]. See pr_pull/cli.py."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from pr_pull.cli import main  # noqa: E402

main()
