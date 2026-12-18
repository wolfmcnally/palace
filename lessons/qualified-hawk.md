---
slug: qualified-hawk
title: Verify both exclusion and repair reporting in one damaged retrieval
status: candidate
scope: local
proposed_surface: test
filed: 2026-12-18
source: kickoff
occurrences:
  - date: 2026-12-18
    ref: "Candidate rejection reporting correction"
---

A damaged chunk disappeared from scoring and results. The caller lost the only observation it could use to flag the damage for repair. A fresh search could observe a different snapshot. The same synthetic retrieval had both a damaged and a healthy chunk, so its provider inputs, returned evidence and reported failure could be checked together.

When a retrieval policy filters damage before scoring, exercise the diagnostic and permission paths independently. A diagnostic should carry only the allowed identity and reason. Even a truthy observer result must leave the rejected candidate out of authorization, provider calls and fallback results.
