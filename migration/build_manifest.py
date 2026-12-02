"""Complete inventory + checksums of every LexCrew asset, tiered by how irreplaceable it is. Read-only.

  python migration/build_manifest.py [--no-hash] [--out migration/manifest.json]

Tiers
  A  irreplaceable or expensive to recreate by hand: source (tracked AND untracked), staged judgments and approval records, agent
     state/runs/reviews, mappings, raw legal PDFs, benchmark datasets and results, docs, diagnostics, configs.
  B  large derived assets that took hours to build: the production Chroma index, chunk files, processed documents, local models.
  C  re-installable: .venv, Ollama models (re-pullable), caches.
  S  secrets: listed by path and KEY NAMES only. Never hashed, never archived in plaintext. See migration/SECRETS.md.
  X  not migrated: __pycache__, .git (carried as a bundle), temp files.
"""
import argparse
import hashlib
import json
import os
import re
import socket
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

RULES = [  # first match wins; patterns are on the posix path relative to ROOT
    (r"(^|/)__pycache__(/|$)|\.pyc$", "X"),
    (r"^\.git(/|$)", "X"),
    (r"^\.venv(/|$)", "C"),
    (r"^backend/\.env\.example$", "A"),
    (r"^backend/\.env(\..*)?$", "S"),
    (r"^data/cache(/|$)", "C"),
    (r"^data/models(/|$)", "B"),
    (r"^data/(build_full|indexes|chunks)(/|$)", "B"),
    (r"^data/documents(/|$)|^data/provisions(/|$)|^data/sample_build(/|$)", "B"),
    (r"^data\.7z$", "B"),
    (r"^data/(staging|agents|mappings|raw|downloads|reports)(/|$)", "A"),
    (r"^(backend|static|scripts|benchmark|migration|_bmad|_bmad-output|\.claude|\.vscode|tmp_diag|finetune)(/|$)", "A"),
    (r"^data/", "A"),
]


def tier_of(rel: str) -> str:
    for pat, t in RULES:
        if re.search(pat, rel):
            return t
    return "A"                                    # top-level files (CLAUDE.md, main.py, AGENTS.md, ...)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while chunk := fh.read(8 << 20):
            h.update(chunk)
    return h.hexdigest()


def env_keys(path: Path):
    return sorted({ln.split("=", 1)[0].strip() for ln in path.read_text(encoding="utf-8", errors="ignore").splitlines()
                   if "=" in ln and not ln.lstrip().startswith("#")})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-hash", action="store_true")
    ap.add_argument("--out", default=str(ROOT / "migration" / "manifest.json"))
    ap.add_argument("--workers", type=int, default=4)
    a = ap.parse_args()
    files, secrets = [], []
    for dp, dn, fn in os.walk(ROOT):
        rel_dir = Path(dp).relative_to(ROOT).as_posix()
        dn[:] = [d for d in dn if tier_of(d if rel_dir == "." else f"{rel_dir}/{d}") != "X"]      # prune __pycache__ and .git
        for f in fn:
            p = Path(dp) / f
            rel = p.relative_to(ROOT).as_posix()
            t = tier_of(rel)
            if t == "X":
                continue
            try:
                st = p.stat()
            except OSError:
                continue
            if t == "S":
                secrets.append({"path": rel, "size": st.st_size, "keys": env_keys(p)})
                continue
            files.append({"path": rel, "size": st.st_size, "mtime": int(st.st_mtime), "tier": t, "sha256": None})
    if not a.no_hash:
        t0 = time.time()
        todo = [f for f in files if f["tier"] in ("A", "B")]          # tier C is re-installable: size only
        with ThreadPoolExecutor(a.workers) as ex:
            for f, h in zip(todo, ex.map(lambda f: sha256(ROOT / f["path"]), todo)):
                f["sha256"] = h
        print(f"hashed {len(todo)} files in {time.time() - t0:.0f}s", file=sys.stderr)
    totals = {}
    for f in files:
        d = totals.setdefault(f["tier"], {"files": 0, "bytes": 0})
        d["files"] += 1
        d["bytes"] += f["size"]
    out = {"generated": time.strftime("%Y-%m-%d %H:%M:%S"), "host": socket.gethostname(), "root": str(ROOT),
           "totals": {k: {**v, "gb": round(v["bytes"] / 2**30, 2)} for k, v in sorted(totals.items())},
           "secrets": secrets, "files": files}
    Path(a.out).write_text(json.dumps(out, indent=1), encoding="utf-8")
    print(json.dumps(out["totals"], indent=1))
    print("secret files (names only):", [s["path"] for s in secrets])


if __name__ == "__main__":
    main()
