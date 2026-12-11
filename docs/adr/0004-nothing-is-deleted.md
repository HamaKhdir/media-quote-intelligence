# 0004. Nothing is deleted: quotes change state

**Status:** accepted, built in S2 and S5

## Context

The brief asks for duplicates to be removed and obsolete quotes to be dropped. Deleting rows would do that, but it would also destroy the evidence: nobody could later see why a quote left the report, and a wrong decision could not be found or undone.

## Decision

A quote is never deleted. Its state is derived from stored facts:

| State | Meaning | In the report |
|---|---|---|
| shown | Verified and current | Yes, while inside the 14-day window |
| duplicate | Repeats an earlier quote (`duplicate_of_id`) | Once, as *Also reported in* under the kept quote |
| superseded | Made out of date by a newer quote (`superseded_by_id`) | No |
| withdrawn | No longer in its article when downloaded again | No |
| rejected | Failed a verification check | No |

Re-verification downloads each article again before a report and keeps the new page as evidence. A failed download withdraws nothing, and neither does a page that suddenly lost most of its quotes, which is far more likely an error page than an edit.

## Consequences

- Every quote's history can be shown: the dashboard's quote page and the CSV export include all states.
- Reports are reproducible: `quotes report --as-of DAY` rebuilds any past day from stored data, byte for byte.
- The database only grows. At about 850 quotes for ten weeks this does not matter; a long-running deployment would archive old snapshots.
