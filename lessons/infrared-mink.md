---
title: Test revocation at each transmission boundary
scope: local
proposed_surface: test
source: kickoff
slug: infrared-mink
status: candidate
filed: '2026-12-18'
occurrences:
- date: '2026-12-18'
  ref: Private provider cancellation correction before 1.0.0
---

A mock HTTP 503 exposed a second embedding request and a second reranking request after the first attempt revoked authority. Successful retrieval and normal retry counts had missed this. For adapters with their own retry loop, cancel in a mock transport and compare the requests that crossed it with the audit and usage records. Include a cancellation during the mandatory audit write, when an admitted attempt can still be stopped before transmission.