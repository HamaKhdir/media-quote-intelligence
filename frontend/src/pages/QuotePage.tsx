import type { ReactNode } from "react";
import { Link, useParams } from "react-router";

import type { PairCheck, QuoteDetail, QuoteSummary } from "../api/client";
import { useQuote } from "../api/hooks";
import { QuoteText } from "../components/QuoteCard";
import {
  Badge,
  Card,
  cx,
  DefinitionList,
  Empty,
  ErrorBox,
  ExternalLink,
  linkClass,
  num,
  PageHeader,
  Spinner,
  STATE_INFO,
  StateBadge,
  Table,
  td,
  th,
  Verdict,
} from "../components/ui";
import { formatDateTime } from "../lib/format";

// What each deterministic check proves; the names match quotes.verify.
const CHECK_NAMES: Record<string, string> = {
  V1: "Exact text at its offsets and in the raw snapshot",
  V2: "Inside one paragraph",
  V3: "No ellipsis stitching",
  V4: "Speaker named near the quote",
  V5: "Required metadata complete",
  V6: "Dates are sane",
  V7: "Links to the canonical article",
  V8: "Length and clean text",
  V9: "Not already stored",
  V10: "Speaker verified in the article",
  reverify: "Still in the live article",
};

function QuoteLink({ id }: { id: number }) {
  return (
    <Link to={`/quotes/${id}`} className={linkClass}>
      Q{id}
    </Link>
  );
}

function why(detail: QuoteDetail): ReactNode {
  switch (detail.state) {
    case "duplicate":
      return detail.kept ? (
        <>
          Repeats <QuoteLink id={detail.kept.id} />, decided by{" "}
          {detail.duplicate_method === "text" ? "near-identical text (code)" : "the LLM, comparing meaning"}.
          It is shown under that quote.
        </>
      ) : (
        STATE_INFO.duplicate.help
      );
    case "superseded":
      return detail.newer ? (
        <>
          A newer quote, <QuoteLink id={detail.newer.id} />, made this claim out of date.
        </>
      ) : (
        STATE_INFO.superseded.help
      );
    case "withdrawn":
      return "The article no longer contains these words, so the quote left the reports.";
    default:
      return STATE_INFO[detail.state].help + ".";
  }
}

function Others({ quotes, empty }: { quotes: QuoteSummary[]; empty: string }) {
  if (quotes.length === 0) return <p className="text-sm text-slate-500 dark:text-slate-400">{empty}</p>;
  return (
    <ul className="space-y-3">
      {quotes.map((q) => (
        <li key={q.id} className="rounded-xl bg-slate-50 p-3 text-sm dark:bg-slate-800/50">
          <div className="mb-1 flex items-center gap-2">
            <QuoteLink id={q.id} />
            <span className="text-slate-500">{q.speaker ?? "Unattributed"}</span>
          </div>
          <p className="line-clamp-2 text-slate-700 dark:text-slate-300">{q.text}</p>
        </li>
      ))}
    </ul>
  );
}

function Pairs({ checks, label }: { checks: PairCheck[]; label: string }) {
  if (checks.length === 0) return <Empty>No comparison was needed.</Empty>;
  return (
    <Table
      head={
        <tr>
          <th className={th}>Compared with</th>
          <th className={cx(th, num)}>Distance</th>
          <th className={th}>{label}</th>
          <th className={th}>Model's reason</th>
        </tr>
      }
    >
      {checks.map((c) => (
        <tr key={c.other_id}>
          <td className={td}>
            <QuoteLink id={c.other_id} />
          </td>
          <td className={cx(td, num)}>{c.distance.toFixed(3)}</td>
          <td className={td}>
            <Verdict value={c.verdict} />
          </td>
          <td className={cx(td, "max-w-xl text-slate-600 dark:text-slate-400")}>{c.reason ?? "—"}</td>
        </tr>
      ))}
    </Table>
  );
}

