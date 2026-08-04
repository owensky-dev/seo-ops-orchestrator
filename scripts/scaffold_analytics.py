#!/usr/bin/env python3
"""Create a local GSC/GA4 workspace from the analytics module embedded in this skill."""

from __future__ import annotations

import argparse
import shutil
from pathlib import Path


TEMPLATE_DIR = Path(__file__).resolve().parents[1] / "modules" / "analytics" / "project-template"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", required=True, help="Workspace directory to create or update.")
    parser.add_argument("--force", action="store_true", help="Overwrite existing template files.")
    args = parser.parse_args()

    target = Path(args.target).expanduser().resolve()
    target.mkdir(parents=True, exist_ok=True)
    for source in TEMPLATE_DIR.rglob("*"):
        if source.is_dir() or "__pycache__" in source.parts or source.suffix == ".pyc":
            continue
        relative = source.relative_to(TEMPLATE_DIR)
        if relative.name == "env-example.txt":
            relative = relative.with_name(".env.example")
        destination = target / relative
        if destination.exists() and not args.force:
            print(f"skip existing: {destination}")
            continue
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
        print(f"wrote: {destination}")

    for relative in ("data/raw", "data/processed", "reports", "outputs"):
        (target / relative).mkdir(parents=True, exist_ok=True)
    print(f"SEO analytics workspace ready: {target}")
    print("Next: copy .env.example to .env and fill local credentials; never paste secrets into chat.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
