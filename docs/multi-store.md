# Explicit multi-store retrieval

`palace.multistore.search_stores(query=..., stores=[...])` searches a declared set of stores and returns `StoreHit` values with a canonical `store`, the existing `SearchHit` in `hit`, and an `origin_id` pair. Local chunk identifiers can collide across stores; origin pairs cannot. Store argument order does not affect ties. Duplicate paths (including aliases), missing databases and incompatible embedding identities refuse the whole request. Database reads do not create directories.

Each vector query uses the store's recorded embedding convention, model, provider and dimension. Matching identities share one invocation-local vector cache; different identities require separate embeddings. Every configured remote boundary is checked before any provider is constructed. A real shared remote request is audited in the first canonical store for that identity, which owns the constructed provider. No provider is substituted. Injected providers remain caller-owned; constructed clients and database snapshots close on success or failure.

Each store runs the existing retrieval and expansion pipeline. Cross-store fusion uses per-store ranks rather than incomparable raw vector or BM25 scores. The candidate union is hydrated and reranked once, with store-qualified identifiers preserving origin through ties and collisions. Retrieval defaults, pool sizes, models and expansion settings are unchanged. A missing reranker is a strict error in both the multi-store library and CLI; `strict=False` or `--allow-rerank-failure` explicitly permits fused results with `failed` status. `--no-rerank` reports `disabled`. A request with one CLI store retains the existing single-store behavior.

## Prepared search

`search_stores` is exactly `prepare_store_search` followed by `execute_prepared`, and a library caller may call the two steps separately. `prepare_store_search(...)` takes the same arguments except `reranker`, plus `injected_reranker=True` when execution will receive a caller-owned reranker. It makes every refusal a search makes before provider input, including a pool the vector leg cannot serve: above 10,000 for a published S3 Vectors index, or one whose recorded dimension differs from the store's, and above sqlite-vec's 4,096. These bounds are checked after every boundary and identity check, so a security refusal still wins, and they keep their existing texts. It then makes the query expansion and embedding calls: one rewrite request, one passage per distinct variant, and one embedding per distinct input per recorded identity. Each provider receives the same calls, inputs and order as in a single search; only their interleaving with vector queries moves. It returns an immutable `PreparedStoreSearch` and holds no database connection, snapshot or provider afterwards; constructed providers close, injected ones stay caller-owned.

`execute_prepared(prepared, reranker=...)` admits each store again and searches the rows it has now: files indexed, edited or removed since preparation are found as they are. It re-checks the remote-corpus boundary against the store's current watch roots. It refuses, before any vector query or rerank, when a store's database is missing, when its recorded identity, embedder selector, vector-backend selector, published S3 Vectors index (region, bucket, index, ARN, dimension, text metadata or embedder) or configured reranker has changed, or when the reranker injection differs from preparation. Any selector edit, including boundary-assertion text, requires preparing again; a republished index with the same identity does not. Execution never embeds or expands. It still sends the vector query to a store whose leg is a published S3 Vectors index, then reranks once with `strict` exactly as `search_stores` does. A prepared value is sealed with a key drawn when the module is imported; one that was altered or hand-built, or that comes from a process that did not inherit the key (a spawned or separate process; a forked child inherits it), is refused before any store is opened.

A caller that keeps its own consistency window can therefore prepare outside it and open the window only around execution and its own reads. Execution still does provider or model work inside that window: the S3 Vectors query for a store using that leg, and the union rerank (a local model or an endpoint request) when reranking is enabled. Only retrieval through local sqlite-vec is free of provider latency.

On success, provider calls are as in a single search. On failure they can differ, because every expansion and embedding now happens before any vector query. An expansion failure, a rewrite with no searchable term, or an embedding failure for a later variant or identity now refuses before any S3 Vectors request. Conversely, a failure that can occur only during retrieval (a vector-query or database error, or a store change between the two steps) now happens after all of preparation's embeddings, which a single search would have skipped. A pool or dimension bound now refuses before embedder construction, the expander probe, any embedding and any earlier store's vector query, so for a request that is invalid in both ways it can replace one of those refusals; no security refusal is displaced. In execution the bounds are part of admission, so a pool that a changed vector leg can no longer serve refuses with the bound's text rather than the binding-change text; either way execution refuses before any request, and preparing again reports the actual cause. Both steps admit the stores, so `search_stores` opens each snapshot, and constructs each S3 Vectors client without a request, twice.

