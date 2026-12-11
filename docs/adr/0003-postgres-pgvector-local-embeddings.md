# 0003. One Postgres database with pgvector, and local embeddings

**Status:** accepted, built in S1 and S2

## Context

The system stores articles, snapshots metadata, candidates, quotes, claims, model calls, runs and reports, and it stores a vector for every claim, compared for duplicates and obsolescence. A separate vector database would add a second store to back up, keep consistent and secure. Hosted embedding APIs add a key, a cost per call and a network dependency.

## Decision

- **PostgreSQL 16 with the pgvector extension**, run with Docker Compose and bound to `127.0.0.1`. Schema changes go through Alembic migrations, which CI runs up, down and up again on a real Postgres, and checks against the models.
- **Embeddings run locally** with fastembed (`bge-small-en-v1.5`, about 65 MB, no key, no cost), behind a small port so a hosted provider could replace it.
- Vectors are stored in a pgvector column. Distances are computed in Python (numpy) over the claims in question, so the same code runs in tests on SQLite in memory, where the column falls back to JSON. A CI job runs every migration on a real Postgres with pgvector.
- When the data grows past a few thousand claims per comparison, the comparison moves into the database with a pgvector index; the column type already allows it.

## Consequences

- One database holds the whole audit trail, and one transaction can store a quote with its checks.
- The first claims run downloads the model; later runs work offline.
- Small local embeddings are less precise than large hosted ones. Distances are therefore used only to pick candidate pairs, and the decision itself is made by a model call that is stored ([0002](0002-obsolescence-by-claim-pairs.md)).