export function QuotePage() {
  const { id = "" } = useParams();
  const { data: q, error, isPending } = useQuote(id);
  if (isPending) return <Spinner label="Loading the audit trail" />;
  if (error) return <ErrorBox error={error} />;

  const checks = [...q.checks].sort((a, b) =>
    a.name.localeCompare(b.name, "en", { numeric: true }),
  );
  const passed = checks.filter((c) => c.ok).length;
  return (
    <>
      <PageHeader
        eyebrow={
          <Link to="/quotes" className={linkClass}>
            ← All quotes
          </Link>
        }
        title={
          <span className="flex flex-wrap items-center gap-3">
            Quote Q{q.id} <StateBadge state={q.state} />
          </span>
        }
        description={why(q)}
      />

      <Card className="mb-6">
        <figure>
          <QuoteText quote={q} large />
          <figcaption className="mt-4 text-sm text-slate-600 dark:text-slate-400">
            — <span className="font-semibold text-slate-900 dark:text-white">{q.speaker ?? "Unattributed"}</span>
            {q.speaker_role && <>, {q.speaker_role}</>} ·{" "}
            <ExternalLink href={q.article_url}>{q.article_title}</ExternalLink>
          </figcaption>
        </figure>
      </Card>

      <div className="grid gap-6 lg:grid-cols-5">
        <Card
          title="Verification"
          subtitle="Deterministic checks: code, not the model"
          className="lg:col-span-2"
          action={
            <Badge tone={passed === checks.length ? "green" : "red"}>
              {passed}/{checks.length} passed
            </Badge>
          }
        >
          {checks.length === 0 ? (
            <Empty>No checks stored.</Empty>
          ) : (
            <ul className="space-y-2.5">
              {checks.map((c) => (
                <li key={c.name} className="flex gap-3">
                  <span
                    className={cx(
                      "mt-0.5 grid size-5 shrink-0 place-items-center rounded-full text-xs font-bold text-white",
                      c.ok ? "bg-emerald-500" : "bg-rose-500",
                    )}
                    aria-label={c.ok ? "passed" : "failed"}
                  >
                    {c.ok ? "✓" : "✕"}
                  </span>
                  <div className="min-w-0 text-sm">
                    <div className="font-medium text-slate-900 dark:text-white">
                      <span className="mr-1.5 font-mono text-xs text-slate-500">{c.name}</span>
                      {CHECK_NAMES[c.name] ?? ""}
                    </div>
                    {c.detail && <div className="break-words text-slate-500 dark:text-slate-400">{c.detail}</div>}
                  </div>
                </li>
              ))}
            </ul>
          )}
          {q.last_reverification && (
            <p className="mt-4 rounded-lg bg-slate-50 p-3 text-xs text-slate-600 dark:bg-slate-800/50 dark:text-slate-400">
              Article last re-downloaded {formatDateTime(q.last_reverification.checked_at)}:{" "}
              {q.last_reverification.outcome}, {q.last_reverification.quotes_missing} of{" "}
              {q.last_reverification.quotes_checked} quotes missing.
            </p>
          )}
        </Card>

        <Card title="Metadata" className="lg:col-span-3">
          <DefinitionList
            items={[
              ["Source", `${q.source_name} (ID ${q.source_id})`],
              ["Publication", q.publication ?? "—"],
              ["Published", formatDateTime(q.publication_date)],
              ["Extracted", formatDateTime(q.extraction_date)],
              ["Type", q.quote_type === "direct" ? "Direct quote (found by code)" : "Key statement (sentence chosen by the LLM)"],
              ["Topic tags", q.topic_tags.length ? (
                <span className="flex flex-wrap gap-1">{q.topic_tags.map((t) => <Badge key={t}>{t}</Badge>)}</span>
              ) : "—"],
              ["Position", `paragraph ${q.paragraph_index}, characters ${q.char_start}–${q.char_end}`],
              ["Snapshot sha256", <code key="sha" className="font-mono text-xs break-all">{q.article_sha256}</code>],
              ["Collected by", <Link key="run" to={`/runs/${q.run_id}`} className={linkClass}>run #{q.run_id}</Link>],
              ["Selected by LLM call", q.llm_call_id ?? "—"],
              ["Last verified", formatDateTime(q.last_verified_at)],
            ]}
          />
        </Card>
      </div>

      {q.claim && (
        <Card title="Claim" subtitle="An LLM summary used to compare quotes; never shown as quote text" className="mt-6">
          <div className="grid gap-4 sm:grid-cols-4">
            {[
              ["Subject", q.claim.subject],
              ["Topic key", q.claim.topic_key],
              ["Type", q.claim.claim_type],
              ["Value", q.claim.value],
            ].map(([k, v]) => (
              <div key={k}>
                <div className="text-xs font-medium tracking-wide text-slate-500 uppercase">{k}</div>
                <div className="mt-1 text-sm break-words text-slate-900 dark:text-white">{v}</div>
              </div>
            ))}
          </div>
        </Card>
      )}

      <div className="mt-6 grid gap-6">
        <Card title="Duplicates" subtitle="Quotes that say the same thing">
          <h3 className="mb-2 text-sm font-medium text-slate-700 dark:text-slate-300">Repeat this quote</h3>
          <Others quotes={q.repeats} empty="None." />
          <h3 className="mt-6 mb-2 text-sm font-medium text-slate-700 dark:text-slate-300">Comparisons</h3>
          <Pairs checks={q.duplicate_checks} label="Same statement?" />
        </Card>
        <Card title="Obsolescence" subtitle="Newer claims on the same topic">
          <h3 className="mb-2 text-sm font-medium text-slate-700 dark:text-slate-300">Made obsolete by this quote</h3>
          <Others quotes={q.overtaken} empty="None." />
          <h3 className="mt-6 mb-2 text-sm font-medium text-slate-700 dark:text-slate-300">Comparisons</h3>
          <Pairs checks={q.obsolescence_checks} label="Superseded?" />
        </Card>
      </div>
    </>
  );
}