## Prepared search and returned-hit evidence

One store has the same two steps. `palace.search.prepare_search(query=..., store=...)` takes `search_reranked`'s arguments except `reranker`, plus `rerank_enabled` (default on), `injected_reranker` and `evidence`. With reranking off it prepares `search`'s retrieval, or `search_expanded`'s when `hyde` or `multi_query` is set. It validates as the matching entry point does, loads the configured reranker before looking for the database (unless one is injected), admits the store in one read snapshot without constructing any provider, closes that snapshot, and only then constructs the embedder and expander and makes their calls in the entry point's order: one rewrite request, then for each variant its passage, the keyword leg's term check and its embedding. Duplicate variants are embedded again, exactly as before. A store without a chunks database prepares as absent: execution returns the entry point's empty result (`disabled` with no hits, or `applied` with the configured reranker's identity), and metadata filters still refuse.

`palace.search.execute_prepared_search(prepared, reranker=...)` returns a `RerankedSearch`. It opens a fresh snapshot, repeats every admission check (including the reranker preflight and the boundary check against the store's current watch roots), and refuses before any vector query when the recorded identity, embedder selector, vector-backend selector, published index or configured reranker changed, when a database appeared or vanished since preparation, when the reranker injection differs, or when the value was altered or not prepared in this process. It replays the prepared embeddings and expansions in call order and never embeds or expands. Reranking, its `strict` posture (`strict=None` resolves at preparation as in `search_reranked`) and its statuses run after the snapshot closes; a value prepared without reranking returns `disabled`. `search`, `search_expanded`, `rerank_candidates` and `search_reranked` are now exactly these two steps, with unchanged signatures, results and refusal texts. On success each provider receives the same calls, inputs and order. On failure they can differ, as for several stores: every expansion and embedding now happens before retrieval, so a failure that can occur only during retrieval (a vector-query or database error, or a store change between the two steps) now follows embeddings the entry point used to skip, and an expansion, no-term or embedding failure now refuses before any S3 Vectors request.

The two seams rerank at different points. The single-store seam reranks after its retrieval snapshot closes. The multi-store seam reranks once over the union while every store's snapshot is still open, so its evidence and its rerank both run inside those snapshots.

`evidence=True` (on `prepare_search`, `prepare_store_search` or `search_stores`) attaches `evidence`, one `palace.prepared.HitEvidence` per returned hit in result order, on every return path: applied, disabled, failed and empty. It requires a vector leg: `mode="bm25"` refuses before any provider call. Each entry is read in the retrieval's own read transaction, before that snapshot closes; with reranking, the single-store seam reads it for every fused candidate (at most `rerank_in`), so the rerank's outcome cannot change which rows were read. Each entry costs at most one primary-key row read, one vector read and one embedding-input digest read. Without the flag `evidence` is `None` and nothing extra is read.

Each entry names its `store`, `chunk_id`, the store's embedding `identity` and the chunk's `watch_root`, `path`, `file_hash`, `section_index` and `window_index`. `file_hash` is also `None` when the chunk's file row is absent. Only a `verified` entry carries content: the exact stored `body`, its recorded `body_hash`, the committed embedding-input digest `input_sha256`, and the exact stored little-endian f32 vector bytes `vector_f32`. The first failing check, in this order, sets the status:

`distinct=palace.prepared.DistinctResults(key=..., limit=...)` (on `execute_prepared_search` and `execute_prepared`, both also exported from `palace.search`) returns at most `limit` hits, one per caller-supplied key, from the bounded pool the search already produced; without it every route returns exactly the result above, with `distinct` `None`. On the reranked route the pool is every admitted candidate (`rerank_in` fused hits for one store, the union of each store's `rerank_in` for several), ranked by the same single rerank call: every supported reranker scores all admitted candidates in one call and Palace truncates locally, so only that local truncation is lifted, with the same calls, candidates and inputs. When the rerank fails without `strict`, the pool is the admitted candidates in fused order; on the disabled multi-store route it is the fused union; on the single-store direct and fused routes it is the hits already returned, bounded by `limit`, so a caller wanting a deeper pool there raises `limit`. With evidence prepared, every pool hit's evidence is read in its store's retrieval snapshot, as above. After every snapshot and any vector-cache lease have closed, Palace calls `key(hit, evidence)` once per pool hit in pool order, with the `SearchHit` (or `StoreHit`) and its `HitEvidence`, or `None` without evidence. The key returns a string group key, or `None` to mark the hit ineligible; an ineligible hit is dropped and never fills a group, so the best-ranked eligible hit of each key is kept. The walk stops as soon as `limit` hits are kept. Kept hits retain their rank and score fields and their evidence stays aligned. `distinct` reports `DistinctOutcome(pool, walked, ineligible, duplicates, returned, underfilled)`, counted over the walked hits; `underfilled` means fewer than `limit` were kept after the whole pool was walked. Cross-store identity is whatever the key says: key by a shared source identity to collapse copies across stores, or by an encoding of `StoreHit.origin_id` to keep them. A non-callable key, a limit that is not a positive integer, a non-`DistinctResults` value or a key result that is neither a string nor `None` refuses with `IndexError`; an exception raised by the key propagates.

| Status | Meaning |
|---|---|
| `remote-only` | The store's vector leg is a published S3 Vectors index; nothing remote is requested for evidence. Identifying fields come from the local row, and are `None` only when the hit has no local row. |
| `missing-local-row` | The hit has no local chunk row in a store whose vector leg is local: an orphan vector or keyword posting. Its identifying fields are `None`, since no local file identity exists. The multi-store seam never returns such a hit: its candidate hydration refuses the whole request, with or without evidence, as before. |
| `body-hash-mismatch` | The SHA-256 of the stored body differs from its recorded `body_hash`. |
| `missing-vector` | The chunk has no stored vector. |
| `malformed-vector` | The stored vector is not `4 × dim` bytes, or holds a non-finite value. |
| `missing-input-digest` | An explicit representation has no valid recorded embedding-input digest for the chunk. |
| `verified` | Every check passed. |

A damaged entry does not fail the call or change the hits; the other entries are still verified. Palace reports; the caller owns any policy it applies. The evidence has limits:

- It attests the returned rows only. It cannot detect a row that should have been returned and was not.
- A damaged vector or keyword posting may already have shaped the ranking that chose the returned rows.
- It does not prove that the stored vector embeds the stored body.
- Evidence exists only when retrieval succeeds. In particular, `malformed-vector` covers a stored vector that retrieval tolerates, such as one with an infinite component; a stored vector holding NaN that the vector query reaches makes sqlite-vec report no distance, and the search fails with a `TypeError` (not the usual `IndexError`) before any evidence is read. Not every malformed vector therefore yields an entry.
- `body_hash` is an unkeyed digest stored beside the body, so it detects accidental damage, not a deliberate edit of both.
- During execution a store whose leg is a published S3 Vectors index still receives its query request, and a configured reranker still runs (outside the snapshot for one store, inside the snapshots for several).
- There is no atomicity across stores: each store's entries come from that store's own snapshot.

## Checking candidates before scoring

Prepare with `evidence=True` and local vectors. At execution pass `candidate_policy=CandidatePolicy(allow, exclude_directory="records")` to `palace.search.execute_prepared_search` or `palace.multistore.execute_prepared`. Import `CandidatePolicy` from `palace.prepared`. Omit the directory when searching all kinds of records. With a directory, each store excludes its literal, case-sensitive path prefix followed by a slash before keyword, vector and cached candidate limits. Reserve that prefix across all roots in the search. Metadata restrictions still apply. Preparing may already disclose a query to the configured embedding or expansion provider. A candidate policy cannot undo that. Keyword-only mode lacks the necessary evidence and remote vector backends are refused.

The caller's `allow(item)` receives verified `HitEvidence` for each candidate in the bounded pool. Check its store, key, identity and exact representation against current source authority. A path alone cannot establish that a row is current. Use opaque keys safe to send to providers. Path information can contribute to default embedding and reranking text. The callback runs on the search thread with a store read snapshot and any applicable cache lease held. Keep it fast. Do not write to or re-enter the store. Evidence now costs a row and vector lookup for every candidate checked. Directory exclusion can also require a scan of the index.

Use `CandidatePolicy(allow, on_unverified=observe)` to count damaged candidates during that same retrieval. For each unverifiable candidate, `observe(store, path, status)` receives the store directory, relative path (or `None` for a missing row) and verification failure. It receives no content or vectors. Its return value is ignored, and the candidate stays excluded. The same callback restrictions apply.

Only an explicit `True` from `allow` permits scoring and return. Unverified and denied entries drop out without widening or refilling the pool. A callback exception aborts the search. A failing scorer can return only the eligible fallback. An empty eligible pool never calls a scorer and reports applied when reranking was requested, disabled otherwise. Eligible results retain their original rank contributions, one combined rerank if enabled and the optional distinct selection after scoring.

This check binds one retrieval snapshot. When permission can change, the caller must prevent withdrawal during disclosure, cover provider retries under the same protection, and recheck results against its own source before serving them. New requests need a fresh authorization decision. Without a policy, execution retains the existing behavior.

## Production invocation

Repeat `--store` to request multiple stores. Each must already contain a compatible index and have its required inference provider available.

```bash
palace search --store /path/to/store-a --store /path/to/store-b "retention policy"
```

Use `--json` for JSONL with `store`, `origin_id`, local hit fields and `rerank_status`. Human output includes the store on each result. Missing stores and strict failures exit nonzero without partial results. Zero-hit JSONL is empty; the library still returns its status. A zero-hit `applied` status does not prove reranker health because no inference is needed.

## Synthetic walkthrough

Run these commands from the repository. The driver builds six fixture documents, uses token-hashed embedding vectors and a lexical reranker, and routes search through the production CLI. It needs no model download, service, paid call or real corpus. These vectors are fake: query these stores only through the driver. This demonstrates retrieval plumbing and origin, not learned-model quality. The operator's perceptual acceptance remains open after the automated checks.

Create the marked fixture directory; an existing `.demo` refuses without overwriting it:

```bash
./bin/palace-multistore-demo setup
```

Search both stores and inspect the origin of each retention result:

```bash
./bin/palace-multistore-demo search --store .demo/store-a --store .demo/store-b "retention policy"
```

Reverse the store order; the result order should remain identical:

```bash
./bin/palace-multistore-demo search --store .demo/store-b --store .demo/store-a "retention policy"
```

Remove one store from the request; only that store's documents should remain:

```bash
./bin/palace-multistore-demo search --store .demo/store-a "retention policy"
```

Request a missing store; the command should refuse the whole search and leave the path absent:

```bash
./bin/palace-multistore-demo search --store .demo/store-a --store .demo/missing "retention policy"
```

Inspect unrelated results with scores. Vector retrieval may still return candidates; zero lexical scores are not semantic relevance, and this phase adds no relevance threshold:

```bash
./bin/palace-multistore-demo search --store .demo/store-a --store .demo/store-b --verbose "lunar geology"
```

Inspect exact origin pairs in machine output:

```bash
./bin/palace-multistore-demo search --store .demo/store-a --store .demo/store-b --json "retention policy"
```

Cleanup verifies the marked inventory and refuses to remove changed or unexpected content:

```bash
./bin/palace-multistore-demo cleanup
```

Each query prints its measured in-process duration to stderr. Those synthetic measurements exclude startup, real inference, network latency and production corpus size; they are not production latency estimates. The retained search tests separately prove shared and different embedding identities, collision-safe origin, rank-only fusion, one rerank of the full union, strict/explicitly degraded failure, and nondestructive refusal. Platform qualification is described in [portability](portability.md).

As of 2026-09-06, the six-document macOS ARM64 fixture returned retention-related text in all top-three combined results, with both store origins represented. Reversing store order produced identical JSONL. Five repetitions measured median in-process times of 6.875 ms for one store and 9.708 ms for both with the same stub providers. The unrelated query produced zero lexical rerank scores. These observations validate fixture behavior, not semantic quality or a production speed advantage. Missing/duplicate/outside-demo store requests refused, and cleanup preserved an intentionally added unexpected file before succeeding after that owned test file was removed. Disposable fixtures use rollback journals because read-only WAL connections can create sidecar files; cleanup checks the complete unchanged fixture inventory.
