#!/usr/bin/env python3
"""Installed symlinks and other working directories use the same bridge engine."""
from pathlib import Path
import sys

ENGINE = Path(__file__).resolve().parents[3] / 'tools' / 'notion-apple-bridge'
if not (ENGINE / 'workflow.py').is_file():
    raise SystemExit('Bridge engine missing: install this skill with its personal-task-steward repository, not a copied SKILL.md')
sys.path.insert(0, str(ENGINE))

from workflow import main

if __name__ == '__main__':
    raise SystemExit(main())
