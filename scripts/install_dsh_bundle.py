#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Generate a local DSH MCP bundle for this checkout.

The public repository cannot contain a developer machine's absolute path.
This script writes a bundle with the current checkout path and prints the
directory to install through DSH's Plugin Manager.
"""
from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "packaging" / "dsh-mcp-bundle"
DEFAULT_TARGET = ROOT / "state" / "dsh-mcp-bundle"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", default=str(DEFAULT_TARGET))
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--repo", default=str(ROOT))
    args = parser.parse_args()
    target = Path(args.target).resolve()
    repo = Path(args.repo).resolve()
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True)
    for name in ("package.json", "icon.svg", "locale", "docs"):
        src = TEMPLATE / name
        dst = target / name
        if src.is_dir():
            shutil.copytree(src, dst)
        else:
            shutil.copy2(src, dst)
    patch = (TEMPLATE / "cordis.patch.yml.template").read_text(encoding="utf-8")
    patch = patch.replace("__LCR_PYTHON__", str(Path(args.python).resolve()))
    patch = patch.replace("__LCR_HOME__", str(repo))
    (target / "cordis.patch.yml").write_text(patch, encoding="utf-8", newline="\n")
    print(f"Generated DSH MCP bundle: {target}")
    print("Install it through DSH Plugins > Add plugin, or plugin_manager install_bundle.")
    print("Then start a new DSH session and use tools mcp__lcr__capabilities / plan / run.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
