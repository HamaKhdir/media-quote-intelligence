import { Link } from "react-router";

import type { Overview, QuoteState } from "../api/client";
import { useOverview } from "../api/hooks";
import { BarChart } from "../components/BarChart";
import {
  Card,
  ErrorBox,
  linkClass,
  PageHeader,
  RunStatusBadge,
  Spinner,
  STATE_INFO,
  StatTile,
  cx,
} from "../components/ui";
import { duration, formatDateTime, formatDay, formatShortDay, integer, money, weekday } from "../lib/format";

const PIPELINE = [
  { title: "Discover", text: "RSS, news sitemap and topic pages; code scores relevance" },
  { title: "Snapshot", text: "Each article is stored with its sha256 for later audit" },
  { title: "Code finds", text: "Quotation marks and statements, with exact character offsets" },
  { title: "LLM selects", text: "The model picks candidates by ID; it never writes quote text" },
  { title: "10 checks", text: "Deterministic checks V1–V10 verify every quote word for word" },
  { title: "Report", text: "Duplicates merged, obsolete claims replaced, Markdown each day" },
];

const BAR_COLORS: Record<QuoteState, string> = {
  shown: "bg-emerald-500",
  duplicate: "bg-sky-500",
  superseded: "bg-amber-500",
  withdrawn: "bg-rose-500",
  rejected: "bg-slate-400",
};

function StateBreakdown({ counts }: { counts: Overview["counts"] }) {
  const states = (Object.keys(STATE_INFO) as QuoteState[]).filter((s) => s in counts);
  const total = states.reduce((sum, s) => sum + (counts[s] ?? 0), 0);
  return (
    <Card title="Quotes in the database" subtitle={`${integer(total)} stored · nothing is ever deleted`}>
      <div className="flex h-3 overflow-hidden rounded-full bg-slate-100 dark:bg-slate-800">
        {states.map((s) => {
          const n = counts[s] ?? 0;
          return n > 0 ? (
            <div key={s} className={BAR_COLORS[s]} style={{ width: `${(n / total) * 100}%` }} />
          ) : null;
        })}
      </div>
      <ul className="mt-5 grid gap-3 sm:grid-cols-2">
        {states.map((s) => (
          <li key={s}>
            <Link
              to={`/quotes?state=${s}`}
              className="group flex items-start gap-3 rounded-xl p-2 -m-2 transition hover:bg-slate-50 dark:hover:bg-slate-800/60"
            >
              <span className={cx("mt-1.5 size-2.5 shrink-0 rounded-full", BAR_COLORS[s])} />
              <span className="min-w-0 flex-1">
                <span className="flex justify-between gap-2">
                  <span className="font-medium text-slate-900 group-hover:text-indigo-600 dark:text-white dark:group-hover:text-indigo-400">
                    {STATE_INFO[s].label}
                  </span>
                  <span className="text-slate-700 tabular-nums dark:text-slate-300">
                    {integer(counts[s] ?? 0)}
                  </span>
                </span>
                <span className="block text-xs text-slate-500 dark:text-slate-400">
                  {STATE_INFO[s].help}
                </span>
              </span>
            </Link>
          </li>
        ))}
      </ul>
    </Card>
  );
}

