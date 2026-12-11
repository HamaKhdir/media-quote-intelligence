# 0002. Obsolescence is judged on claims, pair by pair

**Status:** accepted, built in S5

## Context

The report must leave out quotes that newer quotes have made out of date ("600,000 without power" followed two days later by "tens of thousands"). Comparing raw quote text does not work: two quotes about the same fact rarely share words, and two quotes that share words may be about different things. The first plan grouped claims into clusters and judged supersession inside each cluster, but nearest-neighbour clusters chain: A is near B, B near C, and A and C end up together with nothing in common.

## Decision

- The model writes one structured **claim** per verified quote: subject, topic key, type (event, status, figure, forecast, position) and value. Claims are metadata, never shown as quote text.
- Claims are embedded locally and stored with pgvector ([0003](0003-postgres-pgvector-local-embeddings.md)).
- Only claims that can expire (status, figure, forecast, position; never an event) are considered. Each is paired with at most five quotes **published on a later London day** within cosine distance 0.20.
- The model answers one question per pair, reason first: does the newer quote make the older one no longer current?
- Code refuses any "yes" whose newer quote is not shown or not from a later day. Clusters remain only as a "related quotes" marker.

## Consequences

- Every decision is a stored pair with its distance, verdict, reason and model call, so each superseded quote can be explained on its dashboard page.
- Cost stays small: 658 pairs over the whole history cost $0.048.
- The judgement is hard even for people: two labellers agreed with kappa 0.06 on this task, and measured precision and recall are about 50%. The evaluation reports this openly rather than hiding it.
- A pair beyond distance 0.20 is never compared, so some outdated quotes stay in the report.
