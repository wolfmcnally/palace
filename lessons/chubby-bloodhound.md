---
title: Prove that the byte marker survives the index representation before using it
  as a cleanup oracle
scope: local
proposed_surface: test
source: kickoff
slug: chubby-bloodhound
status: candidate
filed: '2026-12-18'
occurrences:
- date: '2026-12-18'
  ref: logical-source-lifecycle, code review and deliberate omissions of the full-text
    rebuild in both journal cases
---

An absence check can pass on a broken compactor if the tokenizer stems the original marker. A deleted plaintext body and a retired full-text segment need separate evidence. Use an unmistakable input whose token survives the index representation and verify that the exact closed-file assertion fails when the specific reclamation step is omitted. In the WAL and rollback-journal cases, omitting the FTS rebuild left the consonant-ending marker present after vacuum. Omitting only vacuum exposed a different residue.

Vector slots within a surviving extension page are another independent representation. Test with at least one other live vector on the page, inspect surviving bytes, and bind the claim to both the active extension and the version that created the layout.