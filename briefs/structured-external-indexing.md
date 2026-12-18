---
title: "Structured external indexing"
date: 2026-09-30
status: draft
scope: "Public technical design and limitations; no private corpus or deployment evidence is included."
---

# Structured external indexing

## Proposal, not shipped promise

Extend the generic indexing core to accept stable structured records, typed metadata, multiple retrieval representations and independent vector spaces. This remains a design proposal; support is established only by current API documentation and tests, not by this brief.

## Producer and consumer responsibilities

A consumer supplies authorized records with stable source identity and owns domain semantics, completeness and publication. Palace reconciles the supplied surface and reports failures. It does not infer a corpus manifest, domain registry, client workflow or deployment intent.

## Identity and reconciliation

Representations of one source unit retain their relationship without collapsing different vector spaces. Each space has explicit model/provider/dimension/convention identity. Filters and lexical profiles need typed validation. Incremental replacement and deletion need precise scope so a partial batch cannot erase unrelated records.

## Acceptance before implementation

Define hermetic synthetic cases for multiple representations, incompatible spaces, interrupted reconciliation, removed records and absent input. Resolve persistence, migration, query fusion and cost visibility in a concrete plan before making public support claims.

## Independent logical sources

An application may own a collection of independently changing text records. It supplies a stable relative key, selected text and a currentness decision for each record, and keeps the authoritative state elsewhere. It needs to replace every part of one record atomically without writing a file or creating a separate filename hit. Equal text at different keys stays independently addressable. Each record uses the existing store identity and ordered embedding convention. Empty text retires a projection through explicit path deletion. Unselected fields stay outside the inputs.

A caller may reserve a directory of keys for a separate opt-in collection. Queries excluding it should give other sources their ordinary retrieval budget. Within the bounded results of local retrieval, a caller that can verify currency needs evidence from the search snapshot before any passages go to a reranker. A refusal removes that passage from both scoring and output. The caller must coordinate concurrent changes at the disclosure boundary and recheck currency before using results. Earlier disclosures cannot be recalled.

Deleting or replacing content removes it from subsequent local retrieval. A caller with exclusive access also needs a separate completion step after a batch to reclaim obsolete full-text segments, vector change history and database residue. A busy reader or storage error can postpone that step and must be reported. Copies in memory, independently managed exports, backups and remote services require their own controls. This extension is limited to the existing local text representation and does not implement the wider proposal above.
