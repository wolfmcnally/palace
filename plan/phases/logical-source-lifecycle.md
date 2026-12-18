---
id: logical-source-lifecycle
title: Logical text sources and safe search admission
order: '20'
parent: null
depends_on:
- compatible-vector-reuse
- returned-hit-evidence
- distinct-source-results
informs: []
review_lane: full
evidence_lane: full
---

# Logical text sources and safe search admission

## Goal

Let an application replace one independently owned text record, prevent stale content from reaching a reranker or results, and finish removing discarded content from its local derived index. An edit must preserve unrelated records. A file-only query must be able to exclude a caller-reserved directory before it consumes the search pool.

## Brief refs

- [Independent logical sources](../../briefs/structured-external-indexing.md#independent-logical-sources)

## Scope and decisions

The operator authorized this stable library extension and subsequent 1.0.0 qualification. Keep every released default, caller representation and supported index working. Preserve the existing identity, candidate budgets, score formulas, distinct-result rules on the eligible pool and provider restrictions. No new canonical data in the index. No retrieval tuning, service changes, cloud calls, customer data or implicit remote erasure. Only disposable stores and deterministic local doubles. Package pinning, versioning and release checks follow the accepted implementation.

## Deliverables

- Add a public text planner using a caller-owned normalized relative path. No disk file, filename row, implicit body enrichment beyond the selected existing convention, or new index format is needed.
- Admit an optional local search restriction before the retrieval pool and a caller check against exact current evidence before reranking, for single and multi-store execution. Preserve existing calls and return types.
- Expose checked compaction after a batch of replacements or removals. Drop superseded full-text segments and feed history while preserving the vectors of surviving records.
- Document integration, recovery, cost and ownership, and exercise these boundaries with synthetic stores.

## Acceptance

- Index equal text under different keys and replace only one. Reopen, check evidence, full removal and preservation of all other keys. A multi-part update is atomic. Wrong vector identity or incomplete inputs cannot partially alter a prior publication. Inspect an existing supported store before and after using the opt-in operation.
- Test file-only retrieval competing with excluded sources, including vector-cache execution. Prove with captured reranker inputs that an obsolete candidate in either store never reaches scoring. Check disabled scoring, failed scoring, normal single scoring of the combined eligible pool and existing distinct selection. A failing check must not expose the candidate through fallback.
- After deletion or replacement, verify discarded text and vector markers are absent from managed, closed database files after compaction, including enabled feed and journal cases. A busy or failed compaction cannot report success. Check that survivors retain exact vector bytes, evidence and searchability. Demonstrate retry on a disposable fixture.
- Establish the supported public boundaries with anchored tests, targeted and complete gates. The operator approved up to eight test families and eight cases solely for this change. Record actual use.

User Demo: N/A — this is a library-only composition change with deterministic synthetic input, provider capture and storage checks. No operator account, service, UI or personal documents are involved.
