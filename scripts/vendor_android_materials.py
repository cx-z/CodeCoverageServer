"""Pin a provider release of the standalone source package. Never import the SDK."""

import argparse
import hashlib
import json
from pathlib import Path
import shutil

TARGET = Path(__file__).resolve().parents[1] / "ioscoverage/android_materials"
LOCK = TARGET / "distribution.json"


def hashes(root):
    if not root.is_dir() or root.resolve() != root or any(
            p.is_symlink() or not p.is_file() or p.suffix != ".py"
            for p in root.iterdir() if p.name not in ("__pycache__", "distribution.json")):
        raise SystemExit("Unexpected Android material source entry")
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(root.glob("*.py"))}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install", type=Path, help="absolute provider android_materials directory")
    parser.add_argument("--source", type=Path, help="compare with a trusted SDK release without writing")
    args = parser.parse_args()
    if args.install:
        if not args.install.is_absolute() or not (args.install / "android_bundle.py").is_file():
            parser.error("expected an absolute material release directory")
        files = hashes(args.install)
        if hashes(TARGET).keys() - files.keys():
            parser.error("review obsolete modules before updating the release")
        TARGET.mkdir(exist_ok=True)
        for name in files:
            shutil.copyfile(args.install / name, TARGET / name)
        LOCK.write_text(json.dumps(files, indent=2) + "\n")
    if args.source and hashes(args.source) != hashes(TARGET):
        raise SystemExit("Android materials differ from provider source")
    if hashes(TARGET) != json.loads(LOCK.read_bytes()):
        raise SystemExit("Android material source differs from pinned release")


if __name__ == "__main__":
    main()
