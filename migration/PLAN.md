# LexCrew: reliability evaluation, model choice and migration. Evidence, plan and status

Written 2026-12-02 on the source PC (i9-13900H, 31.7 GB RAM, RTX 2000 Ada 8 GB, C: 441 GB free). No code behaviour was changed for this plan.

## 1. Evidence gathered (read-only)
| Finding | Evidence | Consequence |
|---|---|---|
| Git does not hold the project | `git status`: agent code (`backend/app/agents/`), 7 test files, the 3D room (`static/lexcrew*`), `scripts/`, `migration/`, benchmark scripts are UNTRACKED; many tracked files modified; `data/`, `data.7z`, `.env` are ignored | `git clone` on a new PC would lose most recent work. Backup copies the working tree and a bundle |
| Production index is not where CLAUDE.md says | `backend/.env`: Chroma at `data/build_full/indexes/full/chroma` (22.7 GB, sqlite 8.7 GB, split collections included); corpus `data/build_full/chunks/215006d42b58/chunks.jsonl` (2.45 GB, 1,203,724 chunks). `data/indexes/full` (875 MB) and `data/chunks` (107 MB, 89,499 chunks) are the OLDER build | Both generations are backed up; restore must rewrite two absolute paths |
| Absolute paths | `.env`: `C:/Projects/Legal-Rag-ver_4/...` | `restore.ps1` rewrites them |
| MySQL is portable, not a service | `mysqld` from `%LOCALAPPDATA%\Programs\mysql-8.4.9-winx64`, db `legal_rag_db_v4` | needs `mysqldump`, not a file copy |
| Sizes | Tier A (irreplaceable) 0.04 GB / 978 files; Tier B (hours to rebuild: index, chunks, models, data.7z) 34.8 GB; Tier C (reinstallable: .venv, cache) 4.7 GB. Outside the repo: Ollama models 13.6 GB, HF cache 5.4 GB | Backup drive needs about 40 GB (+14 GB with Ollama) |
| Ollama models present | qwen2.5:3b, qwen2.5:7b, qwen3:4b, qwen3:8b, nomic-embed-text | no 14B model is installed |
| Fine-tuning | No training data, adapter, checkpoint or experiment exists. A commit `7f1195d` ("GSMS-B fine-tuning importers") exists ONLY on remote branch `claude/cool-allen-9mj7qc`; `finetune/` is not in the working tree. It would use Apache/CC-BY HF datasets with a section-level train/test split | Bundle carries that branch. Fine-tuning cannot be evaluated from experiments that do not exist (see section 3) |
| Prior benchmark facts | Held-out 40 (qwen2.5:3b): baseline 37/40, agents 32 -> 33 -> 36 after a rule designed on this same set; retrieval recall@4 95%, precision@4 83.5% (lay 80% / 64%) | the 90% is not independent (stated in every report) |

## 2. Plan and status
| Phase | Work | Status |
|---|---|---|
| 0 | Inspect, inventory, plan | done (this file, `manifest` tooling) |
| 5 | Migration tooling: `build_manifest.py`, `capture_source_state.py`, `backup.ps1`, `verify_backup.py`, `restore.ps1`, `verify_migration.py`, `SECRETS.md` | scripts written and syntax-checked; NOT yet run end to end (needs the machine idle) |
| 2 | Agent ablation: full / no_counterpoint / no_redundant_research / no_revision / lean vs baseline, same 40 questions | RUNNING (`benchmark/ablation_bench.py`), several hours; GPU and RAM are in use |
| 1 | RAG reliability audit: retrieval-only benchmark, independent recount of 95% / 83.5%, gold-source adequacy, missing-source and irrelevant-retrieval reports, corpus quality | queued behind the ablation (loads the 1.2M-chunk corpus) |
| 3 | Blind evaluation set with reviewed gold | queued; see limits in section 3 |
| 6 | Model comparison on this PC: qwen2.5:7b, qwen3:8b (installed) and 3b/4b; 14B+ only on the new PC | queued behind the ablation |
| 4 | Fine-tuning decision | decision rules in section 3; data-driven answer needs the results of 1, 2, 6 |
| 7 | Post-migration validation | `verify_migration.py` ready; runs on the new PC |
| 8 | Final decision report | after 1-3 and 6 |

## 3. Decisions and constraints you should know now
- **"Independently reviewed gold"**: a legal gold set can only be as independent as its reviewer. Gold derived mechanically from the corpus (statute text, judgment metadata) is independent of the system; reasoning and scenario gold needs a lawyer. I will build the mechanical parts and mark the rest "author-written, unreviewed" unless a lawyer reviews it.
- **Fine-tuning rule**: fine-tune only if, after better retrieval, prompts and orchestration, failures remain that are (a) reasoning errors with correct evidence in context and (b) repeated across question types. With evidence on 3b and 7b, the ablation and the retrieval audit decide this; no assumption is made.
- **Model comparison**: this GPU has 8 GB, so 14B at Q4 (~9 GB) would offload to CPU here and its latency would not represent the new PC. Quality can be compared here; speed and VRAM numbers for 14B+ must be re-measured on the new PC (`benchmark/model_bench.py` / `heldout_bench.py`).
- **Everything in `migration/` is non-destructive**: it copies; it never moves, deletes or rewrites data on this PC, and never writes plaintext secrets.

## 4. Migration risks
1. Chroma is 22.7 GB; copy only with the app stopped, then compare collection counts and the retrieval probe (done by `verify_migration.py`).
2. Do not copy `.venv` (paths are baked in); rebuild with `uv sync --frozen` on a signed python.org 3.12.
3. Absolute paths in `.env`.
4. Staged judgments are awaiting human approval: approval states and original checksums are verified after restore, never altered by it.
5. Ollama digests must match; otherwise results will not be comparable.
6. MySQL restore needs a pre-created empty user; credentials are re-issued, not copied (SECRETS.md).
