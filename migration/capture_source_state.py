"""Records the SOURCE machine's verifiable state so the new PC can be compared against it. Run with the app and benchmarks stopped.

  .venv\\Scripts\\python.exe migration/capture_source_state.py [--skip-probes]

Writes migration/source_state.json containing:
  python/package versions (pip freeze), Ollama model names + digests, Chroma collection names and document counts,
  corpus chunk-file line count and checksum, MySQL table row counts (credentials are read from backend/.env, never printed or stored),
  .env KEY NAMES (no values), staged-judgment approval states, and a retrieval PROBE: for a fixed set of generic queries, the
  ordered chunk ids the production retriever returns, so retrieval parity can be checked after the move.
"""
import argparse
import hashlib
import json
import platform
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
OUT = ROOT / "migration" / "source_state.json"

# generic probes across the corpus (statute, procedure, lay, judgment-style); the point is parity between machines, not accuracy
PROBES = ["punishment for theft", "what is criminal breach of trust", "bail in non-bailable offence", "anticipatory bail",
          "limitation period for filing a civil suit", "section 138 Negotiable Instruments Act dishonour of cheque",
          "right to privacy fundamental right", "maternity leave entitlement", "registration of a private limited company",
          "arrest without warrant procedure", "dowry harassment cruelty by husband", "consumer complaint defective product refund",
          "information technology act cyber offences", "evidence electronic record admissibility", "contract breach damages",
          "transfer of property sale deed registration"]


def sh(cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=120).stdout.strip()
    except Exception as e:
        return f"error: {e}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-probes", action="store_true")
    a = ap.parse_args()
    from app.core.config import settings
    st = {"captured": time.strftime("%Y-%m-%d %H:%M:%S"), "host": platform.node(), "os": platform.platform(),
          "python": sys.version.split()[0], "pip_freeze": sh([sys.executable, "-m", "pip", "freeze"]).splitlines()
          if "error" not in sh([sys.executable, "-m", "pip", "--version"]) else sh(["uv", "pip", "freeze"]).splitlines()}
    st["gpu"] = sh(["nvidia-smi", "--query-gpu=name,memory.total,driver_version", "--format=csv,noheader"])
    try:
        import httpx
        tags = httpx.get(settings.OLLAMA_BASE_URL.rstrip("/") + "/api/tags", timeout=10).json()["models"]
        st["ollama"] = [{"name": m["name"], "digest": m["digest"], "bytes": m["size"], "params": m["details"].get("parameter_size"),
                         "quant": m["details"].get("quantization_level")} for m in tags]
    except Exception as e:
        st["ollama"] = f"unavailable: {e}"
    st["env_keys"] = sorted({ln.split("=", 1)[0] for ln in (ROOT / "backend/.env").read_text(encoding="utf-8").splitlines()
                             if "=" in ln and not ln.startswith("#")})
    st["paths"] = {"chroma": str(settings.chroma_persist_path), "corpus": str(settings.corpus_path), "models": settings.LOCAL_MODELS_DIRECTORY,
                   "embedding_model": settings.EMBEDDING_MODEL_NAME, "ollama_model": settings.OLLAMA_MODEL}

    import chromadb
    client = chromadb.PersistentClient(path=str(settings.chroma_persist_path))
    st["chroma"] = {c.name: c.count() for c in client.list_collections()}

    man = json.loads((settings.corpus_path / "manifest.json").read_text(encoding="utf-8")) if (settings.corpus_path / "manifest.json").exists() else {}
    h = man.get("chunker_hash")
    chunk_file = next(iter((settings.corpus_path / "chunks").glob("*/chunks.jsonl")), None) if (settings.corpus_path / "chunks").exists() else None
    if chunk_file:
        sha, n = hashlib.sha256(), 0
        with open(chunk_file, "rb") as fh:
            for line in fh:
                sha.update(line)
                n += 1
        st["corpus"] = {"file": str(chunk_file.relative_to(ROOT)), "lines": n, "sha256": sha.hexdigest(), "chunker_hash": h}

    try:                                                      # row counts only; credentials come from the environment file
        import pymysql
        c = pymysql.connect(host=settings.MYSQL_HOST, port=int(settings.MYSQL_PORT), user=settings.MYSQL_USER,
                            password=settings.MYSQL_PASSWORD, database=settings.MYSQL_DATABASE)
        with c.cursor() as cur:
            cur.execute("SHOW TABLES")
            tables = [r[0] for r in cur.fetchall()]
            st["mysql"] = {}
            for t in tables:
                cur.execute(f"SELECT COUNT(*) FROM `{t}`")
                st["mysql"][t] = cur.fetchone()[0]
        c.close()
    except Exception as e:
        st["mysql"] = f"unavailable: {type(e).__name__}"

    st["staged_judgments"] = {}
    for rec in (ROOT / "data/staging/judgments").glob("*/record.json"):
        r = json.loads(rec.read_text(encoding="utf-8"))
        st["staged_judgments"][r["key"]] = {"status": r["status"], "approval": r.get("approval"),
                                            "original_sha256": (r.get("original") or {}).get("sha256")}

    if not a.skip_probes:
        from app.api.routes import get_active_retriever
        r = get_active_retriever()
        r.retrieve("What is section 103 BNS?", top_k=2)
        st["retrieval_probe"] = {q: [(d.metadata.get("chunk_id") or d.metadata.get("doc_id") or "", d.metadata.get("act_name", "")[:60],
                                      str(d.metadata.get("section_no") or d.metadata.get("hierarchy_path") or ""))
                                     for d in r.retrieve(q, top_k=5)] for q in PROBES}
    OUT.write_text(json.dumps(st, indent=1, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({k: (v if k in ("chroma", "mysql", "corpus") else "ok") for k, v in st.items()
                      if k in ("chroma", "mysql", "corpus", "retrieval_probe", "ollama")}, indent=1, default=str)[:1500])
    print("->", OUT)


if __name__ == "__main__":
    main()
