# 0005. BBC only; no source is collected against its terms

**Status:** accepted after spike S0

## Context

The brief names Reuters and BBC. Spike S0 ([`docs/spikes/S0-source-access.md`](../spikes/S0-source-access.md)) checked each source before any code was written. Reuters' robots.txt prohibits automated collection without written consent. GDELT, a possible indirect route, was throttled and sparse. BBC allows collection and offers RSS, a news sitemap and editor-curated topic pages that reach back past 1 October 2026.

## Decision

- **Collect BBC News only.** No Reuters page is fetched beyond robots.txt, and the restriction is not worked around (no browser impersonation, no proxies, no copies from other sites).
- The collector identifies itself honestly, obeys robots.txt and fails closed when it cannot read it, throttles per host, and honours `Retry-After`.
- Sources are adapters behind one small protocol, so a licensed Reuters feed or The Guardian's official API can be added without touching selection, verification or reporting. The README describes how.

## Consequences

- Coverage is one outlet. The evaluation measures recall within the BBC pages that discovery listed, not across all media.
- Adding a source is a bounded piece of work, described rather than half-built.
- The repository contains no article text: test fixtures are synthetic.
