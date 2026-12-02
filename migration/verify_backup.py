"""Checks a backup (or a restored tree) against migration/manifest.json by size and SHA-256.

  python migration/verify_backup.py E:\\lexcrew_backup                 # a backup made by backup.ps1
  python migration/verify_backup.py --restored D:\\Projects\\Legal-Rag-ver_4 --manifest E:\\lexcrew_backup\\manifest.json
Exit code 0 only if every Tier A and Tier B file is present with the recorded size and checksum.
"""
import argparse
import hashlib
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


def sha(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        while c := fh.read(8 << 20):
            h.update(c)
    return h.hexdigest()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("backup", nargs="?")
    ap.add_argument("--restored")
    ap.add_argument("--manifest")
    ap.add_argument("--workers", type=int, default=4)
    a = ap.parse_args()
    if not a.backup and not a.restored:
        sys.exit("give a backup folder or --restored <project root>")
    base = Path(a.backup or a.restored)
    man = json.loads(Path(a.manifest or base / "manifest.json").read_text(encoding="utf-8"))

    def locate(rel: str) -> Path:
        if a.restored:
            return base / rel
        return base / rel if rel.startswith("data/") else base / "repo" / rel

    todo = [f for f in man["files"] if f["tier"] in ("A", "B")]
    bad, missing = [], []

    def check(f):
        p = locate(f["path"])
        if not p.exists():
            return ("missing", f["path"])
        if p.stat().st_size != f["size"]:
            return ("size", f["path"])
        if f.get("sha256") and sha(p) != f["sha256"]:
            return ("sha256", f["path"])
        return None

    with ThreadPoolExecutor(a.workers) as ex:
        for r in ex.map(check, todo):
            if r:
                (missing if r[0] == "missing" else bad).append(r)
    # files rewritten on purpose by restore (the env file is a secret and is not in the manifest)
    print(f"checked {len(todo)} files: {len(missing)} missing, {len(bad)} differing")
    for r in (missing + bad)[:25]:
        print("  ", r)
    sys.exit(1 if missing or bad else 0)


if __name__ == "__main__":
    main()
