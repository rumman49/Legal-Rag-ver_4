# Chunking and collection audit

Scope: the live corpus the app is configured to serve (`CORPUS_DIRECTORY` = `data/build_full`, `chunker_hash` 215006d42b58, schema 2.1.0).
Method: read-only full pass over `chunks.jsonl` (1,203,724 records, 2.5 GB), read-only SQL on `chroma.sqlite3` (`mode=ro`, never opened as a Chroma client), and a second full pass for structure. Nothing was rebuilt, moved or written in the index. Scripts: `scripts/scan_chunks*.py`, `chroma_inspect.py`, `reconcile.py`, `extract_examples.py`, `scan_judgments.py`, `scan_structure.py`. Raw outputs: `scan_chunks.json`, `scan_chunks2.json`, `chroma_inspect.json`, `reconcile.json`, `examples.json`, `scan_judgments.json`, `scan_structure.json`, `section_gaps.json`.

Note: `CLAUDE.md` still describes the old 89,499-chunk corpus (IPC, CrPC, Evidence Act and Constitution "not indexed", BNSS "failed"). That is stale. The live corpus contains the IPC, CrPC 1973 and Indian Evidence Act (as repealed acts), BNS, BNSS, BSA, and two copies of the Constitution.

## 1. The five collections

| Collection | Chunks | What it holds (actual `document_type` counts from Chroma metadata) |
|---|---:|---|
| `chunks` (original) | 1,205,898 | everything, 16 document types |
| `legal_legislation` | 460,152 | act 374,931; repeal_act 32,854; ordinance 24,098; amendment_act 13,471; statute 13,232; constitution 1,566 |
| `legal_regulations` | 393,265 | rule 178,974; notification 109,095; regulation 67,163; circular 17,711; order 9,715; schedule 8,485; act 1,772; form 212; statute 138 |
| `legal_judgments` | 349,724 | judgment 349,724 (all Supreme Court of India, see section 5) |
| `legal_other` | 1,241 | appendix 395; document 846 |

### The 1,516-chunk difference, explained at id level (not assumed)

`1,205,898 (original) - 1,204,382 (sum of the four) = 1,516`. Reconciliation of the actual id sets (`reconcile.json`):

| Fact | Count |
|---|---:|
| ids in `chunks.jsonl` | 1,203,724 |
| ids in Chroma `chunks` that are NOT in `chunks.jsonl` | **2,174** (all in a split collection: legislation 926, judgments 453, other 795) |
| ids in `chunks.jsonl` missing from Chroma `chunks` | 0 |
| ids in `chunks` but in none of the four split collections | **1,516** |
| ids in more than one split collection | 0 |
| split ids not present in the original | 0 |
| split collection chosen differs from `classify()` for the same chunk | 0 |

- The 1,516 are exactly the "exact duplicate" set the migration script skipped. I recomputed the script's signature (`act_title`, `provision_path`, SHA-1 of text) over the chunk file and the id set is identical (`original_not_in_split_equals_sig_dups = true`). Types: schedule 302, regulation 527, act 337, rule 157, notification 119, order 28, circular 27, amendment_act 8, judgment 8, ordinance 3.
- The 2,174 extra Chroma ids are chunks written through the older upload/acquisition path. They have a different, older metadata schema (`act_name`, `chunk_id`, `chunk_type`, `parent_id`, `hierarchy_path`, `source`, `page_start/page_end`, text stored inside Chroma; they have no `act_title`, `source_file` or `source_url`) and are not in the chunk file. Their text lives only in Chroma. They were counted in the "1,204,382" because they sit in the original and were copied.
- **Caveat on the 1,516:** the signature ignores `doc_id`. 454 of the 1,516 skipped chunks have identical title, path and text but a **different** `doc_id` than the chunk they were "duplicated" against (for example schedules and notifications reusing the same text). They are not true duplicates of a document; their provenance (their own `doc_id` and `source_url`) is lost from the split collections, though the same text remains retrievable through the other document. Eight judgment chunks are trivial header fragments (9 to 60 characters). Severity: low.

