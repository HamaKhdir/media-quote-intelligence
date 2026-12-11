import { Link } from "react-router";

import type { QuoteSummary } from "../api/client";
import { formatDate } from "../lib/format";
import { ExternalLink, StateBadge } from "./ui";

/** A quote as it reads: the exact words, then who said them and where. */
export function QuoteText({ quote, large = false }: { quote: QuoteSummary; large?: boolean }) {
  const size = large ? "text-xl sm:text-2xl leading-relaxed" : "text-base leading-7";
  if (quote.quote_type === "key_statement") {
    return (
      <p className={`${size} text-slate-800 dark:text-slate-100`}>
        <span className="mr-2 text-xs font-semibold tracking-wide text-slate-500 uppercase not-italic">
          Reported
        </span>
        {quote.text}
      </p>
    );
  }
  return (
    <p className={`${size} font-serif text-slate-800 dark:text-slate-100`}>
      <span className="text-indigo-400">“</span>
      {quote.text}
      <span className="text-indigo-400">”</span>
    </p>
  );
}

export function QuoteCard({ quote }: { quote: QuoteSummary }) {
  return (
    <li className="group relative rounded-2xl border border-slate-200 bg-white p-5 shadow-sm transition hover:border-indigo-300 hover:shadow-md dark:border-slate-800 dark:bg-slate-900 dark:hover:border-indigo-500/50">
      <div className="mb-3 flex flex-wrap items-center gap-x-3 gap-y-1 text-sm">
        <span className="font-semibold text-slate-900 dark:text-white">
          {quote.speaker ?? "Unattributed"}
        </span>
        {quote.speaker_role && (
          <span className="text-slate-500 dark:text-slate-400">{quote.speaker_role}</span>
        )}
        <span className="ml-auto flex items-center gap-2">
          <StateBadge state={quote.state} />
        </span>
      </div>
      <QuoteText quote={quote} />
      <div className="mt-4 flex flex-wrap items-center gap-x-4 gap-y-1 text-sm text-slate-500 dark:text-slate-400">
        <span>{formatDate(quote.publication_date)}</span>
        <ExternalLink
          href={quote.article_url}
          className="relative z-10 max-w-md truncate hover:text-indigo-600 hover:underline dark:hover:text-indigo-400"
        >
          {quote.article_title}
        </ExternalLink>
        <Link
          to={`/quotes/${quote.id}`}
          className="ml-auto font-medium text-indigo-600 after:absolute after:inset-0 after:rounded-2xl dark:text-indigo-400"
        >
          Q{quote.id} · audit trail →
        </Link>
      </div>
    </li>
  );
}
