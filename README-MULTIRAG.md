# Multi-RAG Upgrade — 4-Domain Legal & Banking Intelligence Engine

Autonomous multi-terminal orchestration + deterministic hybrid retrieval +
upgraded MCP server, built on top of the existing Contract Analyzer
(Flask API, Celery + Redis, FAISS, RandomForest stress model).

## What was built

| Piece | Path |
|---|---|
| Orchestrator (seed / stats / reset) | `pipeline/coordinator.py` |
| Parallel shard worker (isolated writes only) | `pipeline/worker.py` |
| Index builder (FAISS IP + FTS5 per domain) | `pipeline/build_indexes.py` |
| Live monitor dashboard | `pipeline/monitor.py` |
| Terminal spawners | `pipeline/spawn_terminals.py`, `pipeline/launch_workers.ps1` |
| SQLite task queue (WAL) | `pipeline/queue.db` |
| Deterministic retriever (lexical + dense + RRF) | `rag_engine/deterministic_retriever.py` |
| Deterministic embeddings (ST + hash fallback) | `rag_engine/embeddings.py` |
| Upgraded stress analyzer (math + RF) | `mcp_server/stress_analyzer.py` |
| Multi-RAG MCP tools (Pydantic-validated) | `mcp_server/multi_rag_tools.py` |
| Upgraded MCP server (4 new routes) | `mcp_server/server.py` |
| Celery integration helpers | `celery_worker/tasks_multirag.py` |
| Benchmark (quality + determinism + stress) | `tests/benchmark_multi_rag.py` |

## The 4 RAG databases (`data/multi_rag/<domain>/`)

Each domain = **exact FAISS `IndexFlatIP`** (`faiss.index`) + **SQLite FTS5**
(`metadata.db`) + `manifest.json`. 864 docs total, all retrieval-test prose.

- `rbi_guidelines` (192 docs, 8 shards) — Fair Practices Code, digital
  lending/KFS/APR/cooling-off, penal charges, cards, recovery agents,
  spread reset, grievance, LSP/DLA. No invented circular numbers: every doc
  carries a paraphrase disclaimer (`GROUNDED_PARAPHRASE_FOR_RETRIEVAL_TEST`).
- `consumer_laws` (192 docs, 8 shards) — CPA 2019 themes, undue influence,
  restraint clauses, penalty vs liquidated damages, SARFAESI notices,
  arbitration, remedy mapping (`contract_red_flag → statute theme → remedy`).
- `data_protection_laws` (120 docs, 6 shards) — DPDP consent/purpose/
  fiduciary themes, SPDI, Account Aggregator minimisation, lending-app
  scraping bans.
- `bank_tnc_corpus` (360 docs, 12 shards) — 7 institutions × products
  (standard wording) + 5 adversarial mutation shards (foreclosure traps,
  spread jumps, auto-debit stacking, data overreach, forced arbitration).
  Every predatory doc is tagged `provenance=SYNTHETIC_ADVERSARIAL_CORPUS`.

## Deterministic retriever

Per domain: FTS5 lexical (+ optional `category/topic/institution` filters)
and exact `IndexFlatIP` dense search, fused by **Reciprocal Rank Fusion
(k=60)** with `doc_id` tie-break. Clause signals
(interest/APR/penal numbers, lock-in, arbitration, data-access flags) are
extracted with regex; `audit_contract()` returns a cross-domain bundle with
`contract_risk_features` (predatory count, max severity, penal flag).

## MCP server — new tools (all Pydantic-validated)

- `POST /audit_contract_multi_rag` — clause-by-clause 4-DB retrieval.
- `POST /query_legal_domain` — single-domain query + filters.
- `POST /run_financial_stress` — deterministic EMI/DTI/penal math **plus**
  the legacy RandomForest (contract-risk uplift added transparently).
- `POST /redressal_brief` — negotiation points, KFS gaps, escalation path.
- `GET /multrag_health` — per-domain vector/lexical status.

Legacy routes (`/predict_stress`, `/query_loans`, `/loan_stats`) untouched.

## Parallel execution (this machine)

- `pipeline/queue.db`: 34 tasks (8+8+6+12), WAL + `busy_timeout=30000`,
  atomic `BEGIN IMMEDIATE` claims.
- 8 worker terminals (`w1`–`w8`, domain affinity 2 per domain) + 1 live
  monitor, spawned as visible PowerShell windows; per-worker logs in
  `pipeline/logs/`.
- Verified run: **w1=7 rbi, w3=8 consumer, w5=6 data-prot, w7=12 bank**
  (siblings w2/w4/w6/w8 drained-clean); 172,917 tokens burned; 0 FAILED.
- Workers write ONLY `data/shards/<domain>/shard_*.jsonl` + their queue row.

## Reproduce

```powershell
cd contract_Analyzer
uv run python pipeline/coordinator.py --seed
uv run python pipeline/build_indexes.py
uv run python tests/benchmark_multi_rag.py
powershell -ExecutionPolicy Bypass -File pipeline\launch_workers.ps1 -Workers 8
uv run python pipeline/monitor.py --once
```

## Honesty notes

- Regulatory/statute text is paraphrased retrieval-test prose, never cited
  with invented circular numbers or section numbers as verified law.
- Adversarial bank clauses are synthetic and always tagged, so evaluation
  stays clean.
