#!/usr/bin/env python3
"""Deterministic log pre-check: mechanical step, no model call."""
from __future__ import annotations

import re
import sys
from pathlib import Path

log = Path(sys.argv[1]).read_text(encoding="utf-8")
root = re.search(r"E-\d+ config key .* missing", log)
if root:
    print(root.group(0).split()[0])
else:
    print("not-found")
    raise SystemExit(1)