So the answer to "do all collections contain exactly the same records?" is: no, by design. The four split collections are a lossless partition of the original except for those 1,516 skipped chunks, and the 2,174 older-schema chunks are present in the splits but not in the chunk file.

### Are the collections divided correctly?

- Mechanically yes: partition by `document_type`, no overlaps, every split id exists in the original, vectors/metadata copied (the migration's own verification is recorded in `data/reports/collection_migration.md`; I independently verified ids and plan agreement).
- Semantically, mostly. Issues:
  1. `legal_regulations` contains 1,772 chunks typed `act` and 138 typed `statute`, moved there by a title regex (`... Rules/Regulations/Scheme ...`). That is a heuristic on the title, not on the document type (`collections.py:classify`). It is plausible but unverified; I did not hand-check these.
  2. `schedule` (749 documents), `order`, `circular`, `form` and `notification` all go to `legal_regulations`. A "schedule" is a stand-alone document type here (24% of its chunks are under 200 characters) and is not necessarily subordinate legislation.
  3. `legal_other` mixes 446 chunks of the new schema (appendix 395, document 51) with 795 chunks of the old upload schema.
  4. The retriever's default path (`/api/ask`) still queries the **original** `chunks` collection (`CorpusStore.vector_search(collections=())`). Only the agent path uses the split collections (`rag/collections.py:AGENT_COLLECTIONS`). So the split currently benefits the multi-agent route only.

### Metadata consistency

Key coverage from the chunk file (share of chunks of that type that carry the field):

| Field | act | rule | regulation | notification | judgment | constitution |
|---|---:|---:|---:|---:|---:|---:|
| `doc_id`, `source_file`, `source_url`, `status`, `jurisdiction`, `heading_context`, `provision_path`, `part_index/part_count` | 100% | 100% | 100% | 100% | 100% | 100% |
| `section_no` | 79.3% | n/a (`rule_no` 76.4%) | n/a (`regulation_no` 73.2%) | n/a (`rule_no` 54.3%) | n/a | n/a (`article_no` 78.5%) |
| `section_heading` | 70.4% | 66.8% | 51.4% | 29.8% | 7.6% | 99.7% |
| `amended_by` | 28.6% | 1.0% | 0.8% | 0.3% | 2.0% | 50.5% |
| `chapter_no` / `chapter_title` | 29.3% / 19.5% | 25.6% / 19.1% | 34.9% / 27.7% | 5.2% / 3.7% | - | 38.1% / 38.1% |
| `court`, `citation`, `decision_date`, `judges`, `case_number` | - | - | - | - | 100% | - |
| `judgment_role` | - | - | - | - | 98.0% | - |
| `para_range` | - | - | - | - | 90.4% | - |
| `outcome` | - | - | - | - | 98.9% | - |
| `page_start` / `page_end` | **0%** | **0%** | **0%** | **0%** | **0%** | **0%** |

Findings:
- **Document and source ids are preserved everywhere** in the new schema (`doc_id`, `source_file`, `source_url`, unique `chunk_id`: 1,203,724 unique, 0 repeated).
- **Page numbers are not available** for the main corpus. `page_start/page_end` exist only on 2,085 of the 2,174 older-schema chunks (0.17% of the index). `/api/ask` citations therefore return `page_start: null` (seen in a live response). A user cannot be pointed to a page of the source PDF.
- **No true parent/child chunks exist.** `CorpusStore._normalize` sets every chunk to `chunk_type="parent"`; the pipeline reconstructs a provision at query time by grouping chunks that share (act, section/article/rule/regulation number) or, failing that, `provision_path`. `part_index/part_count` and `doc_id` are preserved so this regrouping is possible.
- `judgment` `outcome` is not normalised: `allowed` (4,230), `disposed` (757), `dismissed` (658) and `Dismissed` (532), `Disposed off` (161), `Appeal(s) allowed` (88) and others coexist. Filtering by outcome would miss cases. Severity: low.
- Section-number gaps (chunks with `section_no`, compared with the real section count of the Act): BNS 358/358, BNSS 531/531, BSA 170/170, NI Act 148/148, CPC 158/158, Companies Act 2013 470/470, Contract Act 266/266, IEA 164/167 (86, 145, 161 absent), IPC 491/511 (the 20 absent numbers are the sections omitted or repealed in the IPC itself, 13, 15-17, 56, 58-59, 61-62, 161-165, 226, 230, 478, 480, 490, 492), **CrPC 1973: 363/484 - 121 section numbers have no chunk**. I confirmed independently that section **438 (anticipatory bail) of the Central CrPC has no chunk**: a `provision_path` search finds sections 435, 436, 437, 439 and only a Delhi-state `Section 438`. Because the CrPC is also the old law behind many BNSS questions, this is a real source-data gap (category G). I did not verify why (source page, parser or omission).

## 2. Chunk size and overlap

Chunks are bounded by characters/tokens by the external chunker. Measured over all 1,203,724 chunks:

| document_type | chunks | docs | median chars | p95 | max | under 200 chars | provisions split in more than 1 chunk | provisions longer than the 1,800-char prompt cap | longer than the 6,000-char merge cap |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| act | 376,114 | 8,399 | 935 | 1,487 | 1,724 | 6.5% | 50,340 / 224,729 | 41,844 (19%) | 6,248 |
| judgment | 349,279 | 6,915 | 1,078 | 1,490 | 1,724 | 3.4% | 82,429 / 192,628 | 73,788 (38%) | 4,194 |
| rule | 179,131 | 4,496 | 1,055 | 1,487 | 1,724 | 6.2% | 18,643 / 79,657 | 16,431 (21%) | 4,084 |
| notification | 109,214 | 11,856 | 960 | 1,488 | 1,724 | 14.9% | 14,666 / 66,460 | 12,310 (19%) | 1,858 |
| regulation | 67,690 | 1,363 | 1,092 | 1,487 | 1,724 | 6.7% | 6,912 / 28,596 | 6,154 (22%) | 1,579 |
| repeal_act | 32,854 | 2,379 | 964 | 1,484 | 1,724 | 5.2% | 4,711 / 18,853 | 3,994 (21%) | 632 |
| schedule | 8,787 | 749 | 784 | 1,494 | 1,724 | 24.0% | 1,176 / 2,684 | 800 (30%) | 224 |
| constitution | 1,566 | 2 | 959 | 1,477 | 1,718 | 6.5% | 168 / 981 | 141 (14%) | 19 |

(other types, `scan_chunks.json`/`scan_chunks2.json`.)

- Size is **well controlled**: hard maximum 1,724 characters (about 400 tokens), p99 about 1,600. No empty chunks. No chunk anywhere near an embedding-window problem.
- **Overlap is effectively zero.** Among 538,107 consecutive parts of the same provision, the next part repeats the end of the previous one in only 1,648 (0.3%).
- **29% of part boundaries fall mid-sentence** (156,707 of 538,107: the previous part does not end in `.` `;` `:` `)` or a quote).
- **5.1% of continuation parts begin with `Provided`, `Explanation`, `Exception` or `Illustration`** (27,405). A proviso or exception is stored as a different chunk from the clause it qualifies.
- 0.7% of judgment, 2.2% of act, 4.0% of rule and 4.7% of repealed-act body chunks start with a lowercase letter or punctuation (continuation text).

Judgement: for retrieval granularity this is acceptable, **because the pipeline rejoins parts**: `CorpusStore.merged()` joins all chunks of a provision (up to 6,000 characters around the matched chunk), and each chunk was embedded with its `heading_context` prefix. The weakness is downstream: the joined provision is then cut to **1,800 characters** for the answer prompt (`SOURCE_CHAR_CAP`), and to **1,200 characters** per item when four or more items go to the analysis agent. 19% to 38% of provisions exceed 1,800 characters. See `generation_audit.md`.

## 3. Real chunks: good and bad (from `examples.json`)

**Good: BNS section 103 (Punishment for murder)** - one chunk, 456 characters, the complete provision with sub-section (2). Self-contained, heading in metadata, `section_no=103`.

**Good: judgment card** (Navtej Singh Johar, `71c7fb39be91`): card chunk carries case title, court, case number, citation `[2018] 7 S.C.R. 379; 2018 INSC 790`, decision date, bench, author judge, petitioner, respondent, outcome.

**Mixed: Negotiable Instruments Act s.138** - 2 chunks (1,399 + 550 chars). Part 1 ends `...within thirty days of the receipt of information ... as unpaid; and`; part 2 begins `(c) the drawer of such cheque fails to make the payment ... within fifteen days`, followed by the Explanation and the amendment footnotes. The proviso conditions (a), (b) and (c) are split across two chunks; only the joined provision is legally complete. A retrieval that returns only part 1 loses the 15-day condition, and the prompt cap (1,800 of 1,950 characters) just keeps it.

**Bad: BNS section 101 (Murder)** - 5 chunks, 5,438 characters in total: part 1 holds clauses (a) to (d) and the first illustration; parts 2 to 5 hold the remaining illustrations and **Exceptions 1 to 5** with their provisos and explanations. Part 2 starts with `(b) A, knowing that Z is labouring under such a disease ...` - an illustration number with no visible section context (the context exists only in `heading_context`). The Exceptions, which change the legal outcome, begin about 2,500 characters in. Any consumer that keeps the first 1,800 characters sees the rule and no exception (measured in `generation_audit.md`).

**Bad: RTI Act s.8** - 3 chunks. Part 3 contains the amendment notes including `Old Version:-- "(j) information which relates to personal information ..."`, i.e. superseded text sits in the same chunk as current text. A model or a lexical check can treat the old wording as current.

**Bad: judgment chunk text carries layout noise.** 104,687 of 342,364 judgment body chunks (30.6%) contain Supreme Court Reports margin letters (`A B C D E F G H`); the Navtej case header chunk begins `A B C D E F G H NAVTEJ SINGH JOHAR v. UOI THR. SECY. ...`. Some chunks also start with the running header `SUPREME COURT REPORTS [2023] 4 S.C.R.`.

**Bad: OCR noise in some delegated-legislation documents.** A table-like notification chunk reads `SRT WAIT H SAINT sig, WT-6(%) fe 03.10.2007 ... aarftraafeREATRAT` (a failed Devanagari OCR). Chunks with table-pipe formatting number about 2,300 in total (`scan_structure.json`), so tables are not systematically preserved as tables.

**Group-key collisions (merge risk).** `_group_key` (act name + section/article/rule/regulation number, else `provision_path`) ignores `doc_id`. Groups that combine **different documents**: schedule 748 of 2,684 groups (28%), act 3,614, notification 816, judgment 208 (1,077 chunks), rule 138, circular 154, order 104. Example: `The Maternity Benefit Act, 1961` and `THE MATERNITY BENEFIT ACT, 1961 (Andaman and Nicobar Islands)` share group `Section 2` and `Section 3`; two different judgments whose titles are equal share `Overview` and `Case header`. `merged()` then concatenates text from two documents into one "provision". Severity: medium for schedules and state copies of central acts.

## 4. Legal structure preserved?

| Need | Preserved? | Evidence |
|---|---|---|
| Act name, section number | yes | `act_title` 100%, `section_no` 79% of act chunks; the 21% without one: 2.2% card chunks plus preamble (11,258), schedule (5,965), chapter/part heading (3,278), other unnumbered units (49,067) |
| Subsection / clause | partial | `subsection` 12.9%, `clause` 12.3% of act chunks; the text itself keeps `(1)`, `(a)` markers |
| Explanations, provisos, exceptions | in the text, but separated from the clause they qualify in 5.1% of continuation parts | section 3 above |
| Amendment information | partial | `amended_by` on 28.6% of act chunks; footnotes in text (20,205 act chunks carry `Subs. by`/`Ins. by`/`Omitted by`); old text can sit beside current text (RTI s.8) |
| Tables and schedules | weak | schedule chunks: 24% under 200 characters, 28% of schedule groups collide across documents, ~2,300 chunks with pipe tables, some OCR garbage |
| Page numbers | **no** | 0% in the main corpus |
| Parent-child links | no (rebuilt at query time) | every chunk `chunk_type=parent` |

## 5. Judgments

- **All 6,915 judgments are Supreme Court of India, decided 2018 to 2026** (2018: 37,434 chunks, 2019: 49,296, 2020: 36,590, 2021: 40,794, 2022: 51,208, 2023: 43,869, 2024: 38,130, 2025: 41,091, 2026: 10,867). There are **no High Court, tribunal or pre-2018 judgments**. Kesavananda Bharati (1973), Maneka Gandhi (1978), Shreya Singhal (2015), Lalita Kumari (2013) and Arnesh Kumar (2014) were searched for by title and are absent (category G). `court_level` has one value.
- **Case metadata is excellent**: court, citation, decision date, bench, case number, parties, outcome on 99% to 100% of chunks.
- **Parts are distinguishable by label**, in 98% of chunks (`judgment_role`): analysis 106,152, facts 87,751, headnote 45,113, submissions 43,827, conclusion 30,771, header 26,495, issues 2,255. There are no separate "arguments" and "reasoning" beyond `submissions` and `analysis`, and no explicit "final order" label other than `conclusion`.
- **The labels are not reliable enough to enforce "holding vs submission".** Manual reading of a random sample (`scan_judgments.json`, auditor's judgement on the first 200 characters):
  - 16 chunks labelled `conclusion`: only 3 are operative conclusions or directions; 5 are quoted statute or treaty text, 4 are discussions of precedent, 3 are reasoning, 1 is a statement of allegations.
  - 10 chunks labelled `submissions`: 6 are counsel's arguments, 4 are facts, quoted precedent or the court's reasoning.
  - Over all judgments, 2,373 `submissions` chunks and 4,829 `facts` chunks contain holding language ("we hold", "held that", ...), and 2,152 `analysis` chunks contain counsel language. Small samples; the percentages are indicative, not exact.
  - Multi-opinion judgments are labelled in bulk: Navtej Singh Johar has 784 chunks of which 441 (56%) are `conclusion`. 91 of 2,731 judgments with at least 40 chunks have more than 40% `conclusion`. 195 judgments have no `conclusion` chunk and 521 have no `analysis` chunk.
- **Document-level duplicates:** 38 INSC numbers are shared by more than one document (45 extra documents, 3,586 chunks), for example `2020 INSC 106` (Sushila Aggarwal) is stored as `sc_2020.jsonl#9` (283 chunks) and `sc_2018.jsonl#112` (61 chunks) with different years and SCR citations. 26 title+year pairs repeat. Duplicates consume top-k slots and let two versions of one judgment appear as separate authorities.
- 216 judgment titles exceed 110 characters, some with running-header text appended (`INDIAN YOUNG LAWYERS ASSN. v. STATE OF KERALA 561 INDIAN YOUNG LAWYERS ASSO...`).

## 6. Direct answers

- **Is the current chunk division correct?** Mostly yes as a retrieval unit (bounded, consistently headed, all ids and source links preserved). Not yet as an evidence unit: zero overlap, 29% mid-sentence boundaries, provisos and exceptions often in a different chunk, and no page numbers. The reassembly step (`merged()`) hides most of this inside retrieval and then the prompt cap re-exposes it.
- **Are the five collections organised properly?** The partition is correct and lossless apart from 1,516 skipped near-duplicates (454 of which are not true duplicates). Boundaries are heuristic for about 1,900 chunks, the default query path does not use the split, and 2,174 older-schema chunks have inconsistent metadata.
