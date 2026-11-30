"""One-off converter: rewrite data/raw/*.json as UTF-8.

The original fetch script wrote these files with the platform default encoding (cp1252).
Each file is decoded with UTF-8 first, then cp1252, checked to be valid JSON, and written
back as UTF-8. Files that are already UTF-8 are left untouched.

Usage: python scripts/reencode_raw.py [--dry-run]
"""
import argparse
import json
from pathlib import Path

RAW = Path(__file__).resolve().parent.parent / "data" / "raw"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    for path in sorted(RAW.glob("*.json")):
        raw = path.read_bytes()
        try:
            raw.decode("utf-8")
            print(f"{path.name}: already UTF-8")
            continue
        except UnicodeDecodeError:
            text = raw.decode("cp1252")
        json.loads(text)  # fail loudly before rewriting anything
        if args.dry_run:
            print(f"{path.name}: would convert cp1252 -> UTF-8")
        else:
            path.write_text(text, encoding="utf-8")
            print(f"{path.name}: converted cp1252 -> UTF-8")


if __name__ == "__main__":
    main()
