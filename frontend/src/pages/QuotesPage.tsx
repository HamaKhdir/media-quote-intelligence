import { useState, type SubmitEvent } from "react";
import { Link, useNavigate, useSearchParams } from "react-router";

import type { QuoteState } from "../api/client";
import { FILTER_KEYS, filterQuery, useQuotes, type QuoteFilters } from "../api/hooks";
import { QuoteCard } from "../components/QuoteCard";
import {
  buttonClass,
  cx,
  DownloadIcon,
  Empty,
  ErrorBox,
  PageHeader,
  Pagination,
  primaryButtonClass,
  Spinner,
  STATE_INFO,
} from "../components/ui";
import { integer } from "../lib/format";

const STATES: QuoteState[] = ["shown", "duplicate", "superseded", "withdrawn"];

const fieldClass =
  "block w-full rounded-lg border-0 bg-white px-3 py-2 text-sm text-slate-900 shadow-xs ring-1 ring-slate-300 ring-inset placeholder:text-slate-400 focus:ring-2 focus:ring-indigo-600 focus:outline-none dark:bg-slate-950 dark:text-white dark:ring-slate-700 dark:[color-scheme:dark]";

function readFilters(params: URLSearchParams): QuoteFilters {
  const page = Number(params.get("page") ?? "1");
  return {
    q: params.get("q") ?? "",
    speaker: params.get("speaker") ?? "",
    state: params.get("state") ?? "",
    since: params.get("since") ?? "",
    until: params.get("until") ?? "",
    page: Number.isInteger(page) && page > 0 ? page : 1,
  };
}

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <label className="block">
      <span className="mb-1 block text-xs font-medium text-slate-600 dark:text-slate-400">{label}</span>
      {children}
    </label>
  );
}

export function QuotesPage() {
  const [params] = useSearchParams();
  const filters = readFilters(params);
  const navigate = useNavigate();
  const { data, error, isPending, isFetching } = useQuotes(filters);
  const [draft, setDraft] = useState(filters);
  const [shownFor, setShownFor] = useState(params.toString());

  // Keep the form in step when the address changes (back button, state chips).
  if (shownFor !== params.toString()) {
    setShownFor(params.toString());
    setDraft(filters);
  }

  const go = (next: Partial<QuoteFilters>) => {
    void navigate(`/quotes${filterQuery({ ...next, page: next.page ?? 1 })}`);
  };
  const submit = (event: SubmitEvent) => {
    event.preventDefault();
    go(draft);
  };
  const set = (key: (typeof FILTER_KEYS)[number]) => (event: { target: { value: string } }) => {
    setDraft({ ...draft, [key]: event.target.value });
  };
  const active = FILTER_KEYS.some((k) => filters[k]);

  return (
    <>
      <PageHeader
        title="Quotes"
        description="Search every verified statement. Each one links to its audit trail: the checks it passed, its claim, and why it is or is not in reports."
        actions={
          data && (
            <a href={data.csv_url} className={buttonClass}>
              <DownloadIcon /> Download CSV
            </a>
          )
        }
      />

      <form
        onSubmit={submit}
        className="mb-4 grid gap-3 rounded-2xl border border-slate-200 bg-white p-4 shadow-sm sm:grid-cols-2 lg:grid-cols-[2fr_1.5fr_1fr_1fr_1fr_auto] lg:items-end dark:border-slate-800 dark:bg-slate-900"
        role="search"
      >
        <Field label="Text contains">
          <input className={fieldClass} value={draft.q} onChange={set("q")} maxLength={200} placeholder="e.g. ceasefire" />
        </Field>
        <Field label="Speaker contains">
          <input className={fieldClass} value={draft.speaker} onChange={set("speaker")} maxLength={200} placeholder="e.g. Zelensky" />
        </Field>
        <Field label="State">
          <select className={fieldClass} value={draft.state} onChange={set("state")}>
            <option value="">Any</option>
            {STATES.map((s) => (
              <option key={s} value={s}>
                {STATE_INFO[s].label}
              </option>
            ))}
          </select>
        </Field>
        <Field label="Published from">
          <input type="date" className={fieldClass} value={draft.since} onChange={set("since")} />
        </Field>
        <Field label="to">
          <input type="date" className={fieldClass} value={draft.until} onChange={set("until")} />
        </Field>
        <div className="flex gap-2">
          <button type="submit" className={cx(primaryButtonClass, "flex-1")}>
            Search
          </button>
          {active && (
            <Link to="/quotes" className={buttonClass}>
              Clear
            </Link>
          )}
        </div>
      </form>

      {data && (
        <div className="mb-6 flex flex-wrap items-center gap-2">
          {STATES.map((s) => {
            const selected = filters.state === s;
            return (
              <button
                key={s}
                type="button"
                onClick={() => { go({ ...filters, state: selected ? "" : s }); }}
                aria-pressed={selected}
                className={cx(
                  "rounded-full px-3 py-1 text-sm font-medium ring-1 transition ring-inset",
                  selected
                    ? "bg-indigo-600 text-white ring-indigo-600"
                    : "bg-white text-slate-700 ring-slate-200 hover:bg-slate-50 dark:bg-slate-900 dark:text-slate-300 dark:ring-slate-700 dark:hover:bg-slate-800",
                )}
              >
                {STATE_INFO[s].label}{" "}
                <span className={selected ? "text-indigo-100" : "text-slate-400"}>
                  {integer(data.counts[s] ?? 0)}
                </span>
              </button>
            );
          })}
          <span className="ml-auto text-sm text-slate-500 dark:text-slate-400" aria-live="polite">
            {isFetching ? "Searching…" : `${integer(data.total)} found`}
          </span>
        </div>
      )}

      {isPending ? (
        <Spinner label="Searching" />
      ) : error ? (
        <ErrorBox error={error} />
      ) : data.items.length === 0 ? (
        <Empty>No quote matches these filters.</Empty>
      ) : (
        <>
          <ul className={cx("grid gap-4 transition-opacity", isFetching && "opacity-60")}>
            {data.items.map((quote) => (
              <QuoteCard key={quote.id} quote={quote} />
            ))}
          </ul>
          <Pagination
            page={data.page}
            pages={data.pages}
            total={data.total}
            noun="quotes"
            hrefFor={(page) => `/quotes${filterQuery({ ...filters, page })}`}
          />
        </>
      )}
    </>
  );
}
