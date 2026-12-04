#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build a portable source zip from tracked files and a source commit marker."""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSION_FILE = ROOT / "VERSION"


def source_commit() -> str:
    try:
        return subprocess.run(
            ["git", "-C", str(ROOT), "rev-parse", "HEAD"],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
    except Exception:  # noqa: BLE001
        return "unknown"


def tracked_files() -> list[Path]:
    try:
        out = subprocess.run(
            ["git", "-C", str(ROOT), "ls-files"],
            capture_output=True, text=True, check=True,
        ).stdout.splitlines()
        return [ROOT / line for line in out if line.strip()]
    except Exception:  # noqa: BLE001
        return [
            p for p in ROOT.rglob("*")
            if p.is_file() and not any(part in {".git", "runs", "state", "reports", "__pycache__"} for part in p.parts)
        ]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(ROOT / "dist"))
    args = parser.parse_args()
    version = VERSION_FILE.read_text(encoding="utf-8").strip() if VERSION_FILE.exists() else "unknown"
    commit = source_commit()
    outdir = Path(args.out)
    outdir.mkdir(parents=True, exist_ok=True)
    archive = outdir / f"local-cloud-runner-{version}-{commit[:12]}.zip"
    files = tracked_files()
    metadata = {
        "version": version,
        "source_commit": commit,
        "file_count": len(files),
        "note": "Build with no runs/, state/, reports/ or credentials.",
    }
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as z:
        tracked = {path.relative_to(ROOT).as_posix() for path in files if path.exists()}
        for path in files:
            if not path.exists():
                continue
            z.write(path, path.relative_to(ROOT).as_posix())
        if "VERSION" not in tracked:
            z.writestr("VERSION", version + "\n")
        if "SOURCE_COMMIT" not in tracked:
            z.writestr("SOURCE_COMMIT", commit + "\n")
        if "RELEASE_MANIFEST.json" not in tracked:
            z.writestr("RELEASE_MANIFEST.json", json.dumps(metadata, ensure_ascii=False, indent=2) + "\n")
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    print(f"Built {archive}")
    print(f"SHA256 {digest}")
    print(f"SOURCE_COMMIT {commit}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
