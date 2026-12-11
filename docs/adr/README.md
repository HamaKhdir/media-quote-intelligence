# Architecture decisions

Short records of the decisions that shape this system: the context, the decision, and what it costs. Each was taken during the build and still holds.

| # | Decision |
|---|---|
| [0001](0001-code-finds-model-selects.md) | Code finds quotes, the model only selects them |
| [0002](0002-obsolescence-by-claim-pairs.md) | Obsolescence is judged on claims, pair by pair |
| [0003](0003-postgres-pgvector-local-embeddings.md) | One Postgres database with pgvector, and local embeddings |
| [0004](0004-nothing-is-deleted.md) | Nothing is deleted: quotes change state |
| [0005](0005-bbc-only-no-scraping-without-consent.md) | BBC only; no source is collected against its terms |
| [0006](0006-react-on-a-typed-api.md) | The dashboard is React on a typed, read-only API |
