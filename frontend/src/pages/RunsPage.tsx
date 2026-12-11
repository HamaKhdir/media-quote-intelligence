import { Link, useSearchParams } from "react-router";

import { useRuns } from "../api/hooks";
import {
  Badge,
  Card,
  cx,
  ErrorBox,
  num,
  PageHeader,
  Pagination,
  RunStatusBadge,
  Spinner,
  StatTile,
  Table,
  td,
  th,
} from "../components/ui";
import { duration, formatDateTime, integer, money } from "../lib/format";

export function RunsPage() {
  const [params] = useSearchParams();
  const page = Math.max(1, Number(params.get("page")) || 1);
  const { data, error, isPending, isFetching } = useRuns(page);

  return (
    <>
      <PageHeader
        title="Runs"
        description="Every pipeline run is logged: its steps, statistics, errors and each LLM call with its prompt version, tokens, cost and latency."
      />
      {isPending ? (
        <Spinner />
      ) : error ? (
        <ErrorBox error={error} />
      ) : (
        <>
          <div className="mb-6 grid gap-4 sm:grid-cols-3">
            <StatTile label="Runs" value={integer(data.total)} hint="daily, backfill and maintenance" />
            <StatTile label="LLM spend today" value={money(data.spend_today_usd)} accent="amber" />
            <StatTile label="LLM spend, all time" value={money(data.spend_all_time_usd)} accent="emerald" />
          </div>
          <Card padded={false} className={cx("transition-opacity", isFetching && "opacity-60")}>
            <Table
              head={
                <tr>
                  <th className={th}>Run</th>
                  <th className={th}>Type</th>
                  <th className={th}>Status</th>
                  <th className={th}>Started (London)</th>
                  <th className={cx(th, num)}>Took</th>
                  <th className={th}>Steps</th>
                  <th className={cx(th, num)}>LLM calls</th>
                  <th className={cx(th, num)}>Cost</th>
                </tr>
              }
            >
              {data.items.map((run) => (
                <tr key={run.id} className="hover:bg-slate-50 dark:hover:bg-slate-800/50">
                  <td className={td}>
                    <Link
                      to={`/runs/${run.id}`}
                      className="font-medium text-indigo-600 hover:underline dark:text-indigo-400"
                    >
                      #{run.id}
                    </Link>
                  </td>
                  <td className={td}>{run.type}</td>
                  <td className={td}>
                    <RunStatusBadge status={run.status} />
                  </td>
                  <td className={cx(td, "whitespace-nowrap")}>{formatDateTime(run.started_at)}</td>
                  <td className={cx(td, num)}>{duration(run.duration_seconds)}</td>
                  <td className={td}>
                    <span className="flex flex-wrap gap-1">
                      {run.steps.map((s) => (
                        <Badge key={s}>{s}</Badge>
                      ))}
                    </span>
                  </td>
                  <td className={cx(td, num)}>{run.llm_calls}</td>
                  <td className={cx(td, num)}>{money(run.cost_usd)}</td>
                </tr>
              ))}
            </Table>
          </Card>
          <Pagination
            page={data.page}
            pages={data.pages}
            total={data.total}
            noun="runs"
            hrefFor={(p) => (p > 1 ? `/runs?page=${p}` : "/runs")}
          />
        </>
      )}
    </>
  );
}
