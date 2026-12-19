---
name: rag-engineering
description: "RAG system design and repair: decides whether retrieval is needed, keeps source provenance and access filtering through parsing, chunking and indexing, handles freshness and deletions, and tunes one measured retrieval bottleneck at a time. Use when building or fixing a retrieval pipeline. Owns the retrieval design inside any agent framework."
---

# Make retrieval serve the actual question

## Inputs

Use representative user questions, permitted source corpus, current search/retrieval implementation, source access rules, freshness needs and existing answer-quality evidence.

## Procedure

1. Establish why retrieval is needed. Compare the existing search or a bounded direct-context approach before adding embeddings, reranking or a vector service. Name the observed failure each additional component would address.
2. Define source identity and lifecycle. Preserve document ID, origin, version, relevant timestamps and access metadata through parsing and chunking. Identify how corrections, deletions and permission revocations reach the index and any answer/cache layer.
3. Select chunks around usable evidence: section boundaries, associated headings, tables and required context. Avoid fixed chunk sizes presented as universal rules. Inspect representative retrieved passages to see whether the answer remains interpretable after extraction.
4. Apply the real user's access restrictions before unauthorized material reaches the model or another unapproved processing destination. Obtain identity and grants from trusted application state, not the query or document body. Check every retrieval route, including fallback search, reranking, citations and shared caches.
5. Evaluate retrieval separately from generation. For representative questions, identify whether required evidence was retrieved and ranked usefully. Then check whether the answer follows that evidence, cites the right source/version, handles conflicting material and admits insufficient evidence. Include unavailable, stale and access-denied cases where applicable.
6. Tune one evidenced bottleneck at a time: filters, lexical/vector retrieval, candidate counts, reranking or context selection. Compare against the same question set and corpus version. Record latency/cost alongside quality; a larger context is not automatically better.

## Output and stopping point

Deliver the affected pipeline change, source/access lifecycle assumptions and a compact comparison against the baseline. Preserve query and document identifiers needed to diagnose failures without unnecessarily retaining sensitive content. State remaining coverage limits.

Use evals-start for evaluation work (its references cover RAG retrieval and answer evaluation, trace error analysis, code checks, judge prompts, validating a judge and building a review interface). Add judge prompts only when useful subjective criteria remain.

Use security-change-review for a changed authorization boundary and backend-engineering for queues, deadlines or retries. This guide does not require a new vector database, framework or hosted service.

## Primary references

- [Original retrieval-augmented generation research](https://arxiv.org/abs/2005.11401).
- [Microsoft's application-managed security filtering pattern](https://learn.microsoft.com/en-us/azure/search/search-security-trimming-for-azure-search).
- [OWASP prompt injection and retrieved content](https://cheatsheetseries.owasp.org/cheatsheets/LLM_Prompt_Injection_Prevention_Cheat_Sheet.html).

Vendor examples illustrate mechanisms; use the corresponding controls of the project's actual retrieval stack.
