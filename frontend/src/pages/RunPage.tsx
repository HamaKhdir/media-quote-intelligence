import { Link, useParams } from "react-router";

import { useRun } from "../api/hooks";
import {
  Card,
  cx,
  DefinitionList,
  Empty,
  ErrorBox,
  linkClass,
  num,
  PageHeader,
  RunStatusBadge,
  Spinner,
  Table,
  td,
  th,
} from "../components/ui";
import { duration, formatDateTime, integer, money } from "../lib/format";

function Value({ value }: { value: unknown }) {
  if (typeof value === "number") return <span className="tabular-nums">{integer(value)}</span>;
  if (typeof value === "string" || typeof value === "boolean") return <span>{String(value)}</span>;
  return (
    <code className="font-mono text-xs break-all text-slate-600 dark:text-slate-400">
      {JSON.stringify(value)}
    </code>
  );
}

function StepStats({ name, stats }: { name: string; stats: unknown }) {
  const entries =
    stats && typeof stats === "object" && !Array.isArray(stats)
      ? Object.entries(stats as Record<string, unknown>)
      : [["value", stats] as const];
  return (
    <div className="rounded-xl border border-slate-200 p-4 dark:border-slate-800">
      <div className="mb-2 font-medium text-slate-900 dark:text-white">{name}</div>
      {entries.length === 0 ? (
        <p className="text-sm text-slate-500">No statistics.</p>
      ) : (
        <dl className="space-y-1 text-sm">
          {entries.map(([k, v]) => (
            <div key={k} className="flex justify-between gap-4">
              <dt className="text-slate-500 dark:text-slate-400">{k.replaceAll("_", " ")}</dt>
              <dd className="min-w-0 text-right text-slate-900 dark:text-slate-100">
                <Value value={v} />
              </dd>
            </div>
          ))}
        </dl>
      )}
    </div>
  );
}

export function RunPage() {
  const { id = "" } = useParams();
  const { data, error, isPending } = useRun(id);
  if (isPending) return <Spinner />;
  if (error) return <ErrorBox error={error} />;
  const { run } = data;

  return (
    <>
      <PageHeader
        eyebrow={
          <Link to="/runs" className={linkClass}>
            ← All runs
          </Link>
        }
        title={
          <span className="flex flex-wrap items-center gap-3">
            Run #{run.id} <RunStatusBadge status={run.status} />
          </span>
        }
        description={`A ${run.type} run`}
      />

      {data.error && (
        <div className="mb-6 rounded-2xl border border-rose-200 bg-rose-50 p-5 dark:border-rose-900 dark:bg-rose-950/40">
          <div className="mb-2 font-semibold text-rose-800 dark:text-rose-200">Error</div>
          <pre className="overflow-x-auto text-sm whitespace-pre-wrap text-rose-800 dark:text-rose-200">
            {data.error}
          </pre>
        </div>
      )}

      <div className="grid gap-6 lg:grid-cols-3">
        <Card title="Summary">
          <DefinitionList
            items={[
              ["Type", run.type],
              ["Started", formatDateTime(run.started_at)],
              ["Finished", formatDateTime(run.finished_at)],
              ["Took", duration(run.duration_seconds)],
              ["LLM calls", `${run.llm_calls} · ${money(run.cost_usd)}`],
            ]}
          />
          <h3 className="mt-5 mb-2 text-sm font-medium text-slate-700 dark:text-slate-300">Parameters</h3>
          <pre className="overflow-x-auto rounded-lg bg-slate-50 p-3 font-mono text-xs text-slate-700 dark:bg-slate-800/50 dark:text-slate-300">
            {JSON.stringify(data.params, null, 2)}
          </pre>
        </Card>
        <Card title="Statistics by step" className="lg:col-span-2">
          {Object.keys(data.stats).length === 0 ? (
            <Empty>No statistics recorded.</Empty>
          ) : (
            <div className="grid gap-4 sm:grid-cols-2">
              {Object.entries(data.stats).map(([name, stats]) => (
                <StepStats key={name} name={name} stats={stats} />
              ))}
            </div>
          )}
        </Card>
      </div>

      <Card title="LLM calls" subtitle="Every call to the model, with what it cost" className="mt-6" padded={false}>
        {data.calls.length === 0 ? (
          <div className="p-5">
            <Empty>This run made no LLM calls.</Empty>
          </div>
        ) : (
          <Table
            head={
              <tr>
                <th className={th}>Call</th>
                <th className={th}>Purpose</th>
                <th className={th}>Model</th>
                <th className={th}>Prompt version</th>
                <th className={cx(th, num)}>In</th>
                <th className={cx(th, num)}>Out</th>
                <th className={cx(th, num)}>Cost</th>
                <th className={cx(th, num)}>Latency</th>
              </tr>
            }
          >
            {data.calls.map((c) => (
              <tr key={c.id}>
                <td className={cx(td, "tabular-nums")}>{c.id}</td>
                <td className={td}>{c.purpose}</td>
                <td className={cx(td, "whitespace-nowrap")}>{c.model}</td>
                <td className={td}>
                  <code className="font-mono text-xs text-slate-600 dark:text-slate-400">{c.prompt_version}</code>
                </td>
                <td className={cx(td, num)}>{integer(c.input_tokens)}</td>
                <td className={cx(td, num)}>{integer(c.output_tokens)}</td>
                <td className={cx(td, num)}>{money(c.cost_usd)}</td>
                <td className={cx(td, num)}>{integer(c.latency_ms)} ms</td>
              </tr>
            ))}
          </Table>
        )}
      </Card>
    </>
  );
}