export function OverviewPage() {
  const { data, error, isPending } = useOverview();
  if (isPending) return <Spinner />;
  if (error) return <ErrorBox error={error} />;

  const budgetUsed = data.daily_budget_usd > 0 ? data.spend_today_usd / data.daily_budget_usd : 0;
  const bars = data.activity.map((d) => ({ key: d.day, label: formatShortDay(d.day) }));
  const run = data.last_run;

  return (
    <>
      <PageHeader
        eyebrow="BBC News · war in Ukraine"
        title="Overview"
        description="Statements by public figures, collected every day and checked word for word against the article they come from. The language model only chooses; code finds and verifies."
      />

      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <StatTile
          label="Quotes in reports"
          value={integer(data.counts.shown ?? 0)}
          hint="Verified and current"
          accent="emerald"
        />
        <StatTile label="Collected today" value={integer(data.quotes_today)} hint="London time" accent="sky" />
        <StatTile
          label="LLM spend today"
          value={money(data.spend_today_usd)}
          hint={`of the ${money(data.daily_budget_usd)} daily budget`}
          accent="amber"
        >
          <div className="mt-3 h-1.5 overflow-hidden rounded-full bg-slate-100 dark:bg-slate-800">
            <div
              className={cx("h-full rounded-full", budgetUsed > 0.8 ? "bg-rose-500" : "bg-amber-500")}
              style={{ width: `${Math.min(budgetUsed, 1) * 100}%` }}
            />
          </div>
        </StatTile>
        <StatTile
          label="LLM spend, all time"
          value={money(data.spend_all_time_usd)}
          hint="Every call is logged with its cost"
        />
      </div>

      <div className="mt-6 grid gap-6 lg:grid-cols-3 lg:items-start">
        <Card title="Last 30 days" subtitle="Quotes by the day their article was published, and LLM spend per day" className="lg:col-span-2">
          <div className="grid gap-8 md:grid-cols-2">
            <BarChart
              title="Quotes published"
              bars={bars.map((b, i) => ({ ...b, value: data.activity[i]?.published ?? 0 }))}
              format={(v) => integer(v)}
            />
            <BarChart
              title="LLM spend"
              color="emerald"
              bars={bars.map((b, i) => ({ ...b, value: data.activity[i]?.cost_usd ?? 0 }))}
              format={money}
            />
          </div>
        </Card>

        <div className="flex flex-col gap-6">
          <Card title="Latest report">
            {data.latest_report ? (
              <Link
                to={`/reports/daily/${data.latest_report}`}
                className="group block rounded-xl bg-gradient-to-br from-indigo-500 to-violet-600 p-5 text-white shadow-sm transition hover:shadow-md hover:shadow-indigo-500/20"
              >
                <div className="text-sm text-indigo-100">{weekday(data.latest_report)}</div>
                <div className="mt-1 text-xl font-semibold">{formatDay(data.latest_report)}</div>
                <div className="mt-4 text-sm font-medium text-indigo-50 group-hover:underline">
                  Read the report →
                </div>
              </Link>
            ) : (
              <p className="text-sm text-slate-500">
                No report yet. Run <code>quotes run-daily</code>.
              </p>
            )}
          </Card>

          <Card title="Last run" action={run && <RunStatusBadge status={run.status} />}>
            {run ? (
              <div className="space-y-2 text-sm">
                <div className="flex justify-between">
                  <span className="text-slate-500 dark:text-slate-400">Run</span>
                  <Link to={`/runs/${run.id}`} className={linkClass}>
                    #{run.id} · {run.type}
                  </Link>
                </div>
                <div className="flex justify-between">
                  <span className="text-slate-500 dark:text-slate-400">Started</span>
                  <span>{formatDateTime(run.started_at)}</span>
                </div>
                <div className="flex justify-between">
                  <span className="text-slate-500 dark:text-slate-400">Took</span>
                  <span className="tabular-nums">{duration(run.duration_seconds)}</span>
                </div>
                <div className="flex justify-between">
                  <span className="text-slate-500 dark:text-slate-400">LLM calls</span>
                  <span className="tabular-nums">
                    {run.llm_calls} · {money(run.cost_usd)}
                  </span>
                </div>
              </div>
            ) : (
              <p className="text-sm text-slate-500">No run yet.</p>
            )}
          </Card>
        </div>
      </div>

      <div className="mt-6 grid gap-6 lg:grid-cols-3">
        <StateBreakdown counts={data.counts} />
        <Card title="How a quote gets here" subtitle="Hallucination-proof by construction" className="lg:col-span-2">
          <ol className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
            {PIPELINE.map((step, i) => (
              <li
                key={step.title}
                className="relative rounded-xl border border-slate-200 p-4 dark:border-slate-800"
              >
                <div className="flex items-center gap-2">
                  <span className="grid size-6 place-items-center rounded-full bg-indigo-600 text-xs font-semibold text-white">
                    {i + 1}
                  </span>
                  <span className="font-medium text-slate-900 dark:text-white">{step.title}</span>
                </div>
                <p className="mt-2 text-sm text-slate-600 dark:text-slate-400">{step.text}</p>
              </li>
            ))}
          </ol>
        </Card>
      </div>
    </>
  );
}
